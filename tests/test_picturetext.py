"""The words in the vault's pictures: read in the background, marked, and never in place of a note."""

from __future__ import annotations

import base64
import os
import sys

import pytest

from axiom_ai_engine import picturetext
from axiom_ai_engine.agents import context_note
from axiom_ai_engine.brain import FileIndex
from axiom_ai_engine.folders import FileTools, FolderError, FolderRegistry
from axiom_ai_engine.picturetext import Reading

WORDS = "Entity resolution workflow\nCompare phone email address username\nExact match probable match human review"


@pytest.fixture
def vault(tmp_path):
    folder = tmp_path / "vault"
    folder.mkdir()
    return folder


@pytest.fixture
def reader(monkeypatch):
    """Stands in for Windows: what each picture says, by file name. None can't be read."""
    says: dict[str, str | None] = {}
    asked: list[list[str]] = []

    def read(paths):
        asked.append([path.name for path in paths])
        return Reading("Test reader (en-US)", "10.0", {number: says.get(path.name, "") for number, path in enumerate(paths)})

    monkeypatch.setattr(picturetext, "read", read)
    read.says, read.asked = says, asked
    return read


def index(home, vault):
    return FileIndex(home, FolderRegistry(home), vault=lambda: str(vault))


def test_a_diagram_is_found_by_its_words_and_says_a_machine_read_it(home, vault, reader):
    (vault / "fig60.jpg").write_bytes(b"picture")
    reader.says["fig60.jpg"] = WORDS
    brain = index(home, vault)
    brain.refresh_all()
    hit, = brain.search("entity resolution workflow")
    assert hit["path"] == "fig60.jpg" and "Test reader" in hit["machine_read"] and "can be wrong" in hit["machine_read"]
    assert "read by Test reader" in context_note([hit])
    assert brain.status()["folders"]["vault"]["pictures"] == {"read": 1, "with_words": 1}


def test_pictures_come_after_the_notes_and_change_nothing_about_them(home, vault, reader):
    for number in range(4):
        (vault / f"note{number}.md").write_text(f"Entity resolution workflow, part {number}. " + "Compare the records. " * 40, encoding="utf-8")
    brain = index(home, vault)
    brain.refresh_all()
    before = brain.search("entity resolution workflow", limit=3)
    for number in range(3):
        (vault / f"fig{number}.png").write_bytes(b"picture")
        reader.says[f"fig{number}.png"] = WORDS
    brain.refresh_all()
    after = brain.search("entity resolution workflow", limit=3)
    assert len(before) == 3 and after[:3] == before and len(after) == 4 and after[3]["machine_read"]
    assert all(hit["text"] in context_note(after) for hit in after)  # the notes are all still there, and the picture too


def test_a_picture_sharing_only_a_word_or_two_stays_out(home, vault, reader):
    (vault / "site.png").write_bytes(b"picture")
    reader.says["site.png"] = "Check the laptop price list and compare our great offers today"
    brain = index(home, vault)
    brain.refresh_all()
    assert brain.search("laptop feels slow, what should I check first today") == [] and brain.search("laptop") == []


def test_each_picture_is_read_once_until_it_changes_or_goes(home, vault, reader):
    picture = vault / "fig.png"
    picture.write_bytes(b"picture")
    reader.says["fig.png"] = WORDS
    brain = index(home, vault)
    brain.refresh_all()
    brain.refresh_all()
    index(home, vault).refresh_all()  # the app started again
    assert reader.asked == [["fig.png"]]
    os.utime(picture, (1, 1))
    reader.says["fig.png"] = "Harbour board minutes and the seven names of everyone who voted"
    brain.refresh_all()
    assert len(reader.asked) == 2 and not brain.search("entity resolution workflow") and brain.search("harbour board minutes")
    picture.unlink()
    brain.refresh_all()
    assert not brain.search("harbour board minutes")


def test_a_picture_that_fails_waits_for_the_next_start_and_holds_up_nothing(home, vault, reader):
    (vault / "a.png").write_bytes(b"broken")
    (vault / "b.png").write_bytes(b"picture")
    reader.says.update({"a.png": None, "b.png": WORDS})
    brain = index(home, vault)
    brain.refresh_all()
    brain.refresh_all()
    assert [sorted(batch) for batch in reader.asked] == [["a.png", "b.png"]] and brain.search("entity resolution workflow")
    reader.says["a.png"] = "Harbour board minutes and the seven names of everyone who voted"
    again = index(home, vault)
    again.refresh_all()
    assert reader.asked[1:] == [["a.png"]] and again.search("harbour board minutes")


