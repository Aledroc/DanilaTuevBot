import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import chat_manager
from config import chat_histories, chat_states, chat_goals


class TestDialoguePrompt(unittest.TestCase):
    def setUp(self):
        self.cid = -999111
        chat_histories.pop(self.cid, None)
        chat_states.pop(self.cid, None)
        chat_goals.pop(self.cid, None)

    def tearDown(self):
        chat_histories.pop(self.cid, None)
        chat_states.pop(self.cid, None)
        chat_goals.pop(self.cid, None)

    def test_archetype_and_style_at_top(self):
        state = {
            "full_name": "Пират Джек",
            "desc": "Дерзкий космический контрабандист с попугаем-киборгом",
            "style_prompt": "Отвечай с морским сленгом и короткой шуткой",
            "last_example_idx": None,
        }
        prompt = chat_manager.get_system_prompt(
            state,
            goal="Починить гипердвигатель до прихода патруля",
            story_phase="ЗАВЯЗКА (Ход 1.)",
            user_name="Алекс",
            cid=self.cid,
        )
        desc_pos = prompt.find(state["desc"])
        style_pos = prompt.find(state["style_prompt"])
        scene_pos = prompt.find("ТЕКУЩАЯ СЦЕНА:")
        rules_pos = prompt.find("ПРАВИЛА:")

        self.assertGreaterEqual(desc_pos, 0)
        self.assertGreaterEqual(style_pos, 0)
        self.assertGreater(scene_pos, desc_pos)
        self.assertGreater(scene_pos, style_pos)
        self.assertGreater(rules_pos, scene_pos)

    def test_anti_repeat_block_included_with_history(self):
        chat_histories[self.cid] = [
            {"role": "user", "content": "[Алекс]: Привет"},
            {"role": "assistant", "content": "*Щурится* Старая фраза один"},
            {"role": "assistant", "content": "*Усмехается* Старая фраза два"},
            {"role": "assistant", "content": "*Кивает* Старая фраза три"},
            {"role": "assistant", "content": "*Подмигивает* Старая фраза четыре"},
            {"role": "assistant", "content": "*Смеётся* Старая фраза пять"},
        ]
        state = {
            "full_name": "Данила Туев",
            "desc": "Суровый механик",
            "last_example_idx": None,
        }
        prompt = chat_manager.get_system_prompt(
            state,
            goal="Найти ключ на 14",
            story_phase="РАЗВИТИЕ (Ход 3.)",
            user_name="Алекс",
            cid=self.cid,
        )
        self.assertIn("АНТИ-ПОВТОР (СТРОГО):", prompt)
        self.assertIn("НЕ повторяй свои прошлые фразы", prompt)
        # Последние 4 реплики бота включены, самая старая (1-я) — нет
        self.assertNotIn("Старая фраза один", prompt)
        self.assertIn("Старая фраза два", prompt)
        self.assertIn("Старая фраза пять", prompt)

    def test_anti_repeat_block_omitted_without_history(self):
        state = {
            "full_name": "Данила Туев",
            "desc": "Суровый механик",
            "last_example_idx": None,
        }
        prompt = chat_manager.get_system_prompt(
            state,
            goal="Найти ключ на 14",
            story_phase="ЗАВЯЗКА (Ход 1.)",
            user_name="Алекс",
            cid=self.cid,
        )
        self.assertNotIn("АНТИ-ПОВТОР (СТРОГО):", prompt)

    def test_prepare_turn_refreshes_goal_every_4_turns(self):
        chat_states[self.cid] = {
            "full_name": "Данила Туев",
            "desc": "Суровый механик",
            "story_turn": 3,
        }
        chat_goals[self.cid] = "Старая цель"

        with patch.object(chat_manager, "_refresh_goal_async") as mock_refresh:
            state, goal = chat_manager._prepare_turn(self.cid)
            self.assertEqual(state["story_turn"], 4)
            self.assertEqual(goal, "Старая цель")
            mock_refresh.assert_called_once_with(self.cid, state, "Старая цель")

    def test_story_phase_cycles_every_4_turns(self):
        self.assertIn("ЗАВЯЗКА", chat_manager.get_story_phase(1))
        self.assertIn("ДЕЙСТВИЕ", chat_manager.get_story_phase(2))
        self.assertIn("КУЛЬМИНАЦИЯ", chat_manager.get_story_phase(3))
        self.assertIn("РАЗВЯЗКА", chat_manager.get_story_phase(4))
        self.assertIn("ЗАВЯЗКА", chat_manager.get_story_phase(5))
        self.assertIn("РАЗВЯЗКА", chat_manager.get_story_phase(8))

    def test_evolve_chat_goal_uses_ai_response(self):
        chat_histories[self.cid] = [
            {"role": "user", "content": "[Алекс]: Давай проверим подвал"},
        ]
        with patch.object(
            chat_manager,
            "get_ai_response",
            return_value="Спуститься в подвал с фонариком и выяснить, кто стучит по трубам.",
        ):
            new_goal = chat_manager._evolve_chat_goal(
                self.cid, "Суровый механик", "Старая цель"
            )
            self.assertEqual(
                new_goal,
                "Спуститься в подвал с фонариком и выяснить, кто стучит по трубам.",
            )


if __name__ == "__main__":
    unittest.main()
