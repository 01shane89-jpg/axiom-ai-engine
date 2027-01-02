"""SITREPs: from Sam's words to a checked sheet with a map, and a PDF."""

from __future__ import annotations

import json

import pytest

from axiom_ai_engine import artifacts, sitrep
from axiom_ai_engine.agents import Run, run_turn
from axiom_ai_engine.artifacts import ArtifactError, ArtifactStore, ChatArtifacts, artifacts_note, file_for
from axiom_ai_engine.sitrep import SitrepError, asked_for, clean, dtg, find_browser, make_pdf, placed, print_html, problems, report_back, view_html
from axiom_ai_engine.sitrep_map import _map_data, draw, find_country, find_place, mgrs
from conftest import ScriptedClient, answer, make_team, tool_call
from test_server import app, request  # noqa: F401  (fixture)

CHAT = "c000000000001"
AP = "https://apnews.com/article/one"
REPORT = {
    "type": "event", "time": "2027-01-01T23:45Z", "about": ["Iran", "Israel"], "bottom_line": "Israel's military said it struck Iran on 1 Jan.",
    "places": [{"place": "Mashhad", "note": "3 explosions reported"}, {"place": "Tehran", "note": "Explosions, Fars says"}], "other_places": ["Tabriz"],
    "events": [{"area": "Strikes", "place": "Mashhad", "side": "IL", "text": "Israel's military said it struck launch sites.", "sources": [1]}],
    "not_known": ["How many were hurt."], "observations": ["Reports name two cities."], "numbers": [{"value": "2", "means": "cities named by AP"}], "sources": [{"name": "AP", "url": AP}],
}


@pytest.fixture
def no_browser(monkeypatch):
    monkeypatch.setattr(sitrep, "find_browser", lambda: None)


@pytest.fixture
def store(home):
    return ArtifactStore(home)


def call(store, said="Make a SITREP", read=lambda: AP, **args):
    chat = ChatArtifacts(store, CHAT)
    chat.begin(said, read)
    return chat.call("make_sitrep", args, 9000)


# ---- places and positions ---------------------------------------------------------------
def test_mgrs_agrees_with_known_grids():
    # Answers from the mgrs package (NGA's own code).
    assert mgrs(23.1455, -82.3349, 4) == "17Q LF 6333 6025" and mgrs(27.85, -82.50, 3) == "17R LL 523 814" and mgrs(19.93, -75.13) == "18Q VH 86 03"
    with pytest.raises(ValueError):
        mgrs(85, 0)


def test_towns_are_found_in_the_countries_the_report_is_about():
    assert find_place("Mashhad")["country"] == "Iran"
    assert find_place("Tripoli", ["Lebanon"])["country"] == "Lebanon" and find_place("Tripoli")["country"] == "Libya"
    assert find_place("Tripoli, Lebanon")["lat"] == pytest.approx(34.43, abs=0.05)
    assert find_place("Pokrovsk", ["Ukraine"])["country"] == "Ukraine"
    assert find_place("Gallabat, Sudan") is None and find_place("Nowhereville") is None and find_place("") is None
    assert [find_country(name) for name in ("USA", "south sudan", "the Netherlands", "Turkiye", "Atlantis")] == ["United States", "South Sudan", "Netherlands", "Turkey", None]


def test_another_towns_name_is_told_not_hidden():
    spots = placed(clean({"about": ["Sudan"], "places": [{"place": "Gallabat", "note": "x"}, {"place": "Nowhereville", "note": "y"}]}))
    assert [mark["title"] for mark in spots["marks"]] == ["Gallabat"]
    assert "Metemma, Ethiopia" in spots["problems"][0] and "nearest town" in spots["problems"][1]


def test_a_position_nobody_read_is_never_drawn(store, no_browser):
    places = [{"place": "Gedaref", "note": "x", "at": [14.1833, 34.5167]}]
    back = call(store, title="Sudan", about=["Sudan"], places=places)[0]
    assert "it is in nothing you read" in back["fixed"][0] and back["placed"] == ["A: Gedaref at Al Qadarif, Sudan"]
    assert "at" not in json.loads(store.get(CHAT, "a1")[1]["content"])["places"][0]
    back = call(store, title="Sudan", places=[{"place": "Camp 7", "at": [14.1833, 34.5167]}], read=lambda: "The camp is at 14.1833 N, 34.5167 E.")[0]
    assert back["placed"] == ["A: Camp 7 at the position in the source"]
    with pytest.raises(ArtifactError, match="make_sitrep"):
        ChatArtifacts(store, CHAT).call("change_artifact", {"old_text": "x", "new_text": "y"}, 9000)
    with pytest.raises(SitrepError):
        clean({"places": [{"place": "Mashhad", "at": [136.3, 59.6]}]})


