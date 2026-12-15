"""Exercise the CLI against recorded shapes, without a game session."""
import io
import json
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).with_name("tu-deck-grabber.py")
TARGETS = {"hunting_targets": {"42": {"user_id": 42}, "55": {"user_id": 55}}}
START = {"battle_data": {"battle_id": "71", "end_time": "0"}}
WIN = {"battle_data": {"battle_id": 71, "winner": 1}}
WAR = {"faction_war": {"battle_energy": "2"}}


class BattleCommands(unittest.TestCase):
    def invoke(self, command, *replies, status=0):
        calls = []
        responses = iter(replies)

        def request(method, url, **kwargs):
            self.assertEqual(method, "POST")
            message = parse_qs(urlsplit(url).query)["message"][0]
            if message != "getBattleResults":
                self.assertIs(kwargs["retries"], False)
                self.assertFalse(kwargs["redirect"])
            body = parse_qs(kwargs["body"])
            calls.append((message, {k: v[0] for k, v in body.items()}))
            data = next(responses)
            if isinstance(data, bytes):
                return SimpleNamespace(status=200, data=data)
            return SimpleNamespace(status=200, data=json.dumps(data).encode())

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "test.ini"
            config.write_text("[CORE]\ndefault_login=test\n[test]\nuser_id=12\n")
            argv = [str(SCRIPT), "-c", str(config), "-b", folder + "/db", *command.split()]
            with patch.object(sys, "argv", argv), patch("urllib3.PoolManager.request", side_effect=request):
                with redirect_stdout(output), redirect_stderr(output), self.assertRaises(SystemExit) as exit:
                    runpy.run_path(str(SCRIPT), run_name="__main__")
            self.assertEqual(exit.exception.code, status, output.getvalue())
        self.assertEqual(list(responses), [])
        return calls, output.getvalue()

    def test_explicit_arena_target_and_skip(self):
        calls, output = self.invoke("arena 55", TARGETS, START, WIN)
        self.assertEqual([name for name, _ in calls], ["getHuntingTargets", "startHuntingBattle", "playCard"])
        self.assertEqual(calls[1][1]["target_user_id"], "55")
        self.assertEqual(calls[2][1]["battle_id"], "71")
        self.assertEqual(calls[2][1]["host_id"], "12")
        self.assertEqual(calls[2][1]["skip"], "1")
        self.assertIn("Win", output)

    def test_brawl_already_finished(self):
        calls, output = self.invoke("brawl", {"battle_data": {"winner": "0"}})
        self.assertEqual(calls[0][0], "fightBrawlBattle")
        self.assertIn("Lose", output)

    def test_arena_default_and_deck_output(self):
        battle = {"winner": 1, "host_is_attacker": "1", "defend_commander": 7,
                  "card_map": {"101": 18, "102": 18, "1": 8}}
        calls, output = self.invoke("arena", TARGETS, {"battle_data": battle})
        self.assertEqual(calls[1][1]["target_user_id"], "42")
        self.assertIn("[7], [18] #2", output)

    def test_grab_last_battle(self):
        battle = {"winner": 0, "host_is_attacker": "0", "attack_commander": 9,
                  "card_map": {"1": 15, "101": 22}}
        calls, output = self.invoke("grab", {"battle_data": battle})
        self.assertEqual(calls[0][0], "getBattleResults")
        self.assertIn("[9], [15]", output)

    def test_war_slot(self):
        for command, slot in [("war", "1"), ("war 3", "3")]:
            calls, _ = self.invoke(command, WAR, START, WIN)
            self.assertEqual([name for name, _ in calls], ["updateFactionWar", "startFactionWarBattle", "playCard"])
            self.assertEqual(calls[1][1]["slot_id"], slot)

    def test_stop_before_start(self):
        self.invoke("war 0", status=1)
        self.invoke("brawl 2", status=1)
        self.invoke("war", {"faction_war": {"battle_energy": 0}}, status=1)
        self.invoke("arena 99", TARGETS, status=1)

    def test_no_retry_or_unrelated_result(self):
        self.invoke("brawl", b"", status=1)
        self.invoke("brawl", {"result": False}, status=1)
        self.invoke("brawl", START, {"battle_data": {"battle_id": 72, "winner": 1}}, status=1)


if __name__ == "__main__":
    unittest.main()