def test_a_search_never_waits_for_pictures(home, vault, reader):
    (vault / "fig.png").write_bytes(b"picture")
    index(home, vault).search("entity resolution workflow")  # re-checks the vault itself
    assert reader.asked == []


def test_only_the_vault_s_pictures_are_read_and_not_ones_with_a_text_copy(home, vault, reader, tmp_path):
    photos = tmp_path / "photos"
    photos.mkdir()
    for path in (photos / "holiday.jpg", vault / "fig.png", vault / "done.png"):
        path.write_bytes(b"picture")
    (vault / "done.png.md").write_text("What it says.", encoding="utf-8")
    (vault / "build").mkdir()
    (vault / "build" / "old.png").write_bytes(b"picture")
    registry = FolderRegistry(home)
    registry.add(str(photos), "read")
    FileIndex(home, registry, vault=lambda: str(vault)).refresh_all()
    assert reader.asked == [["fig.png"]]


def test_changing_the_vault_forgets_its_pictures(home, vault, reader):
    (vault / "fig.png").write_bytes(b"picture")
    reader.says["fig.png"] = WORDS
    place = [str(vault)]
    brain = FileIndex(home, FolderRegistry(home), vault=lambda: place[0])
    brain.refresh_all()
    place[0] = ""
    brain.refresh_all()
    with brain._connect() as db:
        assert [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("pictures", "picture_passages", "files")] == [0, 0, 0]


def test_without_a_reader_it_asks_once(home, vault, monkeypatch):
    (vault / "fig.png").write_bytes(b"picture")
    tries = []
    monkeypatch.setattr(picturetext, "read", lambda paths: tries.append(1) or Reading("", "", {}))
    brain = index(home, vault)
    brain.refresh_all()
    brain.refresh_all()
    assert len(tries) == 1 and brain.search("entity resolution workflow") == []


def test_opening_a_picture_says_what_to_do_instead(home, workspace):
    (workspace / "fig.png").write_bytes(b"\x89PNG\x00")
    registry = FolderRegistry(home)
    grant = registry.add(str(workspace), "read")
    with pytest.raises(FolderError, match="find_passages"):
        FileTools(registry, home).read_file(grant.id, "fig.png")


def line(number, state, text):
    return f"{number}\t{state}\t{base64.b64encode(text.encode()).decode()}"


def test_what_the_reader_sends_back():
    head = "reader\ten-US\t10.0.26200.0"
    noise = "| = a . Ss ; ~ i 4 £ 8 } oo |" * 3
    found = picturetext.parse("\r\n".join([head, line(0, "ok", WORDS), line(1, "ok", "EXIT 12"), line(2, "failed", ""), line(3, "ok", noise)]).encode(), 4)
    assert found == Reading("Windows text recognition (en-US)", "10.0.26200.0", {0: WORDS, 1: "", 2: None, 3: ""})
    # It hung on the second of three: that one counts as failed, and the third gets its turn.
    assert picturetext.parse("\n".join([head, line(0, "ok", WORDS)]).encode(), 3).text == {0: WORDS, 1: None}
    for nothing in (b"", b"none\r\n", b"Add-Type : error"):
        assert picturetext.parse(nothing, 2).tool == ""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own text recognition")
def test_windows_reads_a_real_picture(home, vault):
    from PIL import Image, ImageDraw, ImageFont
    deep = vault / ("Reference material " * 4).strip() / ("Training pack " * 5).strip()
    deep.mkdir(parents=True)
    picture = Image.new("RGB", (900, 400), "white")
    font = ImageFont.truetype("arial.ttf", 26)
    for row, text in enumerate(WORDS.splitlines()):
        ImageDraw.Draw(picture).text((40, 60 + 80 * row), text, fill="black", font=font)
    picture.save(deep / "fig één.png")
    Image.new("RGB", (500, 300), "navy").save(vault / "photo.jpg")
    (vault / "broken.png").write_bytes(b"not a picture")
    brain = index(home, vault)
    brain.refresh_all()
    assert brain._picture_reader, "this Windows has no text recognition"
    hit, = brain.search("exact match probable match human review")
    assert hit["path"].endswith("fig één.png") and "Entity resolution workflow" in hit["text"]
    assert brain.status()["folders"]["vault"]["pictures"] == {"read": 2, "with_words": 1}
