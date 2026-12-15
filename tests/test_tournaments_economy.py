import contextlib
import datetime
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import db_adapter
import inventory


class TestTournamentsAndEconomy(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_bot.db"
        self._orig_db_url = db_adapter.DATABASE_URL
        self._orig_sqlite_path = db_adapter._SQLITE_PATH
        db_adapter.DATABASE_URL = ""
        db_adapter._SQLITE_PATH = self.db_path
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS game_scores (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_id TEXT,
                    game_name TEXT,
                    user_id INTEGER NOT NULL,
                    user_name TEXT,
                    score INTEGER NOT NULL DEFAULT 0,
                    chat_id INTEGER,
                    played_at INTEGER,
                    created_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS chat_stats (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    messages_count INTEGER NOT NULL DEFAULT 0,
                    items_collected INTEGER NOT NULL DEFAULT 0,
                    lethal_strikes INTEGER NOT NULL DEFAULT 0,
                    game_wins INTEGER NOT NULL DEFAULT 0,
                    items_given INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (chat_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS user_economy (
                    user_id INTEGER PRIMARY KEY,
                    coins INTEGER NOT NULL DEFAULT 0,
                    daily_streak INTEGER NOT NULL DEFAULT 0,
                    last_daily_claim TEXT,
                    last_message_award INTEGER NOT NULL DEFAULT 0,
                    total_messages INTEGER NOT NULL DEFAULT 0,
                    total_spent INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS user_perks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER,
                    perk_id TEXT NOT NULL,
                    extra_data TEXT,
                    active INTEGER NOT NULL DEFAULT 1,
                    purchased_at INTEGER NOT NULL DEFAULT 0,
                    expires_at INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS user_titles (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    granted_by TEXT,
                    granted_date TEXT,
                    PRIMARY KEY (chat_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS weekly_tournaments (
                    season_id TEXT PRIMARY KEY,
                    week_number INTEGER NOT NULL DEFAULT 1,
                    start_date TEXT,
                    end_date TEXT,
                    active INTEGER NOT NULL DEFAULT 1,
                    awarded INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS tournament_scores (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    season_id TEXT NOT NULL,
                    chat_id INTEGER,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    points INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(season_id, chat_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS tournament_game_scores (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    season_id TEXT NOT NULL,
                    chat_id INTEGER,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    game_id TEXT NOT NULL,
                    best_score INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(season_id, chat_id, user_id, game_id)
                );
                CREATE TABLE IF NOT EXISTS user_achievements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    achievement_id TEXT NOT NULL,
                    unlocked_at INTEGER NOT NULL DEFAULT 0,
                    claimed INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (user_id, achievement_id)
                );
                CREATE TABLE IF NOT EXISTS inventory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER,
                    user_id INTEGER NOT NULL,
                    item_name TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS user_archetype_history (
                    user_id INTEGER NOT NULL,
                    archetype_key TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS user_archetypes (
                    user_id INTEGER NOT NULL,
                    archetype_key TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS user_preferences (
                    user_id INTEGER PRIMARY KEY,
                    selected_archetype TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.commit()

    def tearDown(self):
        db_adapter.DATABASE_URL = self._orig_db_url
        db_adapter._SQLITE_PATH = self._orig_sqlite_path
        self.tmp_dir.cleanup()

    def test_1_no_duplicate_record_game_score_definition(self):
        src = Path(inventory.__file__).read_text(encoding="utf-8")
        defs = [line for line in src.splitlines() if line.strip().startswith("def record_game_score(")]
        self.assertEqual(len(defs), 1, f"Expected 1 record_game_score definition, found {len(defs)}")

    def test_2_tournament_scoring_and_anticheat(self):
        chat_id = -100123456
        uid = 1001

        # Anti-cheat: negative and excessive scores rejected
        with self.assertRaises(ValueError):
            inventory.record_game_score("timberjack", uid, "Alice", chat_id=chat_id, score=-5)
        with self.assertRaises(ValueError):
            inventory.record_game_score("timberjack", uid, "Alice", chat_id=chat_id, score=inventory.MAX_GAME_SCORE + 1)

        # First game score: 100
        r1 = inventory.record_game_score("timberjack", uid, "Alice", chat_id=chat_id, score=100)
        self.assertEqual(r1["personal_best"], 100)
        self.assertTrue(r1["is_new_record"])
        self.assertEqual(r1["tournament_points"], 100)

        # Lower score in same game: must NOT reduce tournament score
        r2 = inventory.record_game_score("timberjack", uid, "Alice", chat_id=chat_id, score=40)
        self.assertEqual(r2["personal_best"], 100)
        self.assertFalse(r2["is_new_record"])
        self.assertEqual(r2["tournament_points"], 100)

        # Second game score: 50 -> total tournament score = 100 + 50 = 150
        r3 = inventory.record_game_score("game2048", uid, "Alice", chat_id=chat_id, score=50)
        self.assertEqual(r3["tournament_points"], 150)

        # New record in first game: 120 -> total tournament score = 120 + 50 = 170
        r4 = inventory.record_game_score("timberjack", uid, "Alice", chat_id=chat_id, score=120)
        self.assertEqual(r4["personal_best"], 120)
        self.assertTrue(r4["is_new_record"])
        self.assertEqual(r4["tournament_points"], 170)

        # Verify DB consistency between tournament_game_scores and tournament_scores
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            tgs_sum = conn.execute(
                "SELECT SUM(best_score) FROM tournament_game_scores WHERE user_id = ? AND chat_id = ?",
                (uid, chat_id),
            ).fetchone()[0]
            ts_pts = conn.execute(
                "SELECT points FROM tournament_scores WHERE user_id = ? AND chat_id = ?",
                (uid, chat_id),
            ).fetchone()[0]
            self.assertEqual(tgs_sum, 170)
            self.assertEqual(ts_pts, 170)

        # Verify leaderboards are consistent
        tour = inventory.get_current_tournament(chat_id=chat_id)
        self.assertEqual(len(tour["leaderboard"]), 1)
        self.assertEqual(tour["leaderboard"][0]["user_id"], uid)
        self.assertEqual(tour["leaderboard"][0]["points"], 170)

        top_timber = inventory.get_top_game_scores(game_name="timberjack", chat_id=chat_id)
        self.assertEqual(top_timber[0]["score"], 120)

        all_lbs = inventory.get_all_games_leaderboards(chat_id=chat_id)
        self.assertEqual(all_lbs["timberjack"][0]["score"], 120)
        self.assertEqual(all_lbs["game2048"][0]["score"], 50)

        # Verify chat_id=None does not create duplicate rows in tournament_scores
        inventory.record_game_score("timberjack", 2002, "Solo", chat_id=None, score=30)
        inventory.record_game_score("timberjack", 2002, "Solo", chat_id=None, score=60)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM tournament_scores WHERE user_id = 2002 AND chat_id IS NULL"
            ).fetchone()[0]
            pts = conn.execute(
                "SELECT points FROM tournament_scores WHERE user_id = 2002 AND chat_id IS NULL"
            ).fetchone()[0]
            self.assertEqual(cnt, 1)
            self.assertEqual(pts, 60)

    def test_3_season_rollover_and_idempotent_awards(self):
        chat_id = -100999
        week1_meta = ("season_2026_w01", 1, "2025-12-29", "2026-01-04")
        week2_meta = ("season_2026_w02", 2, "2026-01-05", "2026-01-11")

        # Play in week 1
        with patch.object(inventory, "_get_current_season_meta", return_value=week1_meta):
            inventory.record_game_score("timberjack", 1, "First", chat_id=chat_id, score=300)
            inventory.record_game_score("timberjack", 2, "Second", chat_id=chat_id, score=200)
            inventory.record_game_score("timberjack", 3, "Third", chat_id=chat_id, score=100)

            coins_before = {uid: inventory.get_user_coins(uid) for uid in (1, 2, 3)}

            # Award week 1 winners
            awarded = inventory.award_weekly_tournament_winners(season_id="season_2026_w01")
            self.assertEqual(len(awarded), 3)
            self.assertEqual(inventory.get_user_coins(1), coins_before[1] + 500)
            self.assertEqual(inventory.get_user_coins(2), coins_before[2] + 300)
            self.assertEqual(inventory.get_user_coins(3), coins_before[3] + 150)

            # Second call must be idempotent (no duplicate rewards)
            awarded_again = inventory.award_weekly_tournament_winners(season_id="season_2026_w01")
            self.assertEqual(awarded_again, [])
            self.assertEqual(inventory.get_user_coins(1), coins_before[1] + 500)

            # Old season must be inactive
            with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
                active_val = conn.execute(
                    "SELECT active FROM weekly_tournaments WHERE season_id = 'season_2026_w01'"
                ).fetchone()[0]
                self.assertEqual(active_val, 0)

        # Roll over to week 2: leaderboard must start at 0 (empty), no leakage from week 1
        with patch.object(inventory, "_get_current_season_meta", return_value=week2_meta):
            w2 = inventory.get_current_tournament(chat_id=chat_id)
            self.assertEqual(w2["season_id"], "season_2026_w02")
            self.assertTrue(w2["active"])
            self.assertEqual(w2["leaderboard"], [])

    def test_4_achievements_and_shop_economy(self):
        uid = 5005
        chat_id = -100555

        # Unlock timber_beast (requires 50+ in timberman/timberjack)
        inventory.record_game_score("timberjack", uid, "Achiever", chat_id=chat_id, score=60)
        inventory.check_user_achievements(uid)

        bal_before = inventory.get_user_coins(uid)
        claim1 = inventory.claim_achievement_reward(uid, "timber_beast")
        self.assertTrue(claim1["success"])
        self.assertEqual(inventory.get_user_coins(uid), bal_before + claim1["reward"])

        # Claiming same achievement again must fail and not add coins
        bal_after_first = inventory.get_user_coins(uid)
        claim2 = inventory.claim_achievement_reward(uid, "timber_beast")
        self.assertFalse(claim2["success"])
        self.assertEqual(inventory.get_user_coins(uid), bal_after_first)

        # Claim all when none left must fail cleanly
        claim_all = inventory.claim_all_achievement_rewards(uid)
        if claim_all["success"]:
            # If another achievement was unlocked (e.g. night_owl/early_bird), a second claim_all must return False
            claim_all_2 = inventory.claim_all_achievement_rewards(uid)
            self.assertFalse(claim_all_2["success"])

        # Shop: buying expensive item with insufficient coins must fail and not make balance negative
        bal_now = inventory.get_user_coins(uid)
        res_fail = inventory.buy_shop_item(uid, "vip_badge", chat_id=chat_id)
        self.assertFalse(res_fail["success"])
        self.assertEqual(inventory.get_user_coins(uid), bal_now)
        self.assertGreaterEqual(inventory.get_user_coins(uid), 0)

        # Shop: add coins and buy custom_title
        inventory.add_coins(uid, 1000, reason="test")
        bal_rich = inventory.get_user_coins(uid)
        res_ok = inventory.buy_shop_item(
            uid,
            "custom_title",
            chat_id=chat_id,
            extra_data={"title": "Король Качалки"},
        )
        self.assertTrue(res_ok["success"])
        self.assertEqual(inventory.get_user_coins(uid), bal_rich - res_ok["price"])
        self.assertEqual(inventory.get_user_title(chat_id, uid), "Король Качалки")

        # Direct spend_coins cannot make balance negative
        self.assertFalse(inventory.spend_coins(uid, inventory.get_user_coins(uid) + 1))
        self.assertGreaterEqual(inventory.get_user_coins(uid), 0)

    def test_5_unawarded_finished_seasons_and_chat_announcement(self):
        import chat_manager

        chat_id = -100777
        week1_meta = ("season_2026_w49", 49, "2026-11-30", "2026-12-06")
        with patch.object(inventory, "_get_current_season_meta", return_value=week1_meta):
            inventory.record_game_score("timberjack", 11, "Champion", chat_id=chat_id, score=500)

        finished = inventory.get_unawarded_finished_seasons(today_iso="2026-12-15")
        self.assertIn("season_2026_w49", finished)

        with patch.object(inventory, "get_all_group_chat_ids", return_value=[chat_id]), \
             patch.object(chat_manager.bot, "send_message") as mock_send:
            announced = chat_manager.announce_weekly_cup_winners(season_id="season_2026_w49")

        self.assertEqual(len(announced), 1)
        mock_send.assert_called_once()
        sent_cid, sent_text = mock_send.call_args.args[:2]
        self.assertEqual(sent_cid, chat_id)
        self.assertIn("ИТОГИ ЕЖЕНЕДЕЛЬНОГО КУБКА ЧАТА", sent_text)
        self.assertIn("Champion", sent_text)
        self.assertEqual(inventory.get_unawarded_finished_seasons(today_iso="2026-12-15"), [])


if __name__ == "__main__":
    unittest.main()
