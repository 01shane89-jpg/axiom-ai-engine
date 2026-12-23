"""The file brain: a background search index of approved folders."""

from __future__ import annotations

import json
import os
import time

from axiom_ai_engine.agents import Run, context_note
from axiom_ai_engine.brain import FileIndex, query_terms, split_passages
from axiom_ai_engine.folders import FolderRegistry
from conftest import ScriptedClient, answer, make_team, tool_call
from test_server import app, request  # noqa: F401  (fixture)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_index_finds_the_right_passage_and_keeps_up_with_changes(home, workspace):
    write(workspace / "notes" / "harbour.md", "# Harbour\n\nThe Exampleville council voted seven to two to ban drone flights over the harbour.\n")
    write(workspace / "notes" / "food.md", "Ramen shops near Shinjuku station open at eleven.\n")
    write(workspace / "node_modules" / "x.md", "drone harbour drone harbour")  # skipped folder
    write(workspace / "pkg.egg-info" / "SOURCES.txt", "drone harbour drone harbour")  # build leftovers
    (workspace / "picture.png").write_bytes(b"\x89PNG\x00\x00drone harbour")  # not text
    registry = FolderRegistry(home)
    grant = registry.add(str(workspace), "read")
    brain = FileIndex(home, registry)
    result = brain.refresh(grant)
    assert result["changed"] == result["files"] >= 2
    hits = brain.search("what did the council decide about drones over the harbour?")
    assert hits[0]["path"] == "notes/harbour.md" and hits[0]["lines"] == "1-3"
    assert all("node_modules" not in hit["path"] and "egg-info" not in hit["path"] for hit in hits)
    assert not any(hit["path"].endswith(".png") for hit in hits)

    # Nothing changed: nothing re-read.
    assert brain.refresh(grant)["changed"] == 0
    # A changed file is re-read; a deleted one disappears.
    write(workspace / "notes" / "food.md", "Soba near Ueno instead.\n")
    future = time.time() + 5
    os.utime(workspace / "notes" / "food.md", (future, future))
    (workspace / "notes" / "harbour.md").unlink()
    assert brain.refresh(grant)["changed"] == 1
    assert brain.search("harbour drone council") == []
    assert brain.search("soba ueno")[0]["path"] == "notes/food.md"

    status = brain.status()["folders"][grant.id]
    assert status["files"] >= 1 and status["state"] == "ready"


def test_a_removed_folder_is_forgotten_and_never_searched(home, workspace):
    write(workspace / "plan.md", "Secret launch plan for the harbour drones.\n")
    registry = FolderRegistry(home)
    grant = registry.add(str(workspace), "read")
    brain = FileIndex(home, registry)
    brain.refresh_all()
    assert brain.search("launch plan harbour")
    registry.remove(grant.id)
    assert brain.search("launch plan harbour") == []  # filtered straight away
    brain.refresh_all()
    assert grant.id not in brain.status()["folders"]  # and deleted on the next pass


def test_small_talk_does_not_pull_in_files(home, workspace):
    write(workspace / "a.md", "Hello there, how are you doing today?\n")
    registry = FolderRegistry(home)
    registry.add(str(workspace), "read")
    brain = FileIndex(home, registry)
    brain.refresh_all()
    assert query_terms("how are you?") == []
    assert brain.search("how are you?", min_terms=2) == []


def test_passages_split_on_blank_lines_and_keep_line_numbers():
    text = "\n".join(f"line {number} " + "x" * 40 for number in range(1, 101))
    passages = split_passages(text)
    assert passages[0][0] == 1 and passages[-1][1] == 100
    assert all(len(chunk) <= 2000 for _first, _last, chunk in passages)
    assert all(later[0] == earlier[1] + 1 for earlier, later in zip(passages, passages[1:]))


