"""The brain record and the shadow search: what they keep, what they refuse, and that they change no answer."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from types import SimpleNamespace

import pytest

from axiom_ai_engine import braincheck, shadow as shadow_module
from axiom_ai_engine.brain import FileIndex
from axiom_ai_engine.brainrecord import BrainRecord, RecordError, pair_up
from axiom_ai_engine.config import SettingsError, validate_settings, DEFAULT_SETTINGS
from axiom_ai_engine.folders import FolderRegistry
from axiom_ai_engine.meaning import Embedder, MeaningError
from axiom_ai_engine.shadow import Searcher, Shadow, merge
from conftest import ScriptedClient, answer
from test_server import app, request  # noqa: F401  (fixture)

np = pytest.importorskip("numpy")

LONG = "\n\n".join(f"Paragraph {n}. " + f"word{n} " * 90 for n in range(6))  # several passages


class WordModel:
    """Stands in for the text model: a passage and a question are close when they share words,
    and "boat" counts as "vessel", which word search can't know."""

    name = "stand-in"
    same = {"boat": "vessel", "boats": "vessel", "vessels": "vessel"}

    def _one(self, text):
        vector = np.zeros(256, dtype=np.float32)
        for word in text.lower().replace(".", " ").replace("?", " ").split():
            vector[int(hashlib.sha256(self.same.get(word, word).encode()).hexdigest(), 16) % 256] += 1
        return vector / (np.linalg.norm(vector) or 1)

    def passages(self, texts):
        return np.stack([self._one(text) for text in texts])

    question = _one


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def setup(home, tmp_path):
    notes = tmp_path / "notes"
    write(notes / "harbour.md", "The vessel left the quay before sunrise.\n")
    write(notes / "long.md", LONG)
    registry = FolderRegistry(home)
    grant = registry.add(str(notes), "read")
    brain = FileIndex(home, registry)
    brain.refresh_all()
    searcher = Searcher(home, brain)
    searcher.embedder = WordModel()
    searcher.sync()
    searcher.embed()
    return SimpleNamespace(home=home, notes=notes, registry=registry, grant=grant, brain=brain, searcher=searcher, record=searcher.record)


def again(s):
    s.brain.refresh_all()
    s.searcher.sync()
    s.searcher.embed()


def ids(s):
    return {(unit["path"], unit["start_line"]): unit["id"] for unit in s.record.units([s.grant.id])}


def touch(path, seconds):
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + seconds))


# ---- ids ------------------------------------------------------------------------------
def test_ids_survive_a_rename_and_an_edit(setup):
    before = ids(setup)
    (setup.notes / "sub").mkdir()
    os.replace(setup.notes / "long.md", setup.notes / "sub" / "renamed.md")
    again(setup)
    after = ids(setup)
    assert {line: key for (path, line), key in before.items() if path == "long.md"} == {line: key for (path, line), key in after.items() if path == "sub/renamed.md"}

    lines = LONG.replace("word3 ", "other ", 2)
    write(setup.notes / "sub" / "renamed.md", lines)
    touch(setup.notes / "sub" / "renamed.md", 5)
    again(setup)
    assert set(ids(setup).values()) == set(after.values())
    with sqlite3.connect(setup.record.path) as db:
        assert sorted(row[0] for row in db.execute("SELECT version FROM unit"))[-2:] == [1, 2]  # only the edited passage moved on
        assert db.execute("SELECT version FROM source WHERE path = 'sub/renamed.md'").fetchone()[0] == 2
    db.close()


def test_a_copy_gets_its_own_ids_and_a_returning_file_gets_its_old_ones(setup):
    before = ids(setup)
    write(setup.notes / "copy.md", "The vessel left the quay before sunrise.\n")
    again(setup)
    assert ids(setup)[("copy.md", 1)] != before[("harbour.md", 1)] == ids(setup)[("harbour.md", 1)]
    text = (setup.notes / "harbour.md").read_bytes()
    (setup.notes / "harbour.md").unlink()
    (setup.notes / "copy.md").unlink()
    again(setup)
    assert ("harbour.md", 1) not in ids(setup)
    (setup.notes / "harbour.md").write_bytes(text)
    again(setup)
    assert ids(setup)[("harbour.md", 1)] == before[("harbour.md", 1)]