def test_the_article_may_be_spelled_any_way():
    assert find_place("El Roseires, Sudan")["lat"] == pytest.approx(11.87, abs=0.05)
    assert find_place("El Gedaref", ["Sudan"])["country"] == find_place("Fasher", ["Sudan"])["country"] == "Sudan"


def test_crimea_is_drawn_with_ukraine_and_no_line_between():
    data = _map_data()
    crimea = lambda ring: 33 < sum(x for x, _ in ring) / len(ring) < 35.5 and 44.8 < sum(y for _, y in ring) / len(ring) < 46  # noqa: E731
    assert any(crimea(ring) and len(ring) > 100 for ring in data["countries"]["Ukraine"]["rings"])
    assert not any(crimea(ring) and len(ring) > 100 for ring in data["countries"]["Russia"]["rings"])
    assert not any(33.3 < x < 35 and 45.9 < y < 46.3 for line in data["borders"] for x, y in line[1:-1])
    assert "Somaliland" not in data["countries"] and "N. Cyprus" not in data["countries"]


def test_map_boxes_do_not_cover_each_other():
    import re

    towns = ["El Fasher", "Nyala", "El Obeid", "Khartoum", "Port Sudan", "Gedaref", "Kadugli", "Ad-Damazin"]
    marks = [{"mark": "ABCDEFGH"[at], "title": town, "note": "Something was reported here on 24 Dec", **{key: find_place(town, ["Sudan"])[key] for key in ("lat", "lon")}} for at, town in enumerate(towns)]
    svg = draw(marks, [], ["Sudan"])
    boxes = [tuple(float(part) for part in found) for found in re.findall(r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)" rx="4" fill="#ffffff"', svg)]
    assert len(boxes) == 9  # eight towns and the legend
    for at, (x, y, wide, tall) in enumerate(boxes):
        assert x >= 0 and y >= 0 and x + wide <= 1325 and y + tall <= 883
        assert not any(x < bx + bw and bx < x + wide and y < by + bt and by < y + tall for bx, by, bw, bt in boxes[at + 1:])


# ---- what the model is told ------------------------------------------------------------------
def test_dtg():
    assert dtg("2027-01-01T23:45Z") == "012345Z JAN 27" and dtg("2027-01-02T08:45+09:00") == "012345Z JAN 27" and dtg("012345Z JAN 27") == "012345Z JAN 27"


def told(**changes):
    report = clean({**REPORT, **changes})
    return problems(report, placed(report), lambda url: url == AP)


def test_a_sound_report_has_nothing_to_fix():
    assert told() == []


@pytest.mark.parametrize("changes, words", [
    ({"events": [{"area": "a", "text": "Something happened.", "sources": []}]}, "has no source"),
    ({"events": [{"area": "a", "text": "Something happened.", "sources": [7]}]}, "has no source"),
    ({"sources": [{"name": "AP", "url": "https://apnews.com/article/made-up"}]}, "nowhere in what you read"),
    ({"sources": [{"name": "AP", "url": "javascript:alert(1)"}]}, "no web address"),
    ({"bottom_line": "Strikes continued overnight."}, "'overnight'"),
    ({"observations": ["Iran will likely answer."]}, "'likely'"),
    ({"not_known": []}, "Still missing: not_known"),
    ({"time": "this evening"}, "should be like"),
    ({"timeline": [{"when": "1 Jan", "what": "Strikes.", "sources": [1]}]}, "nothing as new"),
])
def test_what_is_wrong_is_said(changes, words):
    assert any(words in line for line in told(**changes)), told(**changes)


def test_a_speakers_own_words_may_say_today():
    assert told(bottom_line="Trump wrote “we struck today”, AP and Türkiye Today report.") == []


# ---- the sheet -------------------------------------------------------------------------------
def test_the_sheet_is_a_draft_until_a_person_says_otherwise_and_shows_missing_sources():
    page = print_html("Iran", {**REPORT, "events": [{"area": "a", "text": "Claim <script>alert(1)</script>", "sources": []}]})
    assert "Draft · written with AI · not checked" in page and "NO SOURCE" in page and "<script" not in page and "&lt;script&gt;" in page
    assert "39S WV" in page and f'href="{AP}"' in print_html("Iran", REPORT)
    done = print_html("Iran", REPORT, checked=True)
    assert "Draft ·" not in done and "Checked by a person" in done and "AI-assisted" in done


def test_no_bad_address_becomes_a_link_and_the_view_has_none():
    page = print_html("Iran", {**REPORT, "sources": [{"name": "AP", "url": "javascript:alert(1)"}]})
    assert "javascript:" not in page and "NO LINK" in page
    assert "<a href" not in view_html("Iran", REPORT)


def test_a_box_letter_follows_its_town_into_the_events():
    assert '<span class="srcl">A</span>' in print_html("Iran", REPORT)
    unnamed = {**REPORT, "events": [{"area": "a", "text": "Fars reported explosions in Tehran.", "sources": [1]}]}
    assert '<span class="srcl">B</span>' in print_html("Iran", unnamed)


def test_an_address_copied_with_a_slip_is_put_right_and_a_made_up_one_is_not(store, no_browser):
    good = "https://www.dabangasudan.org/en/all-news/article/ethiopian-hospital-treats-150-wounded-after-clashes"
    other = "https://www.dabangasudan.org/en/all-news/article/at-least-thirty-killed-in-darfur"
    saved = lambda url: call(store, title="Sudan weekly SITREP", read=lambda: f"{good}\n{other}", sources=[{"name": "Dabanga", "url": url}])[0]  # noqa: E731
    assert "put back" in saved(good.replace("wounded", "wonded"))["fixed"][0]
    about, version = store.get(CHAT, "a1")
    assert about["title"] == "Sudan" and json.loads(version["content"])["sources"][0]["url"] == good
    answer_ = saved("https://www.dabangasudan.org/en/all-news/article/hospital-overwhelmed")
    assert "fixed" not in answer_ and "nowhere in what you read" in answer_["fix"][0]


def test_two_towns_on_one_spot_are_pointed_out():
    spots = placed(clean({"about": ["Sudan", "Ethiopia"], "places": [{"place": "Metema"}, {"place": "Gallabat"}, {"place": "Gedaref"}]}))
    assert any("same spot" in line for line in spots["problems"]) and not any(line.startswith("Gedaref") for line in spots["problems"])


@pytest.mark.skipif(find_browser() is None, reason="no Edge or Chrome here")
def test_the_pdf_has_one_page_and_two_with_a_timeline():
    data, pages, wanted = make_pdf("Iran", REPORT)
    assert data.startswith(b"%PDF") and (pages, wanted) == (1, 1)
    line = [{"when": f"{day} Dec", "what": "Something was reported.", "sources": [1], "new": day == 31} for day in range(10, 32)]
    assert make_pdf("Iran", {**REPORT, "timeline": line})[1:] == (2, 2)
    long = clean({**REPORT, "events": [{"area": "a", "text": f"{at} " + "Long words of a report. " * 30, "sources": [1]} for at in range(20)]})
    assert "runs over" in report_back("Iran", long, None)["fix"][0]


# ---- the tool --------------------------------------------------------------------------------
def test_parts_add_up_and_the_same_part_twice_is_one(store, no_browser):
    first = call(store, title="Iran", **{key: REPORT[key] for key in ("time", "about", "bottom_line", "places", "sources")})
    assert first[0]["placed"][0] == "A: Mashhad at Mashhad, Iran" and "Still missing: events." in first[0]["fix"]
    for _ in range(2):
        call(store, title="iran", add=True, events=REPORT["events"])
    call(store, title="Iran", **{key: REPORT[key] for key in ("not_known", "observations", "numbers")})
    about, version = store.get(CHAT, "a1")
    report = json.loads(version["content"])
    assert len(store.list(CHAT)) == 1 and len(report["events"]) == 1 and report["bottom_line"] == REPORT["bottom_line"] and report["type"] == "event"
    last, line, shown = call(store, title="Iran", bottom_line="New words.")
    assert "fix" not in last and shown["artifact_kind"] == "sitrep" and "Changed the SITREP" in line
    assert json.loads(store.get(CHAT, "a1")[1]["content"])["time"] == "012345Z JAN 27"


def test_a_timeline_sent_again_with_new_marks_is_not_listed_twice(store, no_browser):
    """Seen on the ROG, 2 Jan 2027: all six events twice, the second ones marked NEW."""
    events = [{"when": "1 Jan", "what": "Strikes reported near Mashhad by state media.", "sources": [1]}, {"when": "2 Jan", "what": "Strikes.", "sources": [1]}, {"when": "3 Jan", "what": "Strikes.", "sources": [1]}]
    call(store, title="Iran", **REPORT, timeline=events)
    again = [{**events[0], "when": "1 January 2027", "what": "Strikes were reported near Mashhad by state media.", "new": True}, *({**item, "new": True} for item in events[1:])]
    call(store, title="Iran", add=True, timeline=again)
    kept = json.loads(store.get(CHAT, "a1")[1]["content"])["timeline"]
    assert [item["what"] for item in kept] == [item["what"] for item in again] and all(item["new"] for item in kept)
    call(store, title="Iran", timeline=events + again)  # both in one list
    assert len(json.loads(store.get(CHAT, "a1")[1]["content"])["timeline"]) == 3
    call(store, title="Iran", add=True, timeline=[{"when": "1 Jan", "what": "State media said 3 were killed in Mashhad city.", "sources": [1]}, {"when": "1 Jan", "what": "State media said 9 were killed in Mashhad city.", "sources": [1]}])
    assert len(json.loads(store.get(CHAT, "a1")[1]["content"])["timeline"]) == 5  # another figure is another event


@pytest.mark.parametrize("time, said, shown", [
    ("2027-01-02T00:00Z", "00:00 CET", "2027-01-02 01:00 CET"), ("2027-01-02T00:00Z", "2 Jan 08:00 CET", "2027-01-02 01:00 CET"),
    ("2026-12-29T05:00Z", "2026-12-29 12:00 EAT", "2026-12-29 08:00 EAT"), ("2027-01-01T23:45Z", "Tehran, IRST; Tokyo, JST", "2027-01-02 03:15 IRST · 2027-01-02 08:45 JST"),
    ("2027-01-01T23:45Z", "EAT (UTC+3)", "2027-01-02 02:45 EAT"), ("2027-01-01T02:00Z", "UTC-5", "2026-12-31 21:00 UTC-5"), ("2027-01-01T02:00Z", "07:30 IST", "2027-01-01 07:30 IST"),
    ("2027-01-01T02:00Z", "09:00 IST", None), ("2027-01-01T02:00Z", "05:00 in Khartoum", None),
])
def test_the_local_time_is_worked_out_not_taken_from_her(store, no_browser, time, said, shown):
    back = call(store, title="Iran", **{**REPORT, "time": time, "local_time": said})[0]
    assert json.loads(store.get(CHAT, "a1")[1]["content"]).get("local_time") == shown
    assert shown == said or said == "07:30 IST" or "local_time" in back["fixed"][0]


def test_the_local_time_follows_when_the_report_time_changes(store, no_browser):
    call(store, title="Iran", **{**REPORT, "local_time": "IRST"})
    call(store, title="Iran", time="2027-01-02T12:00Z")
    assert json.loads(store.get(CHAT, "a1")[1]["content"])["local_time"] == "2027-01-02 15:30 IRST"


@pytest.mark.parametrize("said", [
    "Make a sitrep on Sudan", "Write a SITREP on the strikes with a map", "Can you write me a situation report on Iran?", "I need a situation report", "Turn this into a sitrep", "Could you put this in a sitrep for me",
    "Sudan sitrep please", "Weekly SITREP on Ukraine", "sitrep", "Read these three articles and make a sitrep from them.", "Update the sitrep with the El Obeid strike", "Here are the sources.\nDo a sit-rep for the week.",
    "I'd like a 24 hour sitrep on Gaza", "What happened in Sudan? Write a sitrep on it.", "Give me a sitrep",
    "Write a full SITREP from the material below on the tanker collision.", "Using only these reports, produce a complete situation report about the quake.", "Make from these three reports a sitrep",
])
def test_an_ask_for_a_sitrep(said):
    assert asked_for(said)


@pytest.mark.parametrize("said", [
    "What is a SITREP?", "How do I write a sitrep?", "Explain how to write a good situation report", "Give me a one-line sitrep on my day", "Write a short email about the sitrep to the team", "Summarize this sitrep",
    "I need you to proofread this sitrep", "What does the sitrep say about Gedaref?", "Did you write the sitrep?", "The UN situation report says 40 were killed.", "Write a sitrep in two sentences, text only",
    "Don't make a sitrep, just answer", "Who reads situation reports?", "Let's sit, reply later", "Is this sitrep any good?",
    "Write only the final section of the SITREP from these notes.", "Write just the conflicting reports section for the sitrep.", "Give me only the header block of a SITREP: title, as-of line and byline.",
    "Rewrite this line for a SITREP without words like probably: The port is probably shut.", "List the information gaps for a SITREP on the port strike.", "Write a 150-word summary of this note on SITREP corrections.",
    "Write a short paragraph giving your opinion on whether this coverage is enough for a weekly SITREP.", "Write a one-line caption announcing our new weekly SITREP.", "Write the bottom line for a SITREP on the quake.",
    "Draft the BLUF of the situation report.", "Get the death toll from this sitrep",
])
def test_naming_a_sitrep_is_not_asking_for_one(said):
    assert not asked_for(said)


def test_she_is_told_to_stop_polishing_after_three_tries(store, no_browser):
    chat = ChatArtifacts(store, CHAT)
    chat.begin("Make a sitrep", lambda: AP)
    said = [chat.call("make_sitrep", {"title": "Iran", "bottom_line": f"Words {at}."}, 9000)[0]["shown"] for at in range(3)]
    assert "only the parts that change" in said[1] and "Don't call it again" in said[2] and "unchecked draft" in said[2]


def test_bad_parts_are_refused_with_a_reason(store, no_browser):
    for args in ({"events": ["words"]}, {"type": "hourly"}, {"places": [{"place": str(at)} for at in range(9)]}):
        with pytest.raises(ArtifactError):
            call(store, title="Iran", **args)
    assert store.list(CHAT) == []


def test_offered_only_where_a_sitrep_was_asked_for(parts, store, no_browser):
    def offered(text, history=()):
        client = ScriptedClient([answer("ok")])
        team = make_team(parts, client)
        team.artifacts = ChatArtifacts(store, CHAT)
        run_turn(team, Run(CHAT), list(history), text, lambda *_: None)
        return "make_sitrep" in client.calls[0]["tools"]

    assert not offered("Chart these numbers") and not offered("Let's sit, reply later")
    assert offered("Make a sitrep on Sudan") and offered("make it shorter", [{"role": "user", "content": "I need a situation report"}, {"role": "assistant", "content": "ok"}])
    call(store, title="Iran", **REPORT)
    assert offered("make it shorter")
    assert "make_sitrep with its title" in artifacts_note(store.list(CHAT))


def test_an_address_counts_as_read_only_when_it_came_from_outside_the_model(parts, store, no_browser):
    def fixes(text, url):
        client = ScriptedClient([tool_call("make_sitrep", title="Iran", **{**REPORT, "sources": [{"name": "AP", "url": url}]}), answer("Done.")])
        team = make_team(parts, client)
        team.artifacts = ChatArtifacts(store, CHAT)
        run_turn(team, Run(CHAT), [{"role": "assistant", "content": "See https://made.up/x"}], text, lambda *_: None)
        return json.loads(client.calls[-1]["messages"][-1]["content"]).get("fix", [])

    assert fixes(f"Make a sitrep from {AP}", AP) == []
    assert "nowhere in what you read" in fixes("Make a sitrep", "https://made.up/x")[0]


# ---- saving ----------------------------------------------------------------------------------
def test_saved_as_a_pdf_or_as_a_page_without_a_browser(monkeypatch):
    about = {"title": "Iran: strikes", "kind": "sitrep"}
    monkeypatch.setattr(artifacts, "make_pdf", lambda title, content, checked=False: (b"%PDF " + str(checked).encode(), 1, 1))
    assert file_for(about, json.dumps(REPORT), True) == ("OSAP SITREP Iran strikes 012345ZJAN27.pdf", b"%PDF True")
    monkeypatch.undo()
    monkeypatch.setattr(sitrep, "find_browser", lambda: None)
    name, page = file_for(about, json.dumps(REPORT))
    assert name.endswith(".html") and "Draft ·" in page


def test_save_through_the_app_writes_the_pdf_and_logs_who_checked(app, workspace, monkeypatch):  # noqa: F811
    server, services, _ = app
    monkeypatch.setattr(artifacts, "make_pdf", lambda title, content, checked=False: (b"%PDF\xff" + str(checked).encode(), 1, 1))
    chat = json.loads(request(server, "POST", "/api/conversations", {})[1])["id"]
    services.artifacts.make(chat, "Iran", "sitrep", REPORT)
    shown = json.loads(request(server, "POST", f"/api/conversations/{chat}/artifacts/a1/view", {})[1])
    assert shown["kind"] == "sitrep" and "url" in shown
    folder = json.loads(request(server, "POST", "/api/folders", {"path": str(workspace), "mode": "draft"})[1])
    for given, expected in (({}, b"False"), ({"checked": "yes"}, b"False"), ({"checked": True}, b"True")):
        status, data, _ = request(server, "POST", f"/api/conversations/{chat}/artifacts/a1/save", {"folder_id": folder["id"], **given})
        assert status == 200 and (workspace / json.loads(data)["path"]).read_bytes() == b"%PDF\xff" + expected
    assert sorted(entry["checked"] for entry in services.audit.tail() if "checked" in entry) == [False, False, True]
