from axiom_ai_engine.quotecheck import check_quotes, parse_codes

SAID = [
    "Mock OPI, level 2",
    "Akhir pekan lalu saya pergi ke pantai dengan teman. Kami berenang, lalu makan ikan bakar di warung.",
    "Teman saya dulu bekerja di restoran di Bandung, jadi dia pintar memasak ikan.",
    "Saya suka merah mobil, tetapi istri saya lebih suka mobil putih.",
]

FEEDBACK = """You gave 3 answers.
**Tasks:**
- Past event in order: shown ("Akhir pekan lalu saya pergi ke pantai...")
- Description: shown ("Tolong gambarkan rumah tempat Anda dibesarkan")
- Imagined situation: not shown
**Fixes:**
- E4: You said "merah mobil" -> Better "mobil merah" -> Why: the describing word comes after the noun.
- E2: You said "tidak dokter" -> Better "bukan dokter" -> Why: tidak is for verbs.
- You said "pintar memasak" -> Better "pandai memasak" -> Why: more standard.
**Next drill:**
Describe your home."""


def test_codes_expand_from_a_range_or_a_list():
    assert parse_codes("E1-E3") == ("E1", "E2", "E3")
    assert parse_codes("E1, E5") == ("E1", "E5")
    assert parse_codes("") == ()


def test_quotes_not_in_the_persons_messages_are_taken_out():
    checked, changed = check_quotes(FEEDBACK, SAID, parse_codes("E1-E7"))
    assert changed == 3
    assert '- Past event in order: shown ("Akhir pekan lalu saya pergi ke pantai...")' in checked
    assert "- Description: not shown" in checked and "Tolong gambarkan" not in checked
    assert "merah mobil" in checked and "tidak dokter" not in checked and "pandai" not in checked
    assert checked.count("\n- ") == 4  # three task lines and one fix


def test_a_fixes_part_with_nothing_left_says_none_found():
    answer = "You gave 7 answers.\nFixes:\n- E2: You said \"tidak dokter\"\n  Better: \"bukan dokter\"\n  Why: tidak is for verbs.\n\nNext drill:\nTell a story."
    checked, changed = check_quotes(answer, ["Saya baik.", "Saya makan nasi."], parse_codes("E1-E7"))
    assert changed == 1
    assert checked == "You gave 7 answers.\nFixes:\nnone found\n\nNext drill:\nTell a story."


def test_quotes_match_without_case_or_punctuation_and_an_answer_without_problems_is_kept():
    answer = 'Opinion: shown ("menurut saya, media sosial lebih banyak manfaatnya")'
    said = ["Menurut saya media sosial lebih banyak manfaatnya, karena orang bisa berbicara."]
    assert check_quotes(answer, said) == (answer, 0)


def test_the_first_shown_is_the_verdict_and_a_task_line_with_you_said_stays():
    said = ["mock opi", "Saya baik.", "Rumah saya kecil."]
    answer = "\n".join([
        "**Tasks:**",
        "1. **Past event in order:** not shown",
        '2. **Description:** You said, "Rumah saya kecil." (shown)',
        '3. **Future plans:** You said, "Apa rencana Anda untuk lima tahun ke depan?" (shown)',
        '- Imagined situation: shown ("Seandainya Anda menjadi wali kota?" - not shown in your answer)',
        '- Opinion: not shown ("Apa pendapat Anda?")',
    ])
    checked, changed = check_quotes(answer, said)
    assert changed == 2
    assert checked.split("\n") == [
        "**Tasks:**",
        "1. **Past event in order:** not shown",
        '2. **Description:** You said, "Rumah saya kecil." (shown)',
        "3. **Future plans:** not shown",
        "- Imagined situation: not shown",
        '- Opinion: not shown ("Apa pendapat Anda?")',
    ]
