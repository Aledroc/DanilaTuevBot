import base64
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

import config
import ai_client
import DanilaTuev_Bot


class TestVisionConfigAndFallback(unittest.TestCase):
    def test_vision_models_are_multimodal(self):
        self.assertTrue(len(config.VISION_MODELS) >= 3)
        self.assertEqual(config.VISION_MODELS[0], "qwen/qwen3-vl-plus:free")
        for bad in (
            "cohere/command-a-vision",
            "mistralai/mistral-large-2512",
            "mistralai/ministral-14b",
            "cohere/command-a",
        ):
            self.assertNotIn(bad, config.VISION_MODELS)

    def test_extract_image_vision_content_and_reply_photo(self):
        fake_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
        photo_msg = SimpleNamespace(
            photo=[SimpleNamespace(file_id="p1", file_size=1234)],
            document=None,
        )
        with patch.object(DanilaTuev_Bot.bot, "get_file", return_value=SimpleNamespace(file_path="photos/p1.jpg", file_size=len(fake_jpg))), \
             patch.object(DanilaTuev_Bot.bot, "download_file", return_value=fake_jpg):
            vc = DanilaTuev_Bot._extract_image_vision_content(photo_msg, "Саня", "Что тут?")
        self.assertIsNotNone(vc)
        self.assertEqual(vc[0]["type"], "text")
        self.assertEqual(vc[1]["type"], "image_url")
        self.assertTrue(vc[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

        cid = -777666555
        replied = SimpleNamespace(
            from_user=SimpleNamespace(id=111, first_name="Саня", username="sanya", is_bot=False),
            photo=[SimpleNamespace(file_id="p_rep", file_size=1234)],
            document=None,
            video=None,
            video_note=None,
        )
        text_msg = SimpleNamespace(
            chat=SimpleNamespace(id=cid, type="private", title=None, username=None),
            from_user=SimpleNamespace(id=111, first_name="Саня", username="sanya", is_bot=False),
            content_type="text",
            text="Что на этом фото?",
            caption=None,
            entities=[],
            reply_to_message=replied,
        )
        try:
            DanilaTuev_Bot.chat_states[cid] = {
                "name": "Данила",
                "first_name": "Данила",
                "full_name": "Данила Туев",
                "desc": "Мужик из общаги",
                "prompt": "Мужик из общаги",
                "gender": "m",
                "archetype": "danila",
                "story_turn": 1,
                "date": "2026-12-13",
            }
            DanilaTuev_Bot.chat_histories[cid] = []
            DanilaTuev_Bot.config.chat_goals[cid] = "Двигать сцену"
            with patch.object(DanilaTuev_Bot.bot, "get_file", return_value=SimpleNamespace(file_path="photos/p_rep.jpg", file_size=len(fake_jpg))), \
                 patch.object(DanilaTuev_Bot.bot, "download_file", return_value=fake_jpg), \
                 patch.object(DanilaTuev_Bot.bot, "send_chat_action"), \
                 patch.object(DanilaTuev_Bot.time, "sleep"), \
                 patch.object(DanilaTuev_Bot, "_generate_and_send", return_value=True) as mock_gen:
                DanilaTuev_Bot.handle_text(text_msg)
            mock_gen.assert_called_once()
            self.assertTrue(mock_gen.call_args.kwargs.get("is_vision"))
            sent_msgs = mock_gen.call_args.args[2]
            self.assertIsInstance(sent_msgs[-1]["content"], list)
            self.assertEqual(sent_msgs[-1]["content"][1]["type"], "image_url")
        finally:
            DanilaTuev_Bot.chat_states.pop(cid, None)
            DanilaTuev_Bot.chat_histories.pop(cid, None)
            DanilaTuev_Bot.config.chat_goals.pop(cid, None)

    def test_vision_fallback_logs_errors_and_avoids_no_eyes_prompt(self):
        captured_payloads = []

        def fake_post(url, headers=None, json=None, timeout=None):
            captured_payloads.append((url, json))
            resp = MagicMock()
            # Все vision-вызовы (где есть image_url) падают с 500
            has_image = any(
                isinstance(m.get("content"), list)
                for m in (json or {}).get("messages", [])
            )
            if has_image:
                resp.status_code = 500
                resp.json.return_value = {"error": {"message": "vision down"}}
                resp.text = "vision down"
                return resp
            # Текстовый фолбэк отвечает успешно
            resp.status_code = 200
            resp.json.return_value = {
                "choices": [{"message": {"content": "Ого, любопытно выглядит!"}, "finish_reason": "stop"}]
            }
            return resp

        vision_msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Посмотри на фото"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/4AAQ"}},
                ],
            }
        ]

        with patch.object(ai_client, "_throttle_ai", return_value=None), \
             patch.object(ai_client.requests, "post", side_effect=fake_post):
            reply = ai_client.get_ai_response("Ты Данила.", vision_msgs, max_tokens=100, is_vision=True)

        self.assertEqual(reply, "Ого, любопытно выглядит!")
        # Проверяем, что в LAST_AI_TRACE записаны причины отказа vision-моделей
        self.assertIn("vision down", config.LAST_AI_TRACE)
        self.assertIn("[vision-fallback]", config.LAST_AI_TRACE)
        # Проверяем, что в текстовый фолбэк НЕ уходит провокационная фраза
        text_calls = [
            j for _, j in captured_payloads
            if not any(isinstance(m.get("content"), list) for m in j.get("messages", []))
        ]
        self.assertTrue(text_calls)
        last_user_msg = text_calls[0]["messages"][-1]["content"]
        self.assertNotIn("Картинка не загрузилась", last_user_msg)

    def test_live_vision_with_danila_face(self):
        img_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "danila_face.jpg")
        self.assertTrue(os.path.exists(img_path), "danila_face.jpg must exist")
        with open(img_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")

        vision_msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Опиши кратко на русском, кто на фото."},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }
        ]
        reply = ai_client.get_ai_response(
            "Ты помощник, отвечай кратко на русском.",
            vision_msgs,
            max_tokens=120,
            is_vision=True,
        )
        self.assertIsNotNone(reply)
        low = reply.lower()
        self.assertNotIn("нет глаз", low)
        self.assertNotIn("не могу обработать изображение", low)
        self.assertTrue(
            any(w in low for w in ("мужчин", "человек", "парен", "волос", "футболк", "бород", "щетин")),
            f"Unexpected vision description: {reply!r}",
        )


if __name__ == "__main__":
    unittest.main()
