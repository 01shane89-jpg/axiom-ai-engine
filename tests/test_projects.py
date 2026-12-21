"""Renaming chats and grouping them into projects."""

from __future__ import annotations

import json

import pytest

from axiom_ai_engine.store import ConversationStore, ProjectStore
from conftest import ScriptedClient, answer
from test_server import app, request  # noqa: F401  (fixture)


def post(server, path, body):
    status, data, _ = request(server, "POST", path, body)
    return status, json.loads(data)


def test_rename_and_move_a_chat(app):  # noqa: F811
    server, services, _ = app
    _, chat = post(server, "/api/conversations", {})
    status, project = post(server, "/api/projects", {"name": "  Reel   scripts "})
    assert status == 200 and project["name"] == "Reel scripts"
    status, updated = post(server, f"/api/conversations/{chat['id']}", {"title": "Exampleville drones", "project_id": project["id"]})
    assert status == 200 and updated == {"id": chat["id"], "title": "Exampleville drones", "project_id": project["id"], "section": None, "pinned": False, "unread": False, "archived": False}
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert state["projects"] == [project]
    listed = next(item for item in state["conversations"] if item["id"] == chat["id"])
    assert listed["title"] == "Exampleville drones" and listed["project_id"] == project["id"]
    # Moving out again.
    assert post(server, f"/api/conversations/{chat['id']}", {"project_id": None})[1]["project_id"] is None
    log = (services.audit.path.read_text(encoding="utf-8") if hasattr(services.audit, "path") else "")
    assert "Exampleville" not in log  # names of chats are not written to the activity log


def test_bad_names_and_unknown_projects_are_refused(app):  # noqa: F811
    server, *_ = app
    _, chat = post(server, "/api/conversations", {})
    assert post(server, f"/api/conversations/{chat['id']}", {"title": "   "})[0] == 400
    assert post(server, f"/api/conversations/{chat['id']}", {"title": "x" * 121})[0] == 400
    assert post(server, f"/api/conversations/{chat['id']}", {"project_id": "p0000000000"})[0] == 400
    assert post(server, f"/api/conversations/{chat['id']}", {"project_id": 5})[0] == 400
    assert post(server, f"/api/conversations/{chat['id']}", {})[0] == 400
    assert post(server, "/api/projects", {"name": ""})[0] == 400
    assert post(server, "/api/conversations", {"project_id": "p0000000000"})[0] == 400
    assert request(server, "DELETE", "/api/projects/p0000000000")[0] == 404
    assert post(server, "/api/projects/p0000000000", {"name": "x"})[0] == 404


def test_new_chat_in_a_project_and_deleting_the_project_keeps_its_chats(app):  # noqa: F811
    server, *_ = app
    _, project = post(server, "/api/projects", {"name": "OSAP"})
    _, chat = post(server, "/api/conversations", {"project_id": project["id"]})
    assert chat["project_id"] == project["id"]
    assert post(server, f"/api/projects/{project['id']}", {"name": "OSAP reels"})[1]["name"] == "OSAP reels"
    status, data, _ = request(server, "DELETE", f"/api/projects/{project['id']}")
    assert status == 200 and json.loads(data) == {"deleted": True, "chats_kept": 1}
    state = json.loads(request(server, "GET", "/api/state")[1])
    assert state["projects"] == []
    assert next(item for item in state["conversations"] if item["id"] == chat["id"])["project_id"] is None


def test_a_renamed_chat_keeps_its_name_after_the_first_message(home):
    store = ConversationStore(home)
    chat = store.create()
    store.update(chat["id"], title="My name")
    store.save_turn(chat["id"], {"user": "hello there", "final": "hi"}, [])
    assert store.get(chat["id"])["title"] == "My name"
    other = store.create()
    store.save_turn(other["id"], {"user": "hello there", "final": "hi"}, [])
    assert store.get(other["id"])["title"] == "hello there"


def test_old_chats_without_a_project_still_list(home):
    store = ConversationStore(home)
    chat = store.create()
    path = store.root / f"{chat['id']}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["project_id"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert store.list()[0]["project_id"] is None


def test_damaged_projects_file_does_not_break_the_app(home):
    (home / "projects.json").write_text("{not json", encoding="utf-8")
    projects = ProjectStore(home)
    assert projects.list() == []
    with pytest.raises(KeyError):
        projects.rename("p0000000000", "x")
    created = projects.create("Fresh")
    assert projects.exists(created["id"])
