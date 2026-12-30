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


def test_auto_context_searches_the_ask_not_the_pasted_material(app, workspace):  # noqa: F811
    _server, services, _holder = app
    write(workspace / "harbour.md", "The Exampleville council voted seven to two to ban drone flights over the harbour.\n")
    write(workspace / "mines.md", "Exercise material, fictional source, Dec 2026: tankers struck mines near the strait.\n")
    services.folders.add(str(workspace), "read")
    services.brain.refresh_all()
    team = type("T", (), {"extras": lambda self: {"files_on": True}})()
    settings = {"auto_context": True}
    message = "Explain how the council voted on the drone ban.\n- Exercise material, fictional source, Dec 2026: notes from the session."
    paths = [hit["path"] for hit in services.context_for(team, settings, message)]
    assert "harbour.md" in paths and "mines.md" not in paths
    # Without material after it, the whole message is searched as before.
    assert [hit["path"] for hit in services.context_for(team, settings, "tankers struck mines near the strait?")] == ["mines.md"]


def test_a_later_passage_is_found_by_the_name_of_the_document_it_belongs_to(home, workspace):
    # The document's name sits in the folder and note names, not in the passage itself.
    filler = "\n\n".join(f"Section {n}. Routine setup steps for the server, item {n}." * 4 for n in range(12))
    write(workspace / "Manual SP 900-777 Mail Servers" / "777 2.4 Principles.md",
          filler + "\n\nLayered protection: several independent safeguards, so one failure does not open the system.\n")
    write(workspace / "Manual SP 900-120 Introduction" / "120 2.6 Overview.md",
          "Layered protection combines administrative and technical safeguards.\n")
    for n in range(20):
        write(workspace / f"other {n}" / f"note {n}.md", f"Note {n}: a manual on garden protection and layered cakes.\n")
    registry = FolderRegistry(home)
    brain = FileIndex(home, registry)
    brain.refresh(registry.add(str(workspace), "read"))
    hits = brain.search("What does Manual SP 900-777 say about layered protection?", limit=3, min_terms=2)
    assert hits[0]["path"].startswith("Manual SP 900-777") and "independent safeguards" in hits[0]["text"]
    # The title only ranks; what is shown and cited is still the passage itself.
    assert "Manual SP 900-777" not in hits[0]["text"]


def test_an_index_from_before_titles_is_rebuilt(home, workspace):
    import sqlite3
    write(workspace / "notes" / "harbour.md", "The council voted to ban drone flights over the harbour.\n")
    (home / "index").mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(home / "index" / "brain.db") as db:
        db.execute("CREATE TABLE files (folder_id TEXT, path TEXT, mtime REAL, size INTEGER, PRIMARY KEY (folder_id, path))")
        db.execute("CREATE VIRTUAL TABLE passages USING fts5(text, folder_id UNINDEXED, path UNINDEXED, start_line UNINDEXED, end_line UNINDEXED)")
        db.execute("INSERT INTO files VALUES ('x', 'notes/harbour.md', 0, 0)")
    registry = FolderRegistry(home)
    brain = FileIndex(home, registry)
    grant = registry.add(str(workspace), "read")
    result = brain.refresh(grant)
    assert result["changed"] == result["files"] >= 1
    assert brain.search("drone flights over the harbour")[0]["path"] == "notes/harbour.md"


def test_only_titles_with_a_document_number_are_searched():
    from axiom_ai_engine.brain import passage_title
    assert passage_title("NIST SP 800-123 Server Security/123 2.4 Principles.md") == "NIST 800 123 Server Security 123 Principles"
    assert passage_title("OSAP/Lessons index.md") == ""
    assert passage_title("Course/1 Axiom course 03.md") == ""