def test_passages_are_paired_by_their_words_then_by_their_place():
    assert pair_up(["a", "b", "c"], ["a", "x", "c"]) == [0, 1, 2]  # edited in place
    assert pair_up(["a", "b", "c"], ["c", "a", "b"]) == [2, 0, 1]  # moved
    assert pair_up(["a", "b"], ["a", "new", "b"]) == [0, None, 1]  # added
    assert pair_up(["a", "b", "c"], ["a", "c"]) == [0, 2]  # removed
    assert pair_up(["a", "a"], ["a", "a", "a"]).count(None) == 1  # the same words twice


def test_every_index_can_be_deleted_and_comes_back_the_same(setup):
    asks = ["when did the boat leave", "word2 paragraph", "quay"]
    answers = [setup.searcher.compare(ask) for ask in asks]
    before = ids(setup)
    for _ in range(2):
        for name in os.listdir(setup.home / "index"):
            (setup.home / "index" / name).unlink()
        brain = FileIndex(setup.home, setup.registry)
        brain.refresh_all()
        searcher = Searcher(setup.home, brain)
        searcher.embedder = WordModel()
        assert searcher.sync() == 0  # the record already knows every file
        assert searcher.embed() == 0
        assert [searcher.compare(ask) for ask in asks] == answers
        assert {(unit["path"], unit["start_line"]): unit["id"] for unit in searcher.record.units([setup.grant.id])} == before


def test_the_original_and_its_reader_are_recorded(setup):
    with sqlite3.connect(setup.record.path) as db:
        sha = hashlib.sha256((setup.notes / "harbour.md").read_bytes()).hexdigest()
        assert db.execute("SELECT s.sha256, d.source_sha256, d.tool FROM source s JOIN derived d ON d.source_id = s.id WHERE s.path = 'harbour.md'").fetchall() == [(sha, sha, "text")]
    db.close()


# ---- permission -------------------------------------------------------------------------
def test_what_a_chat_may_not_see_is_never_scored_or_kept(setup, tmp_path):
    other = tmp_path / "other"
    write(other / "secret.md", "The vessel codename is Lantern.\n")
    write(setup.notes / "node_modules" / "x.md", "vessel vessel vessel")
    grant = setup.registry.add(str(other), "read")
    again(setup)
    found = setup.searcher.compare("boat codename")
    assert any(place[1] == "secret.md" for place in found["places"])
    assert not any("node_modules" in place[1] for place in found["places"])
    secret = next(unit for place, unit in found["places"].items() if place[1] == "secret.md")

    setup.registry.remove(grant.id)
    compared = []
    real = setup.searcher.vectors.search
    setup.searcher.vectors.search = lambda question, units, *rest: compared.extend(unit["id"] for unit in units) or real(question, units, *rest)
    found = setup.searcher.compare("boat codename")  # before any new sync
    assert compared and secret not in compared and secret not in found["both"] and secret not in found["words"]
    again(setup)
    with sqlite3.connect(setup.searcher.vectors.path) as db:
        assert db.execute("SELECT count(*) FROM vector WHERE unit_id = ?", (secret,)).fetchone()[0] == 0
    db.close()


def test_retired_and_quarantined_items_are_not_offered(setup):
    unit = ids(setup)[("harbour.md", 1)]
    assert unit in setup.searcher.compare("boat quay")["both"]
    setup.record.decide(unit, "quarantined", authority="owner", actor="tester", reason="looks planted", expected_version=1)
    found = setup.searcher.compare("boat quay")
    assert unit not in found["both"] and unit not in found["words"]


# ---- authority ----------------------------------------------------------------------------
@pytest.mark.parametrize("authority", ["model", "index", "assistant", "", "Owner"])
def test_only_the_owner_changes_a_status(setup, authority):
    unit = ids(setup)[("harbour.md", 1)]
    with pytest.raises(RecordError):
        setup.record.decide(unit, "tested", authority=authority, actor="x", reason="because", expected_version=1)
    assert setup.record.decisions(unit) == []


