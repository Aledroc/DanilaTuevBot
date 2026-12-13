"""Тесты чтения видео и видеосообщений полностью без cv2 (OpenCV)."""

import base64
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

# Блокируем cv2 на уровне sys.modules до импорта модулей проекта
sys.modules["cv2"] = None

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import video_reader  # noqa: E402


FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
FAKE_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


class TestVideoNoCv2(unittest.TestCase):
    def setUp(self):
        # Гарантируем, что cv2 заблокирован в каждом тесте
        sys.modules["cv2"] = None

    def test_no_cv2_import_in_codebase(self):
        """В video_reader.py и DanilaTuev_Bot.py не должно быть import cv2."""
        for fname in ("video_reader.py", "DanilaTuev_Bot.py"):
            path = os.path.join(PROJECT_ROOT, fname)
            with open(path, encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("import cv2", src, f"Найден import cv2 в {fname}")
            self.assertNotIn("from cv2", src, f"Найден from cv2 в {fname}")

    def test_is_video_message_detection(self):
        msg_video = SimpleNamespace(video=SimpleNamespace(file_id="v1"), video_note=None, document=None)
        msg_note = SimpleNamespace(video=None, video_note=SimpleNamespace(file_id="vn1"), document=None)
        msg_doc_mime = SimpleNamespace(
            video=None, video_note=None,
            document=SimpleNamespace(file_id="d1", mime_type="video/mp4", file_name="clip.bin"),
        )
        msg_doc_ext = SimpleNamespace(
            video=None, video_note=None,
            document=SimpleNamespace(file_id="d2", mime_type="application/octet-stream", file_name="movie.MOV"),
        )
        msg_photo = SimpleNamespace(
            video=None, video_note=None,
            document=SimpleNamespace(file_id="d3", mime_type="image/jpeg", file_name="pic.jpg"),
        )

        self.assertTrue(video_reader.is_video_message(msg_video))
        self.assertTrue(video_reader.is_video_message(msg_note))
        self.assertTrue(video_reader.is_video_message(msg_doc_mime))
        self.assertTrue(video_reader.is_video_message(msg_doc_ext))
        self.assertFalse(video_reader.is_video_message(msg_photo))

    def test_multi_frame_extraction_without_cv2(self):
        """Если декодер доступен, извлекаются 3 ключевых кадра и передаются в vision."""
        bot = MagicMock()
        bot.get_file.return_value = SimpleNamespace(file_path="videos/test.mp4", file_size=1024)
        bot.download_file.return_value = b"FAKE_MP4_BYTES"

        message = SimpleNamespace(
            video=SimpleNamespace(
                file_id="vid_123",
                thumbnail=SimpleNamespace(file_id="thumb_123"),
                duration=12,
                width=1280,
                height=720,
                file_size=1024,
                file_name="clip.mp4",
                mime_type="video/mp4",
            ),
            video_note=None,
            document=None,
        )

        with patch.object(video_reader, "has_video_decoder", return_value=True), \
             patch.object(video_reader, "extract_video_frames", return_value=([FAKE_JPEG, FAKE_JPEG, FAKE_JPEG], "ffmpeg")):
            res = video_reader.read_video_for_vision(bot, message, max_frames=3)

        self.assertEqual(res.source, "ffmpeg")
        self.assertEqual(len(res.frames), 3)
        self.assertEqual(res.frames[0][1], "image/jpeg")

        content = video_reader.build_video_vision_content(res, "Данила", "Смотри что вышло")
        self.assertIsNotNone(content)
        self.assertEqual(len(content), 4)  # 1 text + 3 image_url
        self.assertIn("3 ключевых кадра", content[0]["text"])
        self.assertIn("длительность 12с", content[0]["text"])
        self.assertIn("1280x720", content[0]["text"])
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_thumbnail_fallback_without_decoder_and_cv2(self):
        """Без декодера видео и без cv2 бот использует встроенное превью Telegram (thumbnail/thumb)."""
        bot = MagicMock()
        bot.get_file.return_value = SimpleNamespace(file_path="thumbnails/t1.jpg", file_size=len(FAKE_JPEG))
        bot.download_file.return_value = FAKE_JPEG

        # Проверяем legacy-атрибут thumb на video_note
        message = SimpleNamespace(
            video=None,
            video_note=SimpleNamespace(
                file_id="vnote_1",
                thumb=SimpleNamespace(file_id="thumb_legacy_1"),
                duration=7,
                length=384,
                file_size=50000,
            ),
            document=None,
        )

        with patch.object(video_reader, "has_video_decoder", return_value=False):
            res = video_reader.read_video_for_vision(bot, message, max_frames=3)

        self.assertEqual(res.source, "thumbnail")
        self.assertEqual(len(res.frames), 1)
        self.assertEqual(res.frames[0][0], base64.b64encode(FAKE_JPEG).decode("ascii"))
        self.assertEqual(res.frames[0][1], "image/jpeg")

        content = video_reader.build_video_vision_content(res, "Иван", "")
        self.assertIsNotNone(content)
        self.assertEqual(len(content), 2)
        self.assertIn("видеокружок", content[0]["text"].lower())
        self.assertIn("кадр-превью", content[0]["text"])
        self.assertIn("длительность 7с", content[0]["text"])

    def test_metadata_only_fallback_no_crash(self):
        """Если нет ни декодера, ни превью — бот не падает и возвращает metadata_only."""
        bot = MagicMock()
        message = SimpleNamespace(
            video=None,
            video_note=None,
            document=SimpleNamespace(
                file_id="doc_vid_1",
                thumbnail=None,
                file_size=2048,
                file_name="secret.mp4",
                mime_type="video/mp4",
            ),
        )

        with patch.object(video_reader, "has_video_decoder", return_value=False):
            res = video_reader.read_video_for_vision(bot, message, max_frames=3)

        self.assertEqual(res.source, "metadata_only")
        self.assertEqual(res.frames, [])
        self.assertIsNone(video_reader.build_video_vision_content(res, "Аня", "глянь"))
        self.assertIn("secret.mp4", res.metadata.format_summary())

    def test_detect_image_mime(self):
        self.assertEqual(video_reader.detect_image_mime(FAKE_JPEG), "image/jpeg")
        self.assertEqual(video_reader.detect_image_mime(FAKE_PNG), "image/png")


if __name__ == "__main__":
    unittest.main()
