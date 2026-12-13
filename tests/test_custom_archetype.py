import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import inventory
import chat_manager as cm


class TestCustomArchetypeFlow(unittest.TestCase):
    TEST_USER_ID = 999888771
    TEST_CHAT_ID = -999888771

    def setUp(self):
        self.created_keys = []
        cm.chat_states.pop(self.TEST_CHAT_ID, None)
        cm.chat_histories.pop(self.TEST_CHAT_ID, None)
        cm.chat_goals.pop(self.TEST_CHAT_ID, None)
        cm.custom_prompts.pop(self.TEST_CHAT_ID, None)

    def tearDown(self):
        cm.chat_states.pop(self.TEST_CHAT_ID, None)
        cm.chat_histories.pop(self.TEST_CHAT_ID, None)
        cm.chat_goals.pop(self.TEST_CHAT_ID, None)
        cm.custom_prompts.pop(self.TEST_CHAT_ID, None)
        for key in self.created_keys:
            try:
                inventory.delete_custom_archetype(key, user_id=self.TEST_USER_ID)
            except Exception:
                pass
        try:
            with inventory._connect() as conn:
                conn.execute("DELETE FROM chat_active_archetype WHERE chat_id = ?", (self.TEST_CHAT_ID,))
                conn.execute("DELETE FROM user_preferences WHERE user_id = ?", (self.TEST_USER_ID,))
        except Exception:
            pass

    @patch.object(cm, "_generate_and_send", return_value=None)
    @patch.object(cm, "_generate_archetype_goal", return_value="Тестовая цель")
    @patch.object(cm, "ai_generate_name", side_effect=["Виктор Гаражный", "Временное Имя", "Сергей Гаражный"])
    @patch.object(cm.bot, "send_message", return_value=None)
    def test_create_select_sync_restore_and_death_preserves_custom_archetype(
        self, _mock_send, _mock_name, _mock_goal, _mock_gen_send
    ):
        # 1. Создание кастомного архетипа
        created = inventory.add_custom_archetype(
            user_id=self.TEST_USER_ID,
            user_name="TestPlayer",
            title="Мастер гаражного тюнинга",
            desc="Суровый автомеханик из гаражного кооператива, говорит про карбюраторы и изоленту.",
            action="*роняет ключ на 19 в смотровую яму*",
        )
        key = created["key"]
        self.created_keys.append(key)
        self.assertTrue(key.startswith("custom_"))
        self.assertIn("Суровый автомеханик", created["prompt"])

        # 2. Выбор кастомного архетипа
        selected = inventory.select_user_archetype(self.TEST_USER_ID, key)
        self.assertEqual(selected["key"], key)
        self.assertEqual(inventory.get_selected_archetype(self.TEST_USER_ID), key)

        # 3. Синхронизация с чатом
        sync_info = cm.sync_archetype_to_chat(
            chat_id=self.TEST_CHAT_ID,
            archetype_title=selected["name"],
            desc=selected["prompt"],
            archetype_key=key,
        )
        self.assertEqual(sync_info["archetype_key"], key)
        self.assertEqual(sync_info["archetype_title"], "Мастер гаражного тюнинга")

        state = cm.chat_states[self.TEST_CHAT_ID]
        self.assertEqual(state["archetype_key"], key)
        self.assertTrue(state["manual_archetype"])
        self.assertEqual(state["desc"], selected["prompt"])

        persisted = inventory.get_active_chat_archetype(self.TEST_CHAT_ID)
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted["archetype_key"], key)
        self.assertEqual(persisted["prompt"], selected["prompt"])

        # 4. Имитация перезапуска бота -> init_chat_state должен восстановить кастомный архетип из БД
        cm.chat_states.pop(self.TEST_CHAT_ID, None)
        cm.init_chat_state(self.TEST_CHAT_ID)

        restored = cm.chat_states[self.TEST_CHAT_ID]
        self.assertEqual(restored["archetype_key"], key)
        self.assertEqual(restored["archetype_title"], "Мастер гаражного тюнинга")
        self.assertEqual(restored["desc"], selected["prompt"])
        self.assertTrue(restored["manual_archetype"])

        # 5. Имитация смерти персонажа -> выбранный архетип и промпт НЕ должны замениться на случайного персонажа
        cm._handle_death(self.TEST_CHAT_ID, restored)
        self.assertEqual(restored["archetype_key"], key)
        self.assertEqual(restored["archetype_title"], "Мастер гаражного тюнинга")
        self.assertEqual(restored["desc"], selected["prompt"])
        self.assertTrue(restored["manual_archetype"])
        self.assertEqual(restored["full_name"], "Сергей Гаражный")


if __name__ == "__main__":
    unittest.main()
