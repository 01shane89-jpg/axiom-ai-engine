"""The chat menu: pin, unread, archive, sections, and delete that can be undone."""

from __future__ import annotations

import json
import os
import time

from axiom_ai_engine.store import TRASH_DAYS, ConversationStore
from test_server import app, request  # noqa: F401  (fixture)


def post(server, path, body):
    status, data, _ = request(server, "POST", path, body)
    return status, json.loads(data)


def listed(server, chat_id):
    state = json.loads(request(server, "GET", "/api/state")[1])
    return next((item for item in state["conversations"] if item["id"] == chat_id), None)


def test_pin_unread_archive_and_section_are_saved_and_listed(app):  # noqa: F811
    server, *_ = app
    _, chat = post(server, "/api/conversations", {})
    before = listed(server, chat["id"])
    assert (before["pinned"], before["unread"], before["archived"], before["section"]) == (False, False, False, None)
    status, updated = post(server, f"/api/conversations/{chat['id']}", {"pinned": True, "unread": True, "section": "  Reels   drafts "})
    assert status == 200 and updated["pinned"] and updated["unread"] and updated["section"] == "Reels drafts"
    item = listed(server, chat["id"])
    assert item["pinned"] and item["unread"] and item["section"] == "Reels drafts"
    assert item["updated_at"] == before["updated_at"]  # menu changes are not new activity
    post(server, f"/api/conversations/{chat['id']}", {"archived": True, "pinned": False, "unread": False, "section": None})
    item = listed(server, chat["id"])
    assert item["archived"] and not item["pinned"] and not item["unread"] and item["section"] is None


def test_bad_menu_values_are_refused(app):  # noqa: F811
    server, *_ = app
    _, chat = post(server, "/api/conversations", {})
    assert post(server, f"/api/conversations/{chat['id']}", {"pinned": "yes"})[0] == 400
    assert post(server, f"/api/conversations/{chat['id']}", {"archived": 1})[0] == 400
    assert post(server, f"/api/conversations/{chat['id']}", {"section": 5})[0] == 400
    assert post(server, f"/api/conversations/{chat['id']}", {"section": "x" * 121})[0] == 400
    assert post(server, "/api/conversations/c000000000000", {"pinned": True})[0] == 404


def test_delete_can_be_undone(app):  # noqa: F811
    server, services, _ = app
    _, chat = post(server, "/api/conversations", {})
    status, data, _ = request(server, "DELETE", f"/api/conversations/{chat['id']}")
    assert status == 200 and json.loads(data) == {"deleted": True}
    assert listed(server, chat["id"]) is None
    assert request(server, "GET", f"/api/conversations/{chat['id']}")[0] == 404
    assert post(server, f"/api/conversations/{chat['id']}/restore", {}) == (200, {"restored": True})
    assert listed(server, chat["id"]) is not None
    # Restoring twice, or a chat that was never deleted, is refused.
    assert post(server, f"/api/conversations/{chat['id']}/restore", {})[0] == 404


def test_old_trash_is_emptied_and_recent_trash_is_kept(home):
    store = ConversationStore(home)
    old, recent = store.create(), store.create()
    store.delete(old["id"])
    store.delete(recent["id"])
    stale = time.time() - (TRASH_DAYS + 1) * 86400
    os.utime(store.trash / f"{old['id']}.json", (stale, stale))
    ConversationStore(home)  # the app starting again
    assert not (store.trash / f"{old['id']}.json").exists()
    assert store.restore(recent["id"])
    assert not store.restore(old["id"])


def test_old_chats_without_menu_fields_still_list(home):
    store = ConversationStore(home)
    chat = store.create()
    path = store.root / f"{chat['id']}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in ("section",):
        data.pop(key, None)
    path.write_text(json.dumps(data), encoding="utf-8")
    item = next(entry for entry in store.list() if entry["id"] == chat["id"])
    assert item["section"] is None and item["pinned"] is False
