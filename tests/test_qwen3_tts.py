import io
import unittest
import wave
from unittest.mock import MagicMock, patch

import voice_client
import chat_manager


def _make_dummy_wav(frames: int = 240, sample_rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(b"\x01\x00" * frames)
    return buf.getvalue()


class Qwen3TTSTests(unittest.TestCase):
    def test_only_qwen3_model_present_no_legacy_fallbacks(self):
        for removed in ("_f5_russian_tts", "_fish_audio_tts", "_openrouter_tts", "_get_f5_client"):
            self.assertFalse(hasattr(voice_client, removed), f"Legacy TTS helper {removed} still present")

    def test_detect_mood_from_hint(self):
        self.assertEqual(voice_client.detect_mood("Привет", "Злой и агрессивный"), "angry")
        self.assertEqual(voice_client.detect_mood("Привет", "Добрый и дружелюбный вайб"), "happy")
        self.assertEqual(voice_client.detect_mood("Привет", "Весёлый настрой"), "happy")
        self.assertEqual(voice_client.detect_mood("Привет", "Грустная тоска"), "sad")
        self.assertEqual(voice_client.detect_mood("Привет", "Дискотека в качалке!"), "excited")
        self.assertEqual(voice_client.detect_mood("Привет", "Режим паранойи и масонов"), "excited")

    def test_detect_mood_from_text(self):
        self.assertEqual(voice_client.detect_mood("Ты меня бесишь, заткнись!"), "angry")
        self.assertEqual(voice_client.detect_mood("АХ ТЫ ЧЕРТ ПОБЕРИ!"), "angry")
        self.assertEqual(voice_client.detect_mood("Ахаха, братан, это просто кайф!"), "happy")
        self.assertEqual(voice_client.detect_mood("Мне так грустно и тяжело сегодня..."), "sad")
        self.assertEqual(voice_client.detect_mood("Погнали! Вот это жесть!"), "excited")
        self.assertEqual(voice_client.detect_mood("Купил хлеб в магазине у дома."), "neutral")

    def test_synthesize_single_chunk_uses_only_qwen3(self):
        fake_wav = _make_dummy_wav()
        with patch.object(voice_client, "_qwen3_tts", return_value=fake_wav) as mock_qwen:
            out = voice_client._synthesize_single_chunk("Тестовый текст", ref_b64="", ref_transcript="ref")
        self.assertEqual(out, fake_wav)
        mock_qwen.assert_called_once()

        with patch.object(voice_client, "_qwen3_tts", return_value=None) as mock_qwen_fail:
            out_fail = voice_client._synthesize_single_chunk("Тестовый текст")
        self.assertIsNone(out_fail)
        mock_qwen_fail.assert_called_once()

    def test_apply_mood_prosody_neutral_and_missing_ffmpeg(self):
        fake_wav = _make_dummy_wav()
        # Neutral should return exact original bytes without invoking ffmpeg
        with patch.object(voice_client.subprocess, "run") as mock_run:
            res_neutral = voice_client._apply_mood_prosody(fake_wav, "neutral")
        self.assertEqual(res_neutral, fake_wav)
        mock_run.assert_not_called()

        # Missing ffmpeg should return original bytes gracefully without raising
        with patch.object(voice_client.subprocess, "run", side_effect=FileNotFoundError("no ffmpeg")):
            res_no_ffmpeg = voice_client._apply_mood_prosody(fake_wav, "angry")
        self.assertEqual(res_no_ffmpeg, fake_wav)

    def test_synthesize_speech_forwards_mood_to_prosody(self):
        fake_wav = _make_dummy_wav()
        modulated_wav = _make_dummy_wav(frames=300)
        with patch.object(voice_client, "_qwen3_tts", return_value=fake_wav) as mock_qwen, \
             patch.object(voice_client, "_apply_mood_prosody", return_value=modulated_wav) as mock_prosody:
            res = voice_client.synthesize_speech(
                "Спокойная фраза",
                mood="Злой пацан",
            )
        self.assertEqual(res, modulated_wav)
        mock_qwen.assert_called_once()
        mock_prosody.assert_called_once()
        self.assertEqual(mock_prosody.call_args.args[1], "angry")

    def test_chat_manager_maybe_send_voice_passes_mood_override(self):
        cid = 999888777
        fake_wav = _make_dummy_wav()
        orig_enabled = chat_manager.voice_enabled.get(cid)
        orig_ref = chat_manager.voice_refs.get(cid)
        try:
            chat_manager.voice_enabled[cid] = True
            chat_manager.voice_refs[cid] = {"audio_b64": "", "mime": "audio/ogg", "transcript": "ref"}

            with patch.object(chat_manager.inventory_store, "get_chat_mood_override", return_value={"mood": "Добрый настрой"}), \
                 patch.object(chat_manager, "synthesize_speech", return_value=fake_wav) as mock_synth, \
                 patch.object(chat_manager.bot, "send_chat_action"), \
                 patch.object(chat_manager.bot, "send_voice") as mock_send_voice:
                ok = chat_manager._maybe_send_voice(cid, "Привет друзья!")

            self.assertTrue(ok)
            mock_synth.assert_called_once()
            self.assertEqual(mock_synth.call_args.kwargs.get("mood"), "Добрый настрой")
            mock_send_voice.assert_called_once()
        finally:
            if orig_enabled is None:
                chat_manager.voice_enabled.pop(cid, None)
            else:
                chat_manager.voice_enabled[cid] = orig_enabled
            if orig_ref is None:
                chat_manager.voice_refs.pop(cid, None)
            else:
                chat_manager.voice_refs[cid] = orig_ref


if __name__ == "__main__":
    unittest.main()