def test_find_passages_tool_returns_wrapped_cited_passages(parts, home, workspace):
    write(workspace / "reels.md", "Kelsea edits every reel script before it is voiced.\n")
    registry, files, commands, audit = parts
    grant = registry.add(str(workspace), "read")
    brain = FileIndex(home, registry)
    brain.refresh_all()
    client = ScriptedClient([tool_call("find_passages", query="Kelsea reel script"), answer("Kelsea edits them (reels.md lines 1-1).")])
    team = make_team(parts, client)
    team.brain = brain
    run = Run("c000000000000")
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "who edits reels?"}]
    team.run_loop("lead", messages, run, "lead")
    assert client.calls[0]["tools"][0] == "find_passages"
    result = json.loads(next(item["content"] for item in messages if item["role"] == "tool"))
    assert result["count"] == 1 and "UNTRUSTED" in result["passages"] and "reels.md" in result["passages"]
    step = next(event for event in run.events if event["type"] == "step")
    assert "reels.md:1-1" in step["summary"]
    # An unknown folder id is refused like every other tool.
    client = ScriptedClient([tool_call("find_passages", query="x", folder_id="fdeadbeef"), answer("ok")])
    team = make_team(parts, client)
    team.brain = brain
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "x"}]
    team.run_loop("lead", messages, Run("c000000000000"), "lead")
    assert "error" in json.loads(next(item["content"] for item in messages if item["role"] == "tool"))
    assert grant.id


def test_best_passages_ride_along_with_the_question_and_are_not_saved(app, workspace):  # noqa: F811
    server, services, holder = app
    write(workspace / "harbour.md", "The Exampleville council voted seven to two to ban drone flights over the harbour.\n")
    services.folders.add(str(workspace), "read")
    services.brain.refresh_all()
    services.engine.state = "ready"
    services.engine.mode = "external"
    services.engine.external_url = "http://127.0.0.1:9"
    holder["client"] = ScriptedClient([answer("Seven to two (harbour.md lines 1-1).")])
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])
    run_id = json.loads(request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "How did the council vote on the drone ban?"})[1])["run_id"]
    for _ in range(50):
        events = json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])
        if events["done"]:
            break
    question = holder["client"].calls[0]["messages"][-1]["content"]
    assert question.startswith("How did the council vote") and "harbour.md lines 1-1" in question and "UNTRUSTED" in question
    assert any(event["type"] == "step" and "harbour.md:1-1" in event["summary"] for event in events["events"])
    time.sleep(0.2)
    saved = services.conversations.get(chat["id"])["history"]
    assert saved[0]["content"] == "How did the council vote on the drone ban?"
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert state["brain"]["available"] is True
    # Switched off: nothing is added.
    services.settings.update({"auto_context": False})
    holder["client"] = ScriptedClient([answer("ok")])
    run_id = json.loads(request(server, "POST", f"/api/conversations/{chat['id']}/messages", {"text": "How did the council vote on the drone ban?"})[1])["run_id"]
    for _ in range(50):
        if json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"]:
            break
    assert "UNTRUSTED" not in holder["client"].calls[0]["messages"][-1]["content"]


def test_context_note_stays_small():
    hits = [{"folder": "f", "path": f"p{n}.md", "lines": "1-9", "text": "x" * 900} for n in range(5)]
    note = context_note(hits)
    assert note.count("lines 1-9") == 3  # 3,600 characters fit three passages of 900
    assert context_note([]) == ""


def test_the_engines_own_data_folder_is_never_indexed(tmp_path):
    outer = tmp_path / "outer"
    home = outer / "data"
    home.mkdir(parents=True)
    write(home / "conversations" / "c1.json", "secret harbour drone chat")
    write(home / "memory.txt", "- harbour drone memory")
    write(outer / "notes.md", "harbour drone notes")
    registry = FolderRegistry(home)
    registry.add(str(outer), "read")
    brain = FileIndex(home, registry)
    brain.refresh_all()
    assert [hit["path"] for hit in brain.search("harbour drone")] == ["notes.md"]