def test_the_database_itself_refuses_a_status_without_a_decision(setup):
    unit = ids(setup)[("harbour.md", 1)]
    setup.record.decide(unit, "tested", authority="owner", actor="tester", reason="passed", expected_version=1)
    db = sqlite3.connect(setup.record.path)
    try:
        for statement in (
            "UPDATE unit SET status = 'approved' WHERE id = ?",
            "UPDATE unit SET status = 'approved', decision_id = 'd_made_up' WHERE id = ?",
            "UPDATE unit SET text_sha256 = 'other' WHERE id = ?",  # an approval can't follow new words
            "INSERT INTO unit (id, source_id, place, start_line, end_line, text_sha256, status, added_at, changed_at) SELECT 'u_new', source_id, 9, 1, 1, 'x', 'approved', '', '' FROM unit WHERE id = ?",
            "DELETE FROM decision WHERE unit_id = ?",
            "UPDATE decision SET reason = 'x' WHERE unit_id = ?",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement, (unit,))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO decision VALUES ('d_x', '', 'sam', 'model', ?, '', 1, 'tested', 'approved', 'x')", (unit,))
    finally:
        db.close()


def test_an_approval_lapses_when_the_words_change_and_is_refused_on_an_old_view(setup):
    unit = ids(setup)[("harbour.md", 1)]
    for status in ("tested", "approved"):
        setup.record.decide(unit, status, authority="owner", actor="tester", reason="read it", expected_version=1)
    write(setup.notes / "harbour.md", "The vessel left the quay after sunset.\n")
    touch(setup.notes / "harbour.md", 5)
    again(setup)
    row = next(item for item in setup.record.units([setup.grant.id]) if item["id"] == unit)
    assert (row["status"], row["version"]) == ("proposed", 2)
    with pytest.raises(RecordError):
        setup.record.decide(unit, "tested", authority="owner", actor="tester", reason="old view", expected_version=1)
    assert [item["new_status"] for item in setup.record.decisions(unit)] == ["tested", "approved"]


def test_a_skipped_step_is_refused(setup):
    with pytest.raises(RecordError):
        setup.record.decide(ids(setup)[("harbour.md", 1)], "approved", authority="owner", actor="tester", reason="in a hurry", expected_version=1)


# ---- events ----------------------------------------------------------------------------------
def test_an_event_delivered_twice_is_recorded_once_and_holds_no_words(setup):
    place = (setup.grant.id, "harbour.md", "1-1")
    question = "when did the boat leave the quay"
    assert Shadow.log(setup.searcher, "run1", question, [place]) is True
    assert Shadow.log(setup.searcher, "run1", question, [place]) is False
    events = setup.record.events()
    assert len(events) == 1 and events[0]["data"]["today"] == [ids(setup)[("harbour.md", 1)]]
    raw = setup.record.path.read_bytes()
    for words in (b"sunrise", b"vessel", b"boat", b"when did", b"word3"):
        assert words not in raw


@pytest.mark.parametrize("data", [{"ask": "when did it leave"}, {"today": ["harbour.md"]}, {"some words here": 1}, {"today": [b"x"]}])
def test_events_refuse_words(setup, data):
    with pytest.raises(RecordError):
        setup.record.event("run2", "search", data)


def test_a_newer_layout_is_left_alone(home):
    record = BrainRecord(home)
    with sqlite3.connect(record.path) as db:
        db.execute("UPDATE meta SET value = '99'")
    db.close()
    with pytest.raises(RecordError):
        BrainRecord(home)


# ---- search ------------------------------------------------------------------------------------
def test_meaning_finds_what_shares_no_word(setup):
    unit = ids(setup)[("harbour.md", 1)]
    found = setup.searcher.compare("boats")
    assert unit not in found["words"] and found["meaning"][0][0] == unit and unit in found["both"]


def test_merging_ranks_what_both_searches_found_first():
    assert merge([["a", "b"], ["b", "c"]], 3) == ["b", "a", "c"]


def test_a_missing_model_is_said_plainly(tmp_path):
    with pytest.raises(MeaningError):
        Embedder(tmp_path)


def test_words_are_still_recorded_without_the_model(setup, tmp_path):
    setup.searcher.use_model(str(tmp_path / "nothing"))
    setup.searcher.use_model(str(tmp_path / "nothing"))  # asked again each second: the problem stays visible
    assert "model_quantized.onnx" in setup.searcher.model_problem
    assert Shadow.log(setup.searcher, "run3", "quay", []) and setup.record.events()[0]["data"]["meaning"] == []


