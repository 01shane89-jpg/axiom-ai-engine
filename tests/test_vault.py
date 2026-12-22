"""An Obsidian vault as the engine's memory: facts in a note, notes searched, [[links]] followed."""

from __future__ import annotations

import json
import time

from axiom_ai_engine.brain import VAULT_ID, FileIndex
from axiom_ai_engine.config import SettingsError, validate_settings
from axiom_ai_engine.folders import FolderRegistry
from axiom_ai_engine.store import VAULT_NOTE, MemoryStore
from conftest import ScriptedClient, answer
from test_server import app, request  # noqa: F401  (fixture)

import pytest


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_vault(tmp_path):
    vault = tmp_path / "Vault"
    write(vault / "People" / "Kelsea.md", "---\ntags: [person]\n---\n# Kelsea\n\nColleague. Spelled K-E-L-S-E-A. Runs the [[Reels]] desk and checks every script.\n")
    write(vault / "Reels.md", "# Reels\n\nOne reel a day. Every reel ends with the line about digging deeper with OSAP.\n")
    write(vault / "Groceries.md", "Milk, eggs, rice.\n")
    write(vault / ".obsidian" / "workspace.json", '{"Kelsea": "Reels"}')
    return vault


def test_facts_move_into_the_vault_note_and_read_back(home, tmp_path):
    vault = tmp_path / "Vault"
    vault.mkdir()
    setting = {"vault": ""}
    store = MemoryStore(home, lambda: setting["vault"])
    store.add("The person's colleague Kelsea: spelled K-E-L-S-E-A")
    assert (home / "memory.txt").exists()
    setting["vault"] = str(vault)
    # First read with a vault: the facts kept so far move into the note.
    assert store.load() == "- The person's colleague Kelsea: spelled K-E-L-S-E-A"
    note = (vault / VAULT_NOTE).read_text(encoding="utf-8")
    assert note.startswith("---\ntags: [axiom-memory]") and "# Axiom Memory" in note
    # Edits made in Obsidian are what the engine reads; headings and frontmatter are not facts.
    (vault / VAULT_NOTE).write_text(note + "- Hank: advisor, see [[Hank]]\n", encoding="utf-8")
    assert store.load().split("\n") == ["- The person's colleague Kelsea: spelled K-E-L-S-E-A", "- Hank: advisor, see [[Hank]]"]
    # Choosing a vault that already has the note keeps both sets of facts.
    merged = store.merge("- Cenia Castro\n- Hank: advisor, see [[Hank]]")
    assert merged.split("\n")[-1] == "- Cenia Castro" and merged.count("Hank") == 2  # the line and its link


def test_vault_is_searched_and_links_are_followed(home, tmp_path):
    vault = make_vault(tmp_path)
    write(vault / VAULT_NOTE, "- secret memory line about Kelsea")
    brain = FileIndex(home, FolderRegistry(home), lambda: str(vault))
    brain.refresh_all()
    hits = brain.search("how is my colleague's name spelled?", min_terms=2)
    assert hits and hits[0]["folder_id"] == VAULT_ID and hits[0]["path"] == "People/Kelsea.md"
    linked = brain.follow_links(hits)
    assert [hit["path"] for hit in linked] == ["Reels.md"] and linked[0]["linked_from"] == "People/Kelsea.md"
    assert all(hit["path"] != "Reels.md" for hit in hits)  # search alone would not have found it ...
    # ... and the question never said "reels": the link brings in how reels end.
    assert "digging deeper" in linked[0]["text"]
    # Obsidian's own settings and the memory note itself are not indexed.
    every = brain.search("Kelsea Reels secret memory line")
    assert all(not hit["path"].startswith(".obsidian") and hit["path"] != VAULT_NOTE for hit in every)
    # No vault any more: its passages are forgotten.
    brain._vault = lambda: ""
    brain.refresh_all()
    assert brain.search("Kelsea colleague spelled") == []


def test_links_only_follow_inside_the_same_source_and_skip_missing_notes(home, tmp_path):
    vault = make_vault(tmp_path)
    write(vault / "Lonely.md", "Kelsea mentions [[Nobody Here]] and [[Groceries]] and [[Reels]] and [[People/Kelsea]].\n")
    brain = FileIndex(home, FolderRegistry(home), lambda: str(vault))
    brain.refresh_all()
    hits = [hit for hit in brain.search("Kelsea mentions nobody") if hit["path"] == "Lonely.md"]
    linked = brain.follow_links(hits, limit=5)
    assert {hit["path"] for hit in linked} == {"Groceries.md", "Reels.md", "People/Kelsea.md"}


def test_vault_setting_is_checked(tmp_path):
    assert validate_settings({"memory_vault": str(tmp_path)})["memory_vault"] == str(tmp_path.resolve())
    assert validate_settings({})["memory_vault"] == ""
    with pytest.raises(SettingsError):
        validate_settings({"memory_vault": "relative/folder"})
    with pytest.raises(SettingsError):
        validate_settings({"memory_vault": str(tmp_path / "missing")})


def test_a_question_gets_the_vault_note_and_its_linked_note(app, tmp_path):  # noqa: F811
    server, services, holder = app
    vault = make_vault(tmp_path)
    status, data, _ = request(server, "POST", "/api/settings", {"memory_vault": str(vault)})
    assert status == 200
    services.brain.refresh_all()
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"
    # The person's existing facts are kept when the vault is chosen.
    request(server, "POST", "/api/memory", {"text": "- Shane runs OSAP", "merge": True})
    assert "Shane runs OSAP" in (vault / VAULT_NOTE).read_text(encoding="utf-8")
    holder["client"] = ScriptedClient([answer("K-E-L-S-E-A.")])
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    run_id = json.loads(request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "How is my colleague's name spelled?"})[1])["run_id"]
    for _ in range(50):
        events = json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])
        if events["done"]:
            break
    sent = holder["client"].calls[0]["messages"]
    assert "Shane runs OSAP" in sent[0]["content"]  # vault memory note -> instructions
    question = sent[-1]["content"]
    assert "Vault/People/Kelsea.md" in question and "Vault/Reels.md" in question and "linked from People/Kelsea.md" in question
    time.sleep(0.1)


def test_the_ai_is_told_about_the_vault_and_can_read_it_but_not_change_it(home, tmp_path):
    from axiom_ai_engine.agents import system_prompt
    from axiom_ai_engine.folders import FileTools, FolderError

    vault = make_vault(tmp_path)
    setting = {"vault": ""}
    registry = FolderRegistry(home, lambda: setting["vault"])
    assert "no memory vault set" in system_prompt("lead", registry.for_agents())
    setting["vault"] = str(vault)
    # The sidebar's folder list does not show the vault; the AI's list does.
    assert registry.list() == [] and [grant.id for grant in registry.for_agents()] == [VAULT_ID]
    prompt = system_prompt("lead", registry.for_agents())
    assert "memory vault (folder id: vault, read only)" in prompt and "Obsidian" in prompt
    files = FileTools(registry, home / "backups")
    listing = files.list_folder(VAULT_ID)
    assert {entry["name"] for entry in listing["entries"]} >= {"People", "Reels.md"}
    with pytest.raises(FolderError):
        files.write_draft(VAULT_ID, "new.md", "x")
    # A vault path that is gone, relative or a link is not offered.
    setting["vault"] = str(tmp_path / "missing")
    assert registry.for_agents() == []
    setting["vault"] = "relative/vault"
    assert registry.for_agents() == []