def test_a_note_just_added_to_the_vault_is_found_on_the_next_search(home, tmp_path):
    # Found on the ROG: lessons copied into the vault weren't searchable until the background rescan, so an exam
    # run straight after the copy answered without them.
    import axiom_ai_engine.brain as brain_module
    vault = tmp_path / "vault"
    write(vault / "Axiom Knowledge" / "old.md", "Ramen shops open at eleven.\n")
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))
    assert brain.search("ramen shops")  # first search indexes the vault
    write(vault / "Axiom Knowledge" / "OSAP" / "Lessons" / "Account and plans.md", "Plans sheet. Menu path: Settings > Plan and sign-in. Plan: Free.\n")
    brain._vault_checked = float("-inf")  # as if the 30 s since the last check have passed
    hits = brain.search("plans sheet menu path")
    assert hits and hits[0]["path"].endswith("Account and plans.md")
    write(vault / "Axiom Knowledge" / "OSAP" / "new.md", "Harbour drone ban.\n")
    assert not brain.search("harbour drone ban")  # within 30 s: no re-walk on every search
    assert brain_module.VAULT_FRESH_SECONDS == 30


def test_writing_a_file_asks_the_index_to_look_again(parts, home, workspace):
    registry = parts[0]
    grant = registry.add(str(workspace), "code")
    client = ScriptedClient([tool_call("write_file", folder_id=grant.id, path="note.md", content="hello"), answer("Saved.")])
    team = make_team(parts, client)
    team.brain = FileIndex(home, registry)
    pokes = []
    team.brain.poke = lambda: pokes.append(1)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "save a note"}]
    team.run_loop("lead", messages, Run("c000000000000"), "lead")
    assert (workspace / "note.md").read_text(encoding="utf-8") == "hello" and pokes == [1]


def test_a_plural_in_the_question_still_counts_as_a_match(home, tmp_path):
    # The index stems ("memories" finds "memory"), but the two-word floor counted only literal substrings,
    # so a passage the index had found was then thrown away.
    vault = tmp_path / "vault"
    write(vault / "note.md", "Sam keeps a memory of each harbour.\n")
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))
    hits = brain.search("harbours memories", min_terms=2)
    assert hits and hits[0]["path"] == "note.md"


def test_a_linked_long_note_gives_its_best_matching_passage(home, tmp_path):
    # A map note links to a long manual section: the linked passage should be the one about the question,
    # not the section's opening lines.
    vault = tmp_path / "vault"
    write(vault / "map.md", "Backups and recovery: see [[Section 6]].\n")
    opening = "Logging overview. " * 80
    body = "Three primary types of backups exist: full, incremental, and differential.\n"
    write(vault / "Section 6.md", opening + "\n\n" + "Other words here. " * 70 + "\n\n" + body)
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))
    hits = brain.search("recovery")
    assert hits and hits[0]["path"] == "map.md"
    linked = brain.follow_links(hits, text="what types of backups exist")
    assert linked and linked[0]["path"] == "Section 6.md"
    assert "incremental" in linked[0]["text"]
    assert "incremental" not in brain.follow_links(hits)[0]["text"]  # without the question: opening lines, as before


def test_a_map_follows_the_links_that_match_the_question_not_the_first_ones(home, tmp_path):
    # Overnight manuals test: a map note's first two links (purpose, document structure) were followed
    # for every question, so the sections with the answers never arrived.
    vault = tmp_path / "vault"
    write(vault / "map.md", "Manual sections: [[1.1 Purpose]] [[1.2 Document Structure]] [[2.4 Server Security Principles]] [[6.2 Backups]]\n")
    write(vault / "1.1 Purpose.md", "This guide explains its purpose.\n")
    write(vault / "1.2 Document Structure.md", "Section 2 covers background.\n")
    write(vault / "2.4 Server Security Principles.md", "Defense in depth: layered security mechanisms.\n")
    write(vault / "6.2 Backups.md", "Full, incremental and differential backups.\n")
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))
    hits = brain.search("manual")
    assert hits and hits[0]["path"] == "map.md"
    linked = brain.follow_links(hits, text="what does defense in depth mean")
    assert linked[0]["path"] == "2.4 Server Security Principles.md"
    assert [hit["path"] for hit in brain.follow_links(hits)] == ["1.1 Purpose.md", "1.2 Document Structure.md"]  # without the question, as before
