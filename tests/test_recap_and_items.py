"""Tests for daily recap date isolation and blocking unrequested [[ITEM_ADD]]."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Force local SQLite before importing db_adapter/inventory
os.environ["DATABASE_URL"] = ""

import db_adapter
import inventory as inventory_store
import chat_manager


class TestRecapAndItems(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_url = db_adapter.DATABASE_URL
        self._orig_sqlite_path = db_adapter._SQLITE_PATH
        db_adapter.DATABASE_URL = ""
        db_adapter._SQLITE_PATH = Path(self._tmpdir.name) / "test_bot.sqlite3"
        # Initialize core tables needed by inventory_store and _get_chat_day_context
        with inventory_store._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_targets (
                    chat_id INTEGER PRIMARY KEY,
                    title TEXT DEFAULT '',
                    username TEXT DEFAULT '',
                    is_private INTEGER DEFAULT 0,
                    updated_at INTEGER DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_members (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    display_name TEXT NOT NULL,
                    username TEXT DEFAULT '',
                    last_seen_date TEXT DEFAULT '',
                    last_reward_date TEXT DEFAULT '',
                    PRIMARY KEY (chat_id, user_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS inventory (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    item_name TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (chat_id, user_id, item_name)
                )
                """
            )
        chat_manager._model_item_grants = {}

    def tearDown(self):
        db_adapter.DATABASE_URL = self._orig_db_url
        db_adapter._SQLITE_PATH = self._orig_sqlite_path
        self._tmpdir.cleanup()

    def test_chat_day_log_filters_by_date_and_cleans_old_records(self):
        cid = -100123456
        # Log messages on three different dates
        inventory_store.log_chat_message(cid, "Старик", "Событие 4 дня назад", msg_date="2026-04-10")
        inventory_store.log_chat_message(cid, "Вчерашний", "Первая реплика вчера", msg_date="2026-04-13")
        inventory_store.log_chat_message(cid, "Вчерашний2", "Вторая реплика вчера", msg_date="2026-04-13")
        inventory_store.log_chat_message(cid, "Сегодняшний", "Реплика сегодня", msg_date="2026-04-14")

        # 2026-04-10 is older than 2 days from 2026-04-14 -> auto-cleaned
        old_msgs = inventory_store.get_chat_day_messages(cid, "2026-04-10")
        self.assertEqual(old_msgs, [])

        # 2026-04-13 has only its own 2 messages in chronological order
        y_msgs = inventory_store.get_chat_day_messages(cid, "2026-04-13")
        self.assertEqual(len(y_msgs), 2)
        self.assertEqual(y_msgs[0]["text"], "Первая реплика вчера")
        self.assertEqual(y_msgs[1]["text"], "Вторая реплика вчера")

        # 2026-04-14 has only today's message
        t_msgs = inventory_store.get_chat_day_messages(cid, "2026-04-14")
        self.assertEqual(len(t_msgs), 1)
        self.assertEqual(t_msgs[0]["user_name"], "Сегодняшний")

    def test_daily_recap_context_excludes_old_dates_and_old_items(self):
        cid = -100555666
        with inventory_store._connect() as conn:
            conn.execute("INSERT INTO chat_targets (chat_id, title) VALUES (?, ?)", (cid, "Качалка"))
            conn.execute(
                "INSERT INTO chat_members (chat_id, user_id, display_name, last_seen_date) VALUES (?, ?, ?, ?)",
                (cid, 1, "Дима", "2026-04-13"),
            )
            conn.execute(
                "INSERT INTO chat_members (chat_id, user_id, display_name, last_seen_date) VALUES (?, ?, ?, ?)",
                (cid, 2, "СтарыйИгрок", "2026-04-01"),
            )
            conn.execute(
                "INSERT INTO inventory (chat_id, user_id, item_name, quantity) VALUES (?, ?, ?, ?)",
                (cid, 2, "Древняя гиря", 5),
            )

        inventory_store.log_chat_message(cid, "Дима", "Качали бицуху весь вечер", msg_date="2026-04-13")
        inventory_store.log_chat_message(cid, "Ваня", "Это уже новый день", msg_date="2026-04-14")

        # Put stale text into in-memory chat_histories to verify recap ignores it
        chat_manager.chat_histories[cid] = [{"role": "user", "content": "[Призрак]: Событие прошлой недели"}]

        captured_prompts = []

        def fake_ai(prompt, **kwargs):
            captured_prompts.append(prompt)
            return "Отличный был день в качалке, Дима молодец, всем спокойной ночи и до завтра!"

        with patch.object(chat_manager, "get_ai_response", side_effect=fake_ai):
            recap = chat_manager.generate_daily_recap(cid, "Данила", "Тренер", target_date="2026-04-13")

        self.assertTrue(len(recap) >= 40)
        self.assertEqual(len(captured_prompts), 1)
        prompt = captured_prompts[0]
        self.assertIn("Качали бицуху весь вечер", prompt)
        self.assertIn("Дима", prompt)
        self.assertNotIn("СтарыйИгрок", prompt)
        self.assertNotIn("Древняя гиря", prompt)
        self.assertNotIn("Это уже новый день", prompt)
        self.assertNotIn("Событие прошлой недели", prompt)

    def test_unrequested_item_add_is_blocked(self):
        cid = -100777888
        uid = 42
        msgs = [{"role": "user", "content": "[Дима]: Привет, как дела?"}]

        with patch.object(chat_manager, "get_ai_response", return_value="Здорово! Держи-ка на удачу. [[ITEM_ADD:Случайный банан]]"), \
             patch.object(chat_manager, "_deliver_reply"), \
             patch.object(chat_manager.bot, "send_message"):
            ok = chat_manager._generate_and_send(
                cid, "system", msgs,
                inventory_user_id=uid,
                inventory_user_name="Дима",
            )

        self.assertTrue(ok)
        items = inventory_store.get_items(cid, uid)
        self.assertEqual(items, [], "Random [[ITEM_ADD]] without take/give intent must be blocked")

    def test_explicit_take_intent_allowed_up_to_daily_limit(self):
        cid = -100777999
        uid = 43

        for idx, item in enumerate(("Фонарь", "Компас", "Веревка"), start=1):
            msgs = [{"role": "user", "content": f"[Дима]: я беру {item}"}]
            with patch.object(chat_manager, "get_ai_response", return_value=f"*кивает* Бери. [[ITEM_ADD:{item}]]"), \
                 patch.object(chat_manager, "_deliver_reply"), \
                 patch.object(chat_manager.bot, "send_message"):
                ok = chat_manager._generate_and_send(
                    cid, "system", msgs,
                    inventory_user_id=uid,
                    inventory_user_name="Дима",
                )
            self.assertTrue(ok)

        items = inventory_store.get_items(cid, uid)
        item_names = [it["name"] for it in items]
        self.assertEqual(len(item_names), 2, f"Expected daily limit of 2 items, got {item_names}")
        self.assertIn("Фонарь", item_names)
        self.assertIn("Компас", item_names)
        self.assertNotIn("Веревка", item_names)

    def test_pre_granted_item_announces_in_chat(self):
        cid = -100778000
        uid = 44
        msgs = [{"role": "user", "content": "[Дима]: Привет!"}]
        with patch.object(chat_manager, "get_ai_response", return_value="Держи кружку чая!"), \
             patch.object(chat_manager, "_deliver_reply"), \
             patch.object(chat_manager.bot, "send_message") as mock_send:
            ok = chat_manager._generate_and_send(
                cid, "system", msgs,
                inventory_user_id=uid,
                inventory_user_name="Дима",
                pre_granted_items=["Кружка чая"],
            )
        self.assertTrue(ok)
        mock_send.assert_called_once()
        sent_text = mock_send.call_args.args[1]
        self.assertIn("🎒 Дима получает: <b>Кружка чая</b>", sent_text)


if __name__ == "__main__":
    unittest.main()
