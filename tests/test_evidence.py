"""Looking things up in the room: only the short list, only what passes the checks, never without end."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from axiom_ai_engine import room as module
from axiom_ai_engine.evidence import MAX_LOOKS, Evidence, requests_in
from axiom_ai_engine.room import DAILY_LIMIT
from test_room import KEY, made, on, say  # noqa: F401  (fixtures)
from test_server import app  # noqa: F401  (fixture)

RUNS = "# How the failed runs ended\n11 ran out of steps.\n8 were tested and not fixed.\n"


@pytest.fixture
def built(made):  # noqa: F811
    folder = made.room.home / module.BUILD_FOLDER
    folder.mkdir()
    (folder / "failed runs.md").write_text(RUNS, encoding="utf-8")
    on(made)
    made.folder, made.claude = folder, made.seats["claude"]
    return made


def looks(made, *replies):  # noqa: F811
    """Claude gives these replies in turn; returns its message and what it was sent each time."""
    made.claude.say = lambda count: replies[min(count, len(replies)) - 1]
    return say(made, seats=["claude"])[-1], made.claude.heard


def test_a_seat_opens_what_it_needs_and_then_answers(built):
    message, heard = looks(built, "OPEN build/failed runs.md 2-3\nFIND steps", "Eleven ran out of steps (build/failed runs.md, line 2).")
    assert any(line.startswith("build/failed runs.md (3 lines) How the failed runs ended") for line in heard[0]["files"])
    assert heard[0]["opened"] == [] and [sent["looks_left"] for sent in heard] == [MAX_LOOKS, MAX_LOOKS - 1]
    opened, found = heard[1]["opened"]
    assert opened == {"asked": "OPEN build/failed runs.md 2-3", "text": "2: 11 ran out of steps.\n3: 8 were tested and not fixed."}
    assert "build/failed runs.md 2: 11 ran out of steps." in found["text"]
    assert message["text"].startswith("Eleven") and message["opened"][0] == "build/failed runs.md, lines 2 to 3 of 3"
    # The next one hears where it came from, and can open the same lines.
    say(built, "And you?", seats=["chatgpt"])
    assert built.seats["chatgpt"].heard[0]["messages"][1]["opened"] == message["opened"]


def test_the_assistant_can_look_too(built):
    replies = ["OPEN build/failed runs.md", "Now I know."]
    built.room._ask_sam = lambda messages: (built.sam.append(messages), replies[len(built.sam) - 1])[1]
    built.room._sam_chars = lambda: 30_000
    message = say(built, seats=["sam"])[-1]
    assert message["text"] == "Now I know." and "11 ran out of steps" in built.sam[1][1]["content"]


def test_nothing_outside_the_list_opens(built, tmp_path):
    (built.room.home / "settings.json").write_text('{"private": "zqmark-1"}', encoding="utf-8")
    (tmp_path / "secret.md").write_text("zqmark-2", encoding="utf-8")
    names = ["settings.json", "../settings.json", "build/../settings.json", str(tmp_path / "secret.md"), "code/../../../README.md", "C:/Windows/win.ini"]
    message, heard = looks(built, "\n".join(f"OPEN {name}" for name in names), "FIND zqmark-", "No.")
    assert all(item["text"].startswith("Not opened") for item in heard[1]["opened"]) and len(heard[1]["opened"]) == len(names)
    assert heard[2]["opened"][-1]["text"] == "Found nowhere in the files on the list."
    assert "private" not in json.dumps(heard) and message["text"] == "No."


def test_a_file_that_fails_the_checks_is_never_listed_opened_or_found(built):
    built.tests = [SimpleNamespace(task="Work out which of the three harbours the vessel reached first.", ideal="")]
    bad = {"key.md": f"zqmark {KEY}", "here.md": f"zqmark {module.KEEP_HERE}", "sealed.md": "zqmark work out which of the three harbours the vessel reached first.", "bytes.md": None}
    for name, text in bad.items():
        (built.folder / name).write_bytes(b"\xff\xfezqmark" if text is None else text.encode())
    _, heard = looks(built, "FIND zqmark\n" + "\n".join(f"OPEN build/{name} 1-1" for name in bad), "ok")
    assert not any(name in line for name in bad for line in heard[0]["files"])
    assert "Found nowhere" in heard[1]["opened"][0]["text"] and all("Not opened" in item["text"] for item in heard[1]["opened"][1:])


def test_a_linked_document_is_not_offered(built, tmp_path):
    (tmp_path / "private.md").write_text("private")
    try:
        (built.folder / "link.md").symlink_to(tmp_path / "private.md")
    except OSError:
        pytest.skip("links need a privilege here")
    assert "build/link.md" not in built.room._names(built.room._files())


def test_looking_ends(built):
    message, heard = looks(built, "FIND steps")
    assert len(heard) == MAX_LOOKS + 1 and heard[-1]["looks_left"] == 0
    assert message["error"] and "gave no answer" in message["text"]


def test_each_look_counts_towards_the_day(built):
    built.room._count("claude", answers=DAILY_LIMIT - 2)
    message, heard = looks(built, "FIND steps", "Done.")
    assert message["text"] == "Done." and heard[-1]["looks_left"] == 0
    assert built.room._today(built.room._setup())["claude"]["answers"] == DAILY_LIMIT


def test_the_switch_and_safe_mode_stop_it_half_way(built):
    for stop in (lambda: built.room.switch(module.FILES, False), lambda: setattr(built, "locked", True)):
        before = len(built.claude.heard)
        built.claude.say = lambda count, stop=stop: (stop(), "FIND steps")[1]
        message = say(built, seats=["claude"])[-1]
        assert message["error"] and len(built.claude.heard) == before + 1
        built.room.switch(module.FILES, True)
    built.locked = False


def test_switched_off_nothing_is_listed_and_a_request_is_only_text(built):
    built.room.switch(module.FILES, False)
    message, heard = looks(built, "FIND steps")
    assert "files" not in heard[0] and len(heard) == 1 and message["text"] == "FIND steps"
    assert built.room.status()["files"] == {"id": "files", "on": False}


def test_a_request_with_a_key_in_it_goes_nowhere(built):
    message, heard = looks(built, f"FIND {KEY}")
    assert message["error"] and len(heard) == 1 and KEY not in json.dumps(message)


def test_the_log_and_the_projects_copy_name_what_was_opened(built, tmp_path):
    folder, log = tmp_path / "answers", []
    folder.mkdir()
    built.room._project_folder = lambda: str(folder)
    built.room._record = lambda event, **more: log.append((event, more))
    looks(built, "OPEN build/failed runs.md\nFIND my words", "ok")
    copy = json.loads((folder / "rooms" / f"{built.id}.json").read_text(encoding="utf-8"))
    assert copy["messages"][1]["opened"][0].startswith("build/failed runs.md")
    assert next(more["names"] for event, more in log if event == "room_opened") == ["build/failed runs.md"] and "my words" not in json.dumps(log)


def test_an_answer_is_not_taken_for_a_request():
    assert requests_in("Sure:\n```\nOPEN code/agents.py 10-20\n- FIND `overflow`\n```") == [("OPEN", "code/agents.py 10-20"), ("FIND", "overflow")]
    assert requests_in("OPEN questions remain.\n" + "The loop ends too early. " * 30) == []
    assert requests_in("I would open the file and find the loop.") == []


def test_a_small_model_gets_names_and_pieces_that_fit():
    files = {"build/runs.md": RUNS, **{f"code/file{number}.py": "x = 1\n" * 3000 for number in range(200)}}
    evidence = Evidence(files, files.get, 12_000)
    index = evidence.index()
    assert index[0] == "build/runs.md How the failed runs ended" and "more" in index[-1] and len(json.dumps(index)) <= 2000
    evidence.look([("OPEN", "code/file1.py"), ("OPEN", "build/runs.md")])
    assert "stopped at line" in evidence.opened[0]["text"] and "8 were tested" in evidence.opened[1]["text"]
    assert sum(len(item["text"]) for item in evidence.opened) < 4300


def test_the_new_question_stands_by_itself(built):
    looks(built, "First answer.")
    say(built, "So what do we agree on?", seats=["claude"])
    assert built.claude.heard[-1]["owner_asks_now"] == "So what do we agree on?"


def test_earlier_rooms_can_be_read_without_errors_or_what_was_shared_there(built):
    built.room.add_document(built.id, "report.txt", b"Shared words.")
    looks(built, "We tried a finish check. It did not help.")
    built.claude.say = lambda _: (_ for _ in ()).throw(module.RoomError("C:/private/path is missing"))
    say(built, "And then?", seats=["claude"])
    old, built.id = built.id, built.room.create()["id"]
    built.claude.heard.clear()
    _, heard = looks(built, f"OPEN rooms/{old}\nFIND finish check", "It was tried.")
    assert any(line.startswith(f"rooms/{old} ") and "How do we make Sam faster?" in line for line in heard[0]["files"])
    text = heard[1]["opened"][0]["text"]
    assert "It did not help." in text and "documents/report.txt" in text and "Shared words" not in text and "private/path" not in text
    assert f"rooms/{old} " in heard[1]["opened"][1]["text"]


def test_a_private_chat_with_the_assistant_is_not_on_the_list(app):  # noqa: F811
    server, services, holder = app
    chat = services.conversations.create() if hasattr(services.conversations, "create") else None
    names = services.room._names(services.room._files())
    assert names and all(name.split("/")[0] in ("code", "plan", "notes", "build", "rooms", "test scores") for name in names)
    assert chat is None or not any(str(chat.get("id") if isinstance(chat, dict) else chat) in name for name in names)


def test_the_folders_and_the_tests_are_read_once_an_answer(built, monkeypatch):
    listed, tests = [], []
    files = built.room._files
    monkeypatch.setattr(built.room, "_files", lambda: listed.append(1) or files())
    monkeypatch.setattr(built.room, "_tests", lambda: tests.append(1) or [])
    built.room._answer(built.id, "claude", threading.Event())
    assert len(listed) == 1 and len(tests) < 5
