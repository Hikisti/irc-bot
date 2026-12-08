from unittest.mock import MagicMock

import pytest

from tests.test_liiga_command import goal_event, make_game


class TestAnnounceEnd:
    def _game_with_periods(self, finished_type, periods):
        game = make_game(gid=2701280, home="Sport", away="Jokerit",
                          home_goals=[goal_event()] * 5, away_goals=[goal_event()] * 4,
                          ended=True, finished_type=finished_type)
        game["periods"] = periods
        return game

    def test_regulation_final_has_no_suffix(self, liiga_command):
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_REGULAR_GAME_TIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 1},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 1},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
        ])

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit"

    def test_overtime_final_gets_ot_suffix(self, liiga_command):
        # Regression test built from the real payload for Liiga game
        # 2701280 (Sport-Jokerit, 2026-09-01): a decisive overtime period
        # in "periods" pairs with an "ENDED_DURING_..." finishedType that
        # mentions "OVERTIME".
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_OVERTIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 2},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 0},
            {"index": 4, "category": "OVERTIME", "homeTeamGoals": 1, "awayTeamGoals": 0},
        ])

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit (OT)"

    OT_PERIODS = [
        {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
        {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 2},
        {"index": 3, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 0},
        {"index": 4, "category": "OVERTIME", "homeTeamGoals": 1, "awayTeamGoals": 0},
    ]

    def test_the_real_overtime_finished_type_gives_ot_and_no_mismatch_line(self, liiga_command, capsys):
        # 2026-10-16, JYP-Karpat: the feed's name for an overtime ending is ENDED_DURING_EXTENDED_GAME_TIME, which the
        # code did not know (the periods list carried the result and a mismatch line was journaled each time)
        bot = MagicMock()
        liiga_command._announce_end(bot, "#chan", self._game_with_periods("ENDED_DURING_EXTENDED_GAME_TIME", self.OT_PERIODS))
        assert bot.send_message.call_args[0][1] == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit (OT)"
        assert "end-suffix mismatch" not in capsys.readouterr().out

    def test_the_real_overtime_finished_type_alone_is_enough_when_the_periods_lag(self, liiga_command, capsys):
        bot = MagicMock()
        stale_periods = self.OT_PERIODS[:3]  # the overtime entry not in the list yet
        liiga_command._announce_end(bot, "#chan", self._game_with_periods("ENDED_DURING_EXTENDED_GAME_TIME", stale_periods))
        assert bot.send_message.call_args[0][1].endswith("Jokerit (OT)")
        assert "end-suffix mismatch" in capsys.readouterr().out  # the disagreement is still on record

    def test_a_shootout_in_the_periods_still_beats_the_extended_game_time_type(self, liiga_command):
        bot = MagicMock()
        periods = self.OT_PERIODS[:3] + [
            {"index": 4, "category": "OVERTIME", "homeTeamGoals": 0, "awayTeamGoals": 0},
            {"index": 5, "category": "WINNING_SHOT_COMPETITION", "homeTeamGoals": 1, "awayTeamGoals": 0},
        ]
        liiga_command._announce_end(bot, "#chan", self._game_with_periods("ENDED_DURING_EXTENDED_GAME_TIME", periods))
        assert bot.send_message.call_args[0][1].endswith("Jokerit (SO)")

    def test_shootout_final_gets_so_suffix(self, liiga_command):
        # Regression test built from the real payload for Liiga game
        # 2701280 (Sport-Jokerit, 2026-09-01, finishedType
        # "ENDED_DURING_WINNING_SHOT_COMPETITION") - confirmed live this
        # exact game actually went to a shootout.
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_WINNING_SHOT_COMPETITION", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 2},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 0},
            {"index": 4, "category": "OVERTIME", "homeTeamGoals": 0, "awayTeamGoals": 0},
            {"index": 5, "category": "WINNING_SHOT_COMPETITION", "homeTeamGoals": 1, "awayTeamGoals": 0},
        ])

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit (SO)"

    def test_finishedtype_and_periods_disagreement_is_logged(self, liiga_command, capsys):
        # A stale/generic finishedType at the exact "ended" transition
        # (a plausible eventual-consistency gap, not reproduced after the
        # fact - see the real incident this is a diagnostic for) must not
        # be silently swallowed: it should still be logged so a recurrence
        # leaves hard evidence instead of another unexplained missing
        # suffix.
        bot = MagicMock()
        game = self._game_with_periods("ACTIVE_OR_NOT_STARTED", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 2},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 0},
            {"index": 4, "category": "OVERTIME", "homeTeamGoals": 0, "awayTeamGoals": 0},
            {"index": 5, "category": "WINNING_SHOT_COMPETITION", "homeTeamGoals": 1, "awayTeamGoals": 0},
        ])

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit (SO)"  # periods still wins
        captured = capsys.readouterr()
        assert "end-suffix mismatch" in captured.out
        assert "2701280" in captured.out

    def test_periods_so_wins_over_a_generic_overtime_finishedtype(self, liiga_command, capsys):
        # Regression test for a real gap: finishedType "ENDED_DURING_
        # OVERTIME" is non-empty, so the old "suffix_from_type or
        # suffix_from_periods" logic picked "(OT)" and never even looked
        # at periods - even though a shootout only ever happens after a
        # scoreless overtime, so periods showing WINNING_SHOT_COMPETITION
        # here is strictly the more specific, and more reliable
        # (confirmed live), signal of the two.
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_OVERTIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 2},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 0},
            {"index": 4, "category": "OVERTIME", "homeTeamGoals": 0, "awayTeamGoals": 0},
            {"index": 5, "category": "WINNING_SHOT_COMPETITION", "homeTeamGoals": 1, "awayTeamGoals": 0},
        ])

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit (SO)"
        assert "end-suffix mismatch" in capsys.readouterr().out  # still logged, still diverges

    def test_scoreless_overtime_period_entry_is_not_mistaken_for_a_played_one(self, liiga_command):
        # A period category can apparently appear in the list even when
        # nothing happened in it (e.g. scheduling metadata) - only count
        # it if it actually has goals recorded.
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_REGULAR_GAME_TIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 1},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 1},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
            {"index": 4, "category": "OVERTIME", "homeTeamGoals": 0, "awayTeamGoals": 0},
        ])

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit"

    def test_attendance_is_appended_when_present(self, liiga_command):
        # Regression test built from the real payload for Liiga game
        # 2701291 (HPK-Ilves, 2026-09-08): "spectators" matches liiga.fi's
        # own "Yleisöä: N" figure exactly.
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_REGULAR_GAME_TIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 1},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 1},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
        ])
        game["spectators"] = 3532

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit | Yleisöä: 3532"

    def test_attendance_is_omitted_when_absent(self, liiga_command):
        # Some preseason/training games don't carry an attendance figure
        # at all - must not print a misleading "Yleisöä: None"/"0".
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_REGULAR_GAME_TIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 1},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 1},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
        ])

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert "Yleisöä" not in message

    @pytest.mark.parametrize("spectators", [0, 1, 99])
    def test_attendance_is_omitted_when_a_placeholder(self, liiga_command, spectators):
        # Game 2701615 (Jukurit-Lukko, 2026-11-28) ended with spectators=1
        # in the feed; the real figure, 2144, came later.
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_REGULAR_GAME_TIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 1},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 1},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
        ])
        game["spectators"] = spectators

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit"

    def test_attendance_of_100_is_shown(self, liiga_command):
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_REGULAR_GAME_TIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 1},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 1},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
        ])
        game["spectators"] = 100

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit | Yleisöä: 100"

    def test_attendance_follows_the_ot_so_suffix(self, liiga_command):
        bot = MagicMock()
        game = self._game_with_periods("ENDED_DURING_OVERTIME", [
            {"index": 1, "category": "NORMAL", "homeTeamGoals": 2, "awayTeamGoals": 2},
            {"index": 2, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 2},
            {"index": 3, "category": "NORMAL", "homeTeamGoals": 1, "awayTeamGoals": 0},
            {"index": 4, "category": "OVERTIME", "homeTeamGoals": 1, "awayTeamGoals": 0},
        ])
        game["spectators"] = 4200

        liiga_command._announce_end(bot, "#chan", game)

        message = bot.send_message.call_args[0][1]
        assert message == f"{liiga_command.FINAL_PREFIX} Sport 5-4 Jokerit (OT) | Yleisöä: 4200"
