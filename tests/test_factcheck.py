from axiom_ai_engine import factcheck


def test_figures_finds_percentages_money_years_and_page_references():
    found = factcheck.figures("Losses rose 43% to $2.5 million in 2024; see page 112 and section 3.2. It took 3 steps.")
    assert "43%" in found and "$2.5 million" in found and "2024" in found
    assert "page 112" in found and "section 3.2" in found
    assert "3" not in found  # single digits are too common to check


def test_a_figure_in_the_notes_is_not_flagged_and_an_invented_one_is():
    notes = "NIST SP 800-61r3, page 14: preparation, detection and response. Incidents fell 12.5% in 2023."
    answer = "Per page 14, incidents fell 12.5% in 2023 and 61% of teams now drill monthly."
    flags = factcheck.unsupported(answer, notes)
    assert [flag["figure"] for flag in flags] == ["61%"]
    assert "drill monthly" in flags[0]["sentence"]


def test_numbers_written_differently_still_count_as_found():
    assert factcheck.unsupported("About 1,200 ships were tracked.", "the count was 1200 ships") == []


def test_verify_keeps_only_what_the_second_model_says_is_unsupported():
    class Client:
        def chat(self, messages, tools):
            assert "NOTES:" in messages[-1]["content"] and tools is None
            return {"content": "[2]", "tool_calls": []}
    flags = [{"figure": "60", "sentence": "a sum of 20 and 40 is 60"}, {"figure": "61%", "sentence": "61% drill"}]
    assert factcheck.verify(Client(), flags, "20 and 40") == [flags[1]]


def test_verify_keeps_every_flag_when_the_reply_makes_no_sense():
    class Client:
        def chat(self, messages, tools):
            return {"content": "I think they are fine", "tool_calls": []}
    flags = [{"figure": "61%", "sentence": "61% drill"}]
    assert factcheck.verify(Client(), flags, "") == flags


def test_a_page_number_needs_a_page_word_in_the_notes():
    assert factcheck.unsupported("See page 61.", "SP 800-61r3 covers it") == [{"figure": "page 61", "sentence": "See page 61."}]
    assert factcheck.unsupported("See page 61.", "(p. 61) covers it") == []
