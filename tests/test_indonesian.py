"""Indonesian replies are read by an Indonesian Piper voice (Kokoro has none)."""

from __future__ import annotations

from axiom_ai_engine import voice
from axiom_ai_engine.config import validate_settings
from axiom_ai_engine.voice import TextToSpeech, looks_indonesian


def test_indonesian_is_recognised_and_english_is_not():
    assert looks_indonesian("Halo, apa kabar? Saya siap membantu Anda hari ini.")
    assert looks_indonesian("Terima kasih!")
    assert looks_indonesian("Besok cuaca di Tokyo akan cerah dan tidak hujan.")
    assert not looks_indonesian("Tomorrow the weather in Tokyo will be clear.")
    assert not looks_indonesian("Kelsea sent the reel script to Cenia at eleven.")
    assert not looks_indonesian("")


def test_indonesian_text_goes_to_the_indonesian_voice(home, monkeypatch):
    tts = TextToSpeech(home)
    used = []
    monkeypatch.setattr(tts, "_piper_onnx", lambda model, text, speed: used.append(model.as_posix()) or b"RIFF")
    settings = {**validate_settings({}), "voice_tts": "kokoro", "voice_indonesian_model": "C:/voices/id_ID-news_tts-medium.onnx"}
    monkeypatch.setattr(tts, "_kokoro_engine", lambda settings: (_ for _ in ()).throw(voice.VoiceError("kokoro used")))
    assert tts.synthesize("Terima kasih, sampai jumpa besok.", settings) == b"RIFF"
    assert used == ["C:/voices/id_ID-news_tts-medium.onnx"]
    # English still goes to the main voice.
    try:
        tts.synthesize("See you tomorrow.", settings)
    except voice.VoiceError as error:
        assert "kokoro used" in str(error)
    # Without an Indonesian voice nothing changes.
    used.clear()
    try:
        tts.synthesize("Terima kasih, sampai jumpa besok.", {**settings, "voice_indonesian_model": ""})
    except voice.VoiceError:
        pass
    assert used == []
    # Spoken replies switched off stays off.
    try:
        tts.synthesize("Terima kasih, sampai jumpa besok.", {**settings, "voice_tts": "off"})
    except voice.VoiceError:
        pass
    assert used == []


def test_piper_ids_use_two_letter_sounds_first():
    config = {"phoneme_id_map": {"^": [1], "_": [0], "$": [2], "a": [10], "ɪ": [11], "aɪ": [20], "k": [5]}}
    assert voice.piper_phoneme_ids("kaɪ", config) == [1, 0, 5, 0, 20, 0, 2]
    assert voice.piper_phoneme_ids("ka", config) == [1, 0, 5, 0, 10, 0, 2]
    # Unknown sounds are skipped rather than failing the whole line.
    assert voice.piper_phoneme_ids("k?", config) == [1, 0, 5, 0, 2]