def test_the_check_counts_and_judges(setup):
    cases = [{"ask": "boats", "needs": [{"path": "harbour.md", "has": "left the  quay"}]}, {"ask": "hello friend", "needs": []}]
    result = braincheck.check(setup.searcher, cases, gate=0.3)
    assert result["found_percent"] == {"today": 0.0, "both": 100.0} and result["pulled"] == {"today": 0, "both": 0} and result["pass"]
    assert not braincheck.check(setup.searcher, cases, gate=-1.0)["pass"]  # no gate: small talk pulls notes in
    missing = [{"ask": "boats", "needs": [{"path": "harbour.md", "has": "not in there"}]}, cases[1]]
    assert braincheck.check(setup.searcher, missing, gate=0.3)["needs_not_in_index"] == 1


# ---- in the app ---------------------------------------------------------------------------------
def wait_for(ready, seconds=20):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if ready():
            return True
        time.sleep(0.05)
    return False


class Recorder(ScriptedClient):
    def __init__(self):
        super().__init__([answer("Seven to two.") for _ in range(12)])


def chat(server, services, text, private=False):
    services.engine.state, services.engine.mode, services.engine.external_url = "ready", "external", "http://127.0.0.1:9"
    made = json.loads(request(server, "POST", "/api/conversations", {})[1])
    if private:
        services.conversations.save_turn(made["id"], {"user": "x", "final": "y"}, [], private=True)
    run_id = json.loads(request(server, "POST", f"/api/conversations/{made['id']}/messages", {"text": text})[1])["run_id"]
    assert wait_for(lambda: json.loads(request(server, "GET", f"/api/runs/{run_id}/events?after=0&wait=1")[1])["done"])
    assert wait_for(lambda: not services.answering())
    return run_id


def test_prompts_are_the_same_with_the_record_on_and_off(app, workspace, monkeypatch):  # noqa: F811
    server, services, holder = app
    write(workspace / "harbour.md", "The Exampleville council voted seven to two to ban drone flights over the harbour.\n")
    services.folders.add(str(workspace), "read")
    services.brain.refresh_all()
    holder["client"] = Recorder()
    monkeypatch.setattr(shadow_module, "Embedder", lambda folder: WordModel())
    text = "how did the council vote on drone flights over the harbour"
    sent = {}
    for on in (False, True, False, True):
        services.settings.update({"brain_record": on, "meaning_model": str(workspace) if on else ""})
        services.shadow.start()
        client = holder["client"]
        client.calls.clear()
        run = chat(server, services, text)
        sent.setdefault(on, []).append(json.dumps(client.calls, sort_keys=True))
        if on:
            assert wait_for(lambda: services.shadow.searcher and any(event["id"] == f"{run}:auto" for event in services.shadow.searcher.record.events()))
    assert sent[True] == sent[False] and "seven to two" in sent[True][0]
    services.shadow.stop()


def test_off_means_no_file_and_private_chats_are_never_logged(app, workspace):  # noqa: F811
    server, services, holder = app
    holder["client"] = Recorder()
    services.shadow.start()
    chat(server, services, "hello there harbour council")
    assert not (services.home / "brain-record.db").exists()
    services.settings.update({"brain_record": True})
    seen = []
    services.shadow.observe = lambda *given: seen.append(given)
    chat(server, services, "hello there harbour council", private=True)
    assert seen == []
    chat(server, services, "hello there harbour council")
    assert len(seen) == 1
    services.shadow.stop()


def test_a_broken_record_never_reaches_the_chat(app, monkeypatch):  # noqa: F811
    server, services, holder = app
    holder["client"] = Recorder()
    services.settings.update({"brain_record": True})
    monkeypatch.setattr(shadow_module, "Searcher", lambda *given: (_ for _ in ()).throw(OSError("disk")))
    services.shadow.start()
    run = chat(server, services, "hello there harbour council")
    assert run and wait_for(lambda: services.shadow.problem == "OSError")
    services.shadow.stop()


def test_the_settings_are_checked():
    assert DEFAULT_SETTINGS["brain_record"] is False
    for bad in ({"brain_record": "yes"}, {"meaning_model": "not/a/full/path"}):
        with pytest.raises(SettingsError):
            validate_settings({**DEFAULT_SETTINGS, **bad})


def test_the_assistant_has_no_tool_that_reaches_the_record(app):  # noqa: F811
    _server, services, _holder = app
    team = services.make_team(None, services.settings.load(), None)
    names = [tool["function"]["name"] for tool in team.tools("lead")]
    assert names and not [name for name in names if "record" in name or "decide" in name or "approve" in name]
