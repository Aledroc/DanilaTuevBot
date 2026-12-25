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
    def test_fish_audio_primary_and_no_old_f5_openrouter(self):
        for removed in ("_f5_russian_tts", "_openrouter_tts", "_get_f5_client"):
            self.assertFalse(hasattr(voice_client, removed), f"Legacy TTS helper {removed} still present")
        self.assertTrue(hasattr(voice_client, "_fish_audio_tts"))
        self.assertEqual(voice_client.FISH_AUDIO_MODEL, "s3-pro-free")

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

    def test_synthesize_single_chunk_prefers_fish_audio_and_falls_back_to_qwen3(self):
        fake_ogg = b"OggS\x00fish_audio_s3_pro_free"
        fake_wav = _make_dummy_wav()
        voice_client._fish_audio_cooldown_until = 0.0

        with patch.object(voice_client, "FISH_AUDIO_API_KEY", "sk-fish-test"), \
             patch.object(voice_client, "_fish_audio_tts", return_value=fake_ogg) as mock_fish, \
             patch.object(voice_client, "_qwen3_tts", return_value=fake_wav) as mock_qwen:
            out = voice_client._synthesize_single_chunk("Тестовый текст", ref_b64="", ref_transcript="ref")
        self.assertEqual(out, fake_ogg)
        mock_fish.assert_called_once()
        mock_qwen.assert_not_called()

        with patch.object(voice_client, "FISH_AUDIO_API_KEY", "sk-fish-test"), \
             patch.object(voice_client, "_fish_audio_tts", return_value=None) as mock_fish_fail, \
             patch.object(voice_client, "_qwen3_tts", return_value=fake_wav) as mock_qwen_fb:
            out_fb = voice_client._synthesize_single_chunk("Тестовый текст")
        self.assertEqual(out_fb, fake_wav)
        mock_fish_fail.assert_called_once()
        mock_qwen_fb.assert_called_once()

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
        with patch.object(voice_client, "_fish_audio_tts", return_value=None), \
             patch.object(voice_client, "_qwen3_tts", return_value=fake_wav) as mock_qwen, \
             patch.object(voice_client, "_apply_mood_prosody", return_value=modulated_wav) as mock_prosody, \
             patch.object(voice_client, "_convert_audio_to_ogg", return_value=None):
            res = voice_client.synthesize_speech(
                "Спокойная фраза",
                mood="Злой пацан",
            )
        self.assertEqual(res, modulated_wav)
        mock_qwen.assert_called_once()
        mock_prosody.assert_called_once()
        self.assertEqual(mock_prosody.call_args.args[1], "angry")

    def test_synthesize_speech_converts_wav_to_ogg_when_available(self):
        fake_wav = _make_dummy_wav()
        fake_ogg = b"OggS\x00dummy_opus"
        with patch.object(voice_client, "_fish_audio_tts", return_value=None), \
             patch.object(voice_client, "_qwen3_tts", return_value=fake_wav), \
             patch.object(voice_client, "_convert_audio_to_ogg", return_value=fake_ogg) as mock_ogg:
            res = voice_client.synthesize_speech("Обычная фраза")
        self.assertEqual(res, fake_ogg)
        mock_ogg.assert_called_once()

    def test_zerogpu_cooldown_and_cpu_mirror_fallback(self):
        fake_wav = _make_dummy_wav()
        voice_client._mirror_cooldown_until.clear()
        called_mirrors = []

        def fake_mirror_call(mirror, clean_text, ref_b64="", ref_mime="audio/ogg", ref_transcript=None, timeout=120):
            called_mirrors.append(mirror["name"])
            if mirror.get("zerogpu"):
                return None, True
            return fake_wav, False

        try:
            with patch.object(voice_client, "_call_qwen3_mirror", side_effect=fake_mirror_call):
                out1 = voice_client._qwen3_tts("Проверка звука")
                self.assertEqual(out1, fake_wav)
                self.assertIn("qwen3-official-gpu", called_mirrors)
                self.assertIn("qwen3-cpu-nagatori", called_mirrors)
                self.assertGreater(voice_client._mirror_cooldown_until.get("qwen3-official-gpu", 0), 0)

                called_mirrors.clear()
                out2 = voice_client._qwen3_tts("Второй запрос")
                self.assertEqual(out2, fake_wav)
                self.assertEqual(called_mirrors, ["qwen3-cpu-nagatori"])
        finally:
            voice_client._mirror_cooldown_until.clear()

    def test_apply_mood_prosody_avoids_asetrate(self):
        fake_wav = _make_dummy_wav()
        captured_cmds = []

        def fake_run(cmd, **kwargs):
            captured_cmds.append(cmd)
            out_path = cmd[-1]
            with open(out_path, "wb") as f:
                f.write(_make_dummy_wav(frames=260))

        with patch.object(voice_client.subprocess, "run", side_effect=fake_run):
            res = voice_client._apply_mood_prosody(fake_wav, "happy")

        self.assertTrue(captured_cmds)
        af_idx = captured_cmds[0].index("-af") + 1
        af_val = captured_cmds[0][af_idx]
        self.assertIn("atempo=", af_val)
        self.assertNotIn("asetrate", af_val)
        self.assertNotEqual(res, fake_wav)

    def test_synthesize_speech_respects_budget_and_chunk_cap(self):
        fake_wav = _make_dummy_wav()
        long_sentence = "Это очень длинный куплет песни про гараж и друзей, который продолжается. "
        long_text = long_sentence * 35  # > 2400 chars (would be 5+ chunks without cap)

        with patch.object(voice_client, "_synthesize_single_chunk", return_value=fake_wav) as mock_chunk, \
             patch.object(voice_client, "_convert_audio_to_ogg", return_value=None):
            res = voice_client.synthesize_speech(long_text)
        self.assertIsNotNone(res)
        self.assertLessEqual(mock_chunk.call_count, 3)

        # Time budget: after 1st chunk finishes, monotonic jumps past max_total_seconds -> stops at 1 chunk
        with patch.object(voice_client.time, "monotonic", side_effect=[100.0, 250.0]), \
             patch.object(voice_client, "_synthesize_single_chunk", return_value=fake_wav) as mock_budget_chunk, \
             patch.object(voice_client, "_convert_audio_to_ogg", return_value=None):
            res_budget = voice_client.synthesize_speech(long_text, max_total_seconds=95.0)
        self.assertEqual(res_budget, fake_wav)
        mock_budget_chunk.assert_called_once()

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

    def test_sse_wall_clock_deadline_aborts_heartbeat_loop(self):
        mirror = {
            "name": "qwen3-cpu-ayush",
            "host": "https://example.hf.space",
            "endpoint": "generate_voice_clone",
            "mode": "clone_full",
            "model_size": "0.6B",
            "zerogpu": False,
        }
        post_resp = MagicMock()
        post_resp.json.return_value = {"event_id": "evt1"}
        post_resp.raise_for_status.return_value = None

        sse_resp = MagicMock()
        sse_resp.raise_for_status.return_value = None
        sse_resp.__enter__.return_value = sse_resp
        sse_resp.__exit__.return_value = False
        # Бесконечный поток heartbeat-ов от Gradio, пока не сработает deadline
        sse_resp.iter_lines.return_value = iter([
            "event: heartbeat",
            "data: null",
            "event: heartbeat",
            "data: null",
            "event: heartbeat",
            "data: null",
        ])

        with patch.object(voice_client, "_prepare_reference_for_qwen3", return_value=({"url": "x"}, "ref")), \
             patch.object(voice_client, "_throttle_tts"), \
             patch.object(voice_client.requests, "post", return_value=post_resp), \
             patch.object(voice_client.requests, "get", return_value=sse_resp), \
             patch.object(voice_client.time, "monotonic", side_effect=[100.0, 105.0, 112.0]):
            wav, should_cooldown = voice_client._call_qwen3_mirror(mirror, "Привет", timeout=10)

        self.assertIsNone(wav)
        self.assertTrue(should_cooldown)

    def test_hf_token_sent_only_to_zerogpu_and_falls_back_to_anon(self):
        fake_wav = _make_dummy_wav()
        zerogpu_mirror = {
            "name": "qwen3-official-gpu",
            "host": "https://example.hf.space",
            "endpoint": "generate_voice_clone",
            "mode": "clone_full",
            "model_size": "1.7B",
            "zerogpu": True,
        }
        cpu_mirror = {
            "name": "qwen3-cpu-nagatori",
            "host": "https://cpu.example.hf.space",
            "endpoint": "generate_speech",
            "mode": "clone_simple",
            "model_size": None,
            "zerogpu": False,
        }

        seen_headers = []

        def fake_attempt(**kwargs):
            seen_headers.append(dict(kwargs["auth_headers"]))
            if kwargs["auth_headers"]:
                return None, True, True
            return fake_wav, False, False

        with patch.object(voice_client, "HUGGINGFACE_TOKEN", "hf_test_token_123"), \
             patch.object(voice_client, "_attempt_qwen3_mirror", side_effect=fake_attempt):
            wav_gpu, cd_gpu = voice_client._call_qwen3_mirror(zerogpu_mirror, "Привет", timeout=30)
            self.assertEqual(wav_gpu, fake_wav)
            self.assertFalse(cd_gpu)
            self.assertEqual(seen_headers, [{"Authorization": "Bearer hf_test_token_123"}, {}])

            seen_headers.clear()
            wav_cpu, cd_cpu = voice_client._call_qwen3_mirror(cpu_mirror, "Привет", timeout=30)
            self.assertEqual(wav_cpu, fake_wav)
            self.assertFalse(cd_cpu)
            self.assertEqual(seen_headers, [{}])

    def test_all_mirrors_in_cooldown_still_attempts_soonest_and_recovers(self):
        fake_wav = _make_dummy_wav()
        voice_client._mirror_cooldown_until.clear()
        called_mirrors = []
        now = voice_client.time.time()
        for idx, mirror in enumerate(voice_client.QWEN3_TTS_MIRRORS):
            voice_client._mirror_cooldown_until[mirror["name"]] = now + 800 - idx * 50
        voice_client._mirror_cooldown_until["qwen3-cpu-ayush"] = now + 10

        def fake_mirror_call(mirror, clean_text, ref_b64="", ref_mime="audio/ogg", ref_transcript=None, timeout=120):
            called_mirrors.append(mirror["name"])
            return fake_wav, False

        try:
            with patch.object(voice_client, "_call_qwen3_mirror", side_effect=fake_mirror_call):
                out = voice_client._qwen3_tts("Проверка восстановления")
            self.assertEqual(out, fake_wav)
            self.assertEqual(called_mirrors, ["qwen3-cpu-ayush"])
            self.assertNotIn("qwen3-cpu-ayush", voice_client._mirror_cooldown_until)
        finally:
            voice_client._mirror_cooldown_until.clear()

    def test_speech_text_does_not_drop_italic_only_reply(self):
        self.assertEqual(chat_manager._speech_text("*кивает* Привет!"), "Привет!")
        self.assertEqual(chat_manager._speech_text("*молча кивает и улыбается*"), "молча кивает и улыбается")

    def test_maybe_send_voice_retries_without_reply_when_target_deleted(self):
        cid = 123456789
        fake_wav = _make_dummy_wav()
        orig_enabled = chat_manager.voice_enabled.get(cid)
        orig_ref = chat_manager.voice_refs.get(cid)
        reply_msg = MagicMock()
        reply_msg.message_id = 42
        call_kwargs = []

        def fake_send_voice(chat_id, voice, **kwargs):
            call_kwargs.append(dict(kwargs))
            if kwargs.get("reply_to_message_id") is not None:
                raise RuntimeError("Bad Request: message to be replied not found")

        try:
            chat_manager.voice_enabled[cid] = True
            chat_manager.voice_refs[cid] = {"audio_b64": "", "mime": "audio/ogg", "transcript": "ref"}
            with patch.object(chat_manager.inventory_store, "get_chat_mood_override", return_value=None), \
                 patch.object(chat_manager, "synthesize_speech", return_value=fake_wav), \
                 patch.object(chat_manager.bot, "send_chat_action"), \
                 patch.object(chat_manager.bot, "send_voice", side_effect=fake_send_voice):
                ok = chat_manager._maybe_send_voice(cid, "Привет!", reply_to=reply_msg)
            self.assertTrue(ok)
            self.assertEqual(len(call_kwargs), 2)
            self.assertEqual(call_kwargs[0].get("reply_to_message_id"), 42)
            self.assertIsNone(call_kwargs[1].get("reply_to_message_id"))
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
