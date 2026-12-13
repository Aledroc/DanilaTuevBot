import base64
import os
import unittest
from unittest.mock import patch, MagicMock

import config
import ai_client


class TestVisionConfigAndFallback(unittest.TestCase):
    def test_vision_models_are_multimodal(self):
        self.assertTrue(len(config.VISION_MODELS) >= 3)
        self.assertEqual(config.VISION_MODELS[0], "cohere/command-a-vision")
        for bad in ("mistralai/mistral-large-2512", "mistralai/ministral-14b", "cohere/command-a"):
            self.assertNotIn(bad, config.VISION_MODELS)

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
