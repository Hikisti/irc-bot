"""Tests of the NHL tracker's goal ledger and retractions (src/nhl_goal_ledger.py)."""
from unittest.mock import MagicMock, patch

import pytest

from irc_format import RESET
from nhl_goal_ledger import NHLGoalLedgerMixin
from tests.nhl_test_helpers import (
    goal_play, make_pbp, make_schedule_game, penalty_play, review_play, roster_spot,
    seeded, stoppage_play,
)


class TestRealGoals:
    def test_filters_by_team_and_requires_a_scorer(self, nhl_command):
        pbp = make_pbp(home_id=10, away_id=20, plays=[
            goal_play(event_owner_team_id=10, scoring_player_id=100),
            goal_play(event_owner_team_id=20, scoring_player_id=200),
            # Not a goal at all.
            {"typeDescKey": "shot-on-goal", "details": {"eventOwnerTeamId": 10}},
            # A goal-typed play with no scorer - shouldn't count as real.
            {"typeDescKey": "goal", "details": {"eventOwnerTeamId": 10}},
        ])
        home_goals = nhl_command._real_goals(pbp, "homeTeam")
        away_goals = nhl_command._real_goals(pbp, "awayTeam")
        assert len(home_goals) == 1
        assert len(away_goals) == 1

    def test_shootout_goals_are_included(self, nhl_command):
        pbp = make_pbp(home_id=10, plays=[
            goal_play(period_number=5, period_type="SO", event_owner_team_id=10, home_score=2, away_score=2),
        ])
        assert len(nhl_command._real_goals(pbp, "homeTeam")) == 1


class TestGoalOrder:
    """Several goals seen in one poll must come out in the order they were
    scored, both teams interleaved. They used to be announced one team at a
    time (home's goals, then away's) - visible when a tracker recovered a
    stretch of a game and a 2-2 line landed before the 0-1 that came first.
    Home team id is 10, away 20 in make_pbp()."""

    def _pbp(self, plays):
        roster = [roster_spot(1, "Home", "First"), roster_spot(2, "Away", "Second"),
                  roster_spot(3, "Home", "Third"), roster_spot(4, "Away", "Fourth")]
        return make_pbp(game_id=1, home_id=10, away_id=20, roster=roster, plays=plays)

    def _plays(self):
        return [
            goal_play(event_id=1, event_owner_team_id=10, scoring_player_id=1, home_score=1, away_score=0),
            goal_play(event_id=2, event_owner_team_id=20, scoring_player_id=2, home_score=1, away_score=1),
            goal_play(event_id=3, event_owner_team_id=10, scoring_player_id=3, home_score=2, away_score=1),
            goal_play(event_id=4, event_owner_team_id=20, scoring_player_id=4, home_score=2, away_score=2),
        ]

    def _announced(self, nhl_command, pbp, announced):
        bot = MagicMock()
        nhl_command._announce_new_goals(bot, "#nhl.fi", pbp, announced)
        return [call.args[1] for call in bot.send_message.call_args_list]

    def test_goals_come_out_in_the_order_they_were_scored_across_both_teams(self, nhl_command):
        messages = self._announced(nhl_command, self._pbp(self._plays()), {})

        scorers = [next(name for name in ("First", "Second", "Third", "Fourth") if name in m) for m in messages]
        assert scorers == ["First", "Second", "Third", "Fourth"]  # not First, Third, Second, Fourth
        assert "1-0" in messages[0] and "1-1" in messages[1] and "2-1" in messages[2] and "2-2" in messages[3]

    def test_only_goals_not_announced_yet_are_new_and_still_ordered(self, nhl_command):
        # the first goal (home, 1-0) is already announced: new are Second (away), Third (home), Fourth (away)
        messages = self._announced(nhl_command, self._pbp(self._plays()), {("score", 10, 1, 0): seeded(1)})

        scorers = [next(name for name in ("First", "Second", "Third", "Fourth") if name in m) for m in messages]
        assert scorers == ["Second", "Third", "Fourth"]

    def test_nothing_new_announces_nothing(self, nhl_command):
        everything = nhl_command._resolve_goals(self._pbp(self._plays()), {})[2]
        assert self._announced(nhl_command, self._pbp(self._plays()), everything) == []

    def test_a_poll_announces_a_multi_goal_backlog_in_game_order(self, nhl_command):
        bot = MagicMock()
        nhl_command._channels["#nhl.fi"] = {"stop_event": MagicMock(), "thread": None, "games": {
            1: {"home_id": 10, "away_id": 20, "announced": {}, "ended": False},
        }}
        game = make_schedule_game(gid=1, home_id=10, away_id=20, game_state="LIVE")

        with patch.object(nhl_command, "_fetch_today_games", return_value={1: game}), \
             patch.object(nhl_command, "_fetch_play_by_play", return_value=self._pbp(self._plays())):
            nhl_command._poll_once(bot, "#nhl.fi")

        scores = [call.args[1].split("|")[0] for call in bot.send_message.call_args_list]
        assert ["1-0" in scores[0], "1-1" in scores[1], "2-1" in scores[2], "2-2" in scores[3]] == [True] * 4


class TestAnnouncedGoalRecord:
    """Goals are remembered by (team, running score) plus event id, not by a
    count per team (issue #20). Each case below was seen in a real feed."""

    HOME, AWAY = 10, 20

    def _pbp(self, *plays):
        roster = [roster_spot(i, f"P{i}", "X") for i in range(1, 9)]
        return make_pbp(game_id=1, home_id=self.HOME, away_id=self.AWAY, plays=list(plays), roster=roster)

    def _goal(self, event_id, team, home, away, scorer=1, **kw):
        return goal_play(event_id=event_id, event_owner_team_id=team, scoring_player_id=scorer,
                         home_score=home, away_score=away, **kw)

    def _poll_sequence(self, nhl_command, feeds, all_lines=False):
        """Runs one poll per feed and returns every GOAL: line sent (every line
        sent with all_lines)."""
        bot = MagicMock()
        nhl_command._channels["#nhl.fi"] = {"stop_event": MagicMock(), "thread": None, "games": {
            1: {"home_id": self.HOME, "away_id": self.AWAY, "announced": {}, "ended": False},
        }}
        game = make_schedule_game(gid=1, home_id=self.HOME, away_id=self.AWAY, game_state="LIVE")
        for feed in feeds:
            # _fetch_tracked_games, not _fetch_today_games: after the first poll the
            # stored games carry their slate date and the schedule is fetched by it.
            with patch.object(nhl_command, "_fetch_tracked_games", return_value={1: game}), \
                 patch.object(nhl_command, "_fetch_play_by_play", return_value=feed) as fetch:
                nhl_command._poll_once(bot, "#nhl.fi")
            assert fetch.call_count == 1  # every poll in the sequence really ran
        lines = [c.args[1] for c in bot.send_message.call_args_list]
        if all_lines:
            return lines
        return [line for line in lines if "GOAL:" in line and "NO GOAL:" not in line]

    # -- a goal that vanishes for a poll and comes back (same id) ------------

    def test_goal_that_disappears_for_a_poll_and_returns_is_announced_once(self, nhl_command):
        goal = self._goal(155, self.AWAY, 0, 1, scorer=1, assist1=2, assist2=3)
        lines = self._poll_sequence(nhl_command, [self._pbp(goal), self._pbp(), self._pbp(goal)])
        assert len(lines) == 1

    def test_the_same_with_different_assists_on_the_way_back(self, nhl_command):
        first = self._goal(155, self.AWAY, 0, 1, scorer=1, assist1=2, assist2=3)
        back = self._goal(155, self.AWAY, 0, 1, scorer=1, assist1=4)
        lines = self._poll_sequence(nhl_command, [self._pbp(first), self._pbp(), self._pbp(back)])
        assert len(lines) == 1

    # -- the same goal listed twice with two scorers, one of them renumbered (#68) -------

    def _overtime_pair(self):
        """The real sequence of 2026-10-29: the decisive overtime goal (home side, 3-4) is announced; then the
        feed lists a second overtime goal by another player 3 s earlier (3-4) and renumbers the first to 3-5;
        a poll later both are listed at 3-4; then the second is gone."""
        winner = self._goal(1142, self.HOME, 4, 3, scorer=1, period_number=4, period_type="OT", time_in_period="03:27")
        winner_renumbered = self._goal(1142, self.HOME, 5, 3, scorer=1, period_number=4, period_type="OT",
                                       time_in_period="03:27")
        other = self._goal(1141, self.HOME, 4, 3, scorer=2, period_number=4, period_type="OT", time_in_period="03:24")
        return winner, winner_renumbered, other

    def test_an_overtime_goal_listed_twice_with_two_scorers_is_announced_once(self, nhl_command, capsys):
        winner, renumbered, other = self._overtime_pair()
        feeds = [self._pbp(winner), self._pbp(other, renumbered), self._pbp(other, winner), self._pbp(winner)]
        lines = self._poll_sequence(nhl_command, feeds)
        assert len(lines) == 1 and "P1" in lines[0] and "4-3" in lines[0]  # no 3-4 by the other player, no 3-5
        assert "not announcing it yet" in capsys.readouterr().out

    def test_the_same_when_the_feed_only_ever_shows_the_renumbered_pair_once(self, nhl_command):
        winner, renumbered, other = self._overtime_pair()
        lines = self._poll_sequence(nhl_command, [self._pbp(winner), self._pbp(other, renumbered), self._pbp(winner)])
        assert len(lines) == 1

    def test_the_order_of_the_plays_in_the_feed_does_not_matter(self, nhl_command):
        winner, renumbered, other = self._overtime_pair()
        lines = self._poll_sequence(nhl_command, [self._pbp(winner), self._pbp(renumbered, other), self._pbp(winner, other)])
        assert len(lines) == 1

    def test_a_goal_inserted_before_an_announced_one_is_announced_after_the_hold_not_lost(self, nhl_command):
        """The same feed shape for a goal that really exists (the feed missed it and adds it earlier in the game, so
        the announced goal moves to the next running score): held one poll at the announced goal's score, then
        INSERTED_GOAL_HOLD_POLLS polls as a goal listed before a known one, then announced."""
        winner, renumbered, other = self._overtime_pair()
        hold = nhl_command.INSERTED_GOAL_HOLD_POLLS
        feeds = [self._pbp(winner)] + [self._pbp(other, renumbered)] * (hold + 2)
        lines = self._poll_sequence(nhl_command, feeds[:-1])
        assert len(lines) == 1 and "P1" in lines[0]
        lines = self._poll_sequence(nhl_command, feeds)
        assert len(lines) == 2 and "P1" in lines[0] and "P2" in lines[1]

    def test_a_replacement_when_the_old_entry_is_gone_is_still_announced_at_once(self, nhl_command):
        # the first scorer named was wrong: the old entry is removed and the new one (other scorer) takes its place
        old = self._goal(1142, self.HOME, 4, 3, scorer=1, period_number=4, period_type="OT", time_in_period="03:27")
        new = self._goal(1141, self.HOME, 4, 3, scorer=2, period_number=4, period_type="OT", time_in_period="03:24")
        lines = self._poll_sequence(nhl_command, [self._pbp(old), self._pbp(new)])
        assert len(lines) == 2 and "P2" in lines[1]

    # -- the same goal listed under two ids ----------------------------------

    def test_two_plays_for_one_goal_in_the_same_poll_are_announced_once_the_first_listed(self, nhl_command):
        a = self._goal(278, self.AWAY, 0, 2, scorer=5)
        b = self._goal(279, self.AWAY, 0, 2, scorer=6)
        lines = self._poll_sequence(nhl_command, [self._pbp(a, b)])
        assert len(lines) == 1 and "P5" in lines[0]

    def test_a_duplicate_listed_before_the_announced_play_is_ignored(self, nhl_command):
        # the real sequence: play 279 announced, then 278 appears *before* it in the list
        later, earlier = self._goal(279, self.AWAY, 0, 2, scorer=6), self._goal(278, self.AWAY, 0, 2, scorer=5)
        lines = self._poll_sequence(nhl_command, [self._pbp(later), self._pbp(earlier, later)])
        assert len(lines) == 1 and "P6" in lines[0]  # the old behaviour announced 279 a second time

    def test_a_duplicate_listed_after_the_announced_play_is_ignored(self, nhl_command):
        first, second = self._goal(278, self.AWAY, 0, 2, scorer=5), self._goal(279, self.AWAY, 0, 2, scorer=6)
        lines = self._poll_sequence(nhl_command, [self._pbp(first), self._pbp(first, second)])
        assert len(lines) == 1

    def test_when_the_feed_drops_the_duplicate_nothing_is_announced(self, nhl_command):
        a, b = self._goal(278, self.AWAY, 0, 2, scorer=5), self._goal(279, self.AWAY, 0, 2, scorer=6)
        lines = self._poll_sequence(nhl_command, [self._pbp(b), self._pbp(a, b), self._pbp(a)])
        assert len(lines) == 1

    # -- a removed goal followed by a real one with the same running score ----

    def test_goal_after_a_disallowed_one_with_the_same_running_score_is_announced(self, nhl_command):
        disallowed = self._goal(1, self.AWAY, 0, 2, scorer=1)   # announced, then removed
        real = self._goal(2, self.AWAY, 0, 2, scorer=2)         # the team's next goal: same running score
        lines = self._poll_sequence(nhl_command, [self._pbp(disallowed), self._pbp(), self._pbp(real)])
        assert len(lines) == 2

    def test_a_removal_and_the_next_goal_in_the_same_poll_is_not_swallowed(self, nhl_command):
        disallowed = self._goal(1, self.AWAY, 0, 1, scorer=1)
        real = self._goal(2, self.AWAY, 0, 1, scorer=2)
        lines = self._poll_sequence(nhl_command, [self._pbp(disallowed), self._pbp(real)])
        assert len(lines) == 2  # the old per-team count saw 1 -> 1 and announced nothing

    # -- identity edge cases ---------------------------------------------------

    def test_a_goal_whose_running_score_was_renumbered_but_whose_id_is_known_is_not_repeated(self, nhl_command):
        before = self._goal(7, self.AWAY, 0, 3)
        renumbered = self._goal(7, self.AWAY, 0, 2)
        lines = self._poll_sequence(nhl_command, [self._pbp(before), self._pbp(renumbered)])
        assert len(lines) == 1

    def test_shootout_goals_of_one_team_are_each_announced(self, nhl_command):
        # confirmed live: every shootout goal carries the same running score and clock 00:00
        so1 = self._goal(1253, self.HOME, 2, 2, scorer=1, period_number=5, period_type="SO", time_in_period="00:00")
        so2 = self._goal(1258, self.HOME, 2, 2, scorer=2, period_number=5, period_type="SO", time_in_period="00:00")
        lines = self._poll_sequence(nhl_command, [self._pbp(so1), self._pbp(so1, so2)])
        assert len(lines) == 2

    def test_missing_running_score_falls_back_to_the_event_id(self, nhl_command):
        one = self._goal(1, self.AWAY, None, None)
        two = self._goal(2, self.AWAY, None, None, scorer=2)
        lines = self._poll_sequence(nhl_command, [self._pbp(one), self._pbp(one, two), self._pbp(one, two)])
        assert len(lines) == 2

    def test_missing_running_score_and_id_falls_back_to_period_and_clock(self, nhl_command):
        a = self._goal(None, self.AWAY, None, None, time_in_period="05:00")
        b = self._goal(None, self.AWAY, None, None, scorer=2, time_in_period="09:00")
        del a["eventId"], b["eventId"]
        lines = self._poll_sequence(nhl_command, [self._pbp(a), self._pbp(a, b), self._pbp(a, b)])
        assert len(lines) == 2

    def test_goals_of_both_teams_with_the_same_running_score_digits_are_distinct(self, nhl_command):
        home = self._goal(1, self.HOME, 1, 0)
        away = self._goal(2, self.AWAY, 1, 1)
        assert len(self._poll_sequence(nhl_command, [self._pbp(home, away)])) == 2

    # -- record handling --------------------------------------------------------

    def test_the_stored_record_is_not_mutated_in_place(self, nhl_command):
        goal = self._goal(1, self.AWAY, 0, 1)
        stored = {}
        nhl_command._resolve_goals(self._pbp(goal), stored)
        assert stored == {}

    def test_seeding_records_both_ids_of_a_doubly_listed_goal(self, nhl_command):
        a, b = self._goal(278, self.AWAY, 0, 2), self._goal(279, self.AWAY, 0, 2)
        record = nhl_command._resolve_goals(self._pbp(a, b), {}, seed=True)[2]
        assert record == {("score", self.AWAY, 0, 2): seeded(278, 279)}

    def test_a_goal_already_in_the_feed_when_tracking_started_is_never_announced(self, nhl_command):
        goal = self._goal(1, self.AWAY, 0, 1)
        record = nhl_command._resolve_goals(self._pbp(goal), {}, seed=True)[2]
        assert nhl_command._resolve_goals(self._pbp(goal), record)[0] == []


class TestRetraction:
    """A goal that was announced and then stays out of the feed is retracted
    (issue #13, stage 1). Cases are the real ones seen over three nights."""

    HOME, AWAY = 10, 20
    # A goal gone with no reason in the feed is retracted after this many missed polls (#64).
    NO_REASON_MISSES = NHLGoalLedgerMixin.RETRACT_AFTER_MISSING_POLLS + NHLGoalLedgerMixin.REASON_WAIT_POLLS

    def _pbp(self, *plays):
        roster = [roster_spot(i, f"P{i}", "X") for i in range(1, 9)]
        return make_pbp(game_id=1, home_id=self.HOME, away_id=self.AWAY, plays=list(plays), roster=roster)

    def _quiet(self, *plays):
        """A feed with other plays in it but none of the goals under test."""
        return self._pbp({"typeDescKey": "faceoff", "eventId": 900, "periodDescriptor": {"number": 3, "periodType": "REG"},
                          "timeInPeriod": "01:00", "details": {}}, *plays)

    def _goal(self, event_id=1, team=None, home=0, away=1, scorer=1, **kw):
        kw.setdefault("time_in_period", "05:25")
        kw.setdefault("period_number", 3)
        return goal_play(event_id=event_id, event_owner_team_id=team or self.AWAY, scoring_player_id=scorer,
                         home_score=home, away_score=away, **kw)

    def _run(self, nhl_command, feeds, seeded_record=None):
        bot = MagicMock()
        nhl_command._channels["#nhl.fi"] = {"stop_event": MagicMock(), "thread": None, "games": {
            1: {"home_id": self.HOME, "away_id": self.AWAY, "announced": seeded_record or {}, "ended": False},
        }}
        game = make_schedule_game(gid=1, home_id=self.HOME, away_id=self.AWAY, game_state="LIVE")
        for feed in feeds:
            with patch.object(nhl_command, "_fetch_tracked_games", return_value={1: game}), \
                 patch.object(nhl_command, "_fetch_play_by_play", return_value=feed):
                nhl_command._poll_once(bot, "#nhl.fi")
        return [c.args[1] for c in bot.send_message.call_args_list]

    def _retractions(self, lines):
        return [line for line in lines if "NO GOAL:" in line]

    def _goals(self, lines):
        return [line for line in lines if "GOAL:" in line and "NO GOAL:" not in line]

    # -- when -----------------------------------------------------------------

    def test_a_goal_gone_for_three_polls_is_not_retracted_and_not_repeated_when_it_returns(self, nhl_command):
        goal = self._goal()
        lines = self._run(nhl_command, [self._pbp(goal), self._quiet(), self._quiet(), self._quiet(), self._pbp(goal)])
        assert self._retractions(lines) == [] and len(self._goals(lines)) == 1

    def test_the_miss_counter_starts_over_when_the_goal_returns(self, nhl_command):
        goal = self._goal()
        gap = [self._quiet()] * 3
        lines = self._run(nhl_command, [self._pbp(goal)] + gap + [self._pbp(goal)] + gap)
        assert self._retractions(lines) == []  # 3 + 3 missed polls, never 4 in a row

    def test_a_goal_gone_for_good_is_retracted_once(self, nhl_command):
        goal = self._goal()
        lines = self._run(nhl_command, [self._pbp(goal)] + [self._quiet()] * 7)
        assert len(self._retractions(lines)) == 1

    def test_the_retraction_names_the_goal_and_the_current_score(self, nhl_command):
        goal = self._goal(scorer=1)
        lines = self._run(nhl_command, [self._pbp(goal)] + [self._quiet()] * self.NO_REASON_MISSES)
        text = self._retractions(lines)[0]
        assert "NO GOAL:" in text
        assert "Carolina Hurricanes 0-0 Florida Panthers" in text
        # clock and period right after the score, as in the GOAL: line; never "the 3rd goal"
        assert f"Florida Panthers{RESET} 05:25 3rd | P1 X (Florida Panthers) was disallowed" in text
        assert "the 05:25" not in text
        assert "(" not in text.split("disallowed", 1)[1]  # no explanation without a stoppage

    def test_a_goal_without_a_clock_or_period_label_has_no_double_space(self, nhl_command):
        posted = {"team": "Florida Panthers", "scorer_name": "P1 X", "label": "", "period": 3, "clock": ""}
        text = nhl_command._format_retraction(self._quiet(), posted)
        assert f"Florida Panthers{RESET} | P1 X (Florida Panthers) was disallowed" in text

    def test_a_goal_that_returns_after_being_retracted_is_announced_again(self, nhl_command):
        goal = self._goal()
        lines = self._run(nhl_command, [self._pbp(goal)] + [self._quiet()] * self.NO_REASON_MISSES + [self._pbp(goal)])
        assert len(self._retractions(lines)) == 1 and len(self._goals(lines)) == 2

    def test_fetch_failures_do_not_count_as_missing(self, nhl_command):
        goal = self._goal()
        lines = self._run(nhl_command, [self._pbp(goal), self._quiet(), self._quiet(), None, None, None, None, self._quiet()])
        assert self._retractions(lines) == []  # only three real misses

    def test_goals_already_in_the_feed_when_tracking_started_are_never_retracted(self, nhl_command):
        record = {("score", self.AWAY, 0, 1): seeded(1)}
        assert self._retractions(self._run(nhl_command, [self._quiet()] * 8, seeded_record=record)) == []

    def test_the_resolver_reports_nothing_gone_for_goals_that_were_only_seeded(self, nhl_command):
        record = {("score", self.AWAY, 0, 1): seeded(1)}
        for _ in range(8):
            _, gone, record = nhl_command._resolve_goals(self._quiet(), record)
            assert gone == []

    def test_a_renumbered_goal_is_not_mistaken_for_a_missing_one(self, nhl_command):
        before, after = self._goal(7, away=3), self._goal(7, away=2)
        lines = self._run(nhl_command, [self._pbp(before)] + [self._pbp(after)] * 6)
        assert self._retractions(lines) == [] and len(self._goals(lines)) == 1

    # -- replaced by the next goal -----------------------------------------------

    def test_a_goal_replaced_at_once_is_announced_without_calling_the_old_one_disallowed(self, nhl_command):
        # real case: a first entry by player A, removed 20 s later, and 20 s after that the same goal
        # (same team, same running score) under player B: a correction, not a disallowed goal
        old, new = self._goal(1, scorer=1), self._goal(2, scorer=2)
        lines = self._run(nhl_command, [self._pbp(old), self._pbp(new)])
        assert len(lines) == 2 and "P1 X" in lines[0] and "P2 X" in lines[1]
        assert self._retractions(lines) == []

    def test_a_replacement_by_a_new_scorer_is_journaled(self, nhl_command, capsys):
        # 2026-12-05 (#114): the channel gets an ordinary second GOAL line, so the journal says it was a correction
        old, new = self._goal(1, scorer=1, time_in_period="01:15"), self._goal(2, scorer=2, time_in_period="01:16")
        self._run(nhl_command, [self._pbp(old), self._pbp(new)])
        assert ("NHL: game 1: goal (team 20, 0-1) as event [2] replaces goal 01:15 3rd by P1 X at the same score, "
                "announcing the new entry: 01:16 3rd by P2 X") in capsys.readouterr().out

    def test_a_new_scorer_at_the_score_of_a_seeded_goal_is_not_journaled_as_a_correction(self, nhl_command, capsys):
        # nothing was posted for a goal already in the feed when tracking started, so no line is being corrected
        record = {("score", self.AWAY, 0, 1): seeded(1)}
        lines = self._run(nhl_command, [self._pbp(self._goal(2, scorer=2))], seeded_record=record)
        assert len(self._goals(lines)) == 1 and "announcing the new entry" not in capsys.readouterr().out

    def test_the_same_goal_re_keyed_with_a_new_id_and_clock_is_not_announced_again(self, nhl_command, capsys):
        # real case (#60): removed and re-listed in the same poll, a new id, the clock a second earlier
        old = self._goal(1, scorer=1, time_in_period="13:21")
        new = self._goal(2, scorer=1, time_in_period="13:20", assist1=7)
        lines = self._run(nhl_command, [self._pbp(old), self._pbp(new), self._pbp(new)])
        assert len(self._goals(lines)) == 1 and self._retractions(lines) == []
        assert "same scorer and period, not announced again" in capsys.readouterr().out

    def test_the_same_scorer_in_another_period_at_the_same_score_is_announced(self, nhl_command):
        old = self._goal(1, scorer=1, period_number=1)
        new = self._goal(2, scorer=1, period_number=2)
        assert len(self._goals(self._run(nhl_command, [self._pbp(old), self._pbp(new)]))) == 2

    def test_a_replacement_after_a_miss_or_two_is_still_not_a_retraction(self, nhl_command):
        old, new = self._goal(1, scorer=1), self._goal(2, scorer=2)
        lines = self._run(nhl_command, [self._pbp(old), self._quiet(), self._quiet(), self._pbp(new)])
        assert self._retractions(lines) == [] and len(self._goals(lines)) == 2

    def test_a_goal_after_one_that_was_retracted_on_its_own_is_announced_and_nothing_else_is_said(self, nhl_command):
        disallowed, next_goal = self._goal(1, scorer=1), self._goal(2, scorer=2, time_in_period="15:00")
        feeds = [self._pbp(disallowed)] + [self._quiet()] * self.NO_REASON_MISSES + [self._pbp(next_goal)]
        lines = self._run(nhl_command, feeds)
        assert len(self._retractions(lines)) == 1 and len(self._goals(lines)) == 2  # one retraction, from the misses

    def test_two_goals_gone_at_once_while_another_goal_is_still_there_give_two_retractions(self, nhl_command):
        a, b = self._goal(1, away=1), self._goal(2, home=1, away=1, team=self.HOME, scorer=2, time_in_period="08:00")
        keep = self._goal(3, home=1, away=2, scorer=3, time_in_period="12:00")
        lines = self._run(nhl_command, [self._pbp(a, b, keep)] + [self._quiet(keep)] * self.NO_REASON_MISSES)
        assert len(self._retractions(lines)) == 2

    # -- a broken feed is not a run of disallowed goals ---------------------------------

    def test_an_empty_feed_does_not_retract_anything(self, nhl_command, capsys):
        a, b = self._goal(1, away=1), self._goal(2, home=1, away=1, team=self.HOME, scorer=2, time_in_period="08:00")
        lines = self._run(nhl_command, [self._pbp(a, b)] + [self._pbp()] * 8)
        assert self._retractions(lines) == []
        assert "the feed shows no goal for 2 announced one(s), not counting this poll as a miss" in capsys.readouterr().out

    def test_an_empty_feed_does_not_retract_a_single_goal_either(self, nhl_command):
        assert self._retractions(self._run(nhl_command, [self._pbp(self._goal())] + [self._pbp()] * 8)) == []

    def test_two_goals_vanishing_together_with_no_goal_left_are_not_retracted(self, nhl_command):
        a, b = self._goal(1, away=1), self._goal(2, home=1, away=1, team=self.HOME, scorer=2, time_in_period="08:00")
        lines = self._run(nhl_command, [self._pbp(a, b)] + [self._quiet()] * 8 + [self._pbp(a, b)])
        assert self._retractions(lines) == [] and len(self._goals(lines)) == 2  # nothing repeated when they return

    def test_polls_skipped_as_broken_do_not_reset_the_count(self, nhl_command):
        goal = self._goal()
        feeds = [self._pbp(goal)] + [self._quiet()] * 2 + [self._pbp()] * 3 + [self._quiet()] * 5
        assert len(self._retractions(self._run(nhl_command, feeds))) == 1  # 2 + 5 real misses

    def test_the_label_of_an_overtime_goal(self, nhl_command):
        goal = self._goal(period_number=4, period_type="OT", time_in_period="03:18")
        text = self._retractions(self._run(nhl_command, [self._pbp(goal)] + [self._quiet()] * self.NO_REASON_MISSES))[0]
        assert f"{RESET} 03:18 OT | P1 X" in text

    # -- the score shown ------------------------------------------------------------

    def test_the_score_is_the_running_score_of_the_last_remaining_goal(self, nhl_command):
        first = self._goal(1, home=1, away=0, team=self.HOME, scorer=2, time_in_period="03:00")
        removed = self._goal(2, home=1, away=1, scorer=1)
        later = self._goal(3, home=2, away=1, team=self.HOME, scorer=3, time_in_period="09:00")
        feeds = [self._pbp(first, removed)] + [self._quiet(first)] * self.NO_REASON_MISSES
        assert "Carolina Hurricanes 1-0 Florida Panthers" in self._retractions(self._run(nhl_command, feeds))[0]
        # a later goal is still there when the earlier one is retracted: the score shown is that goal's
        feeds = [self._pbp(first, removed, later)] + [self._pbp(first, later)] * self.NO_REASON_MISSES
        assert "Carolina Hurricanes 2-1 Florida Panthers" in self._retractions(self._run(nhl_command, feeds))[0]

    def test_without_a_running_score_the_header_score_is_used(self, nhl_command):
        goal = self._goal()
        other = self._goal(2, home=None, away=None, scorer=2, time_in_period="08:00")
        pbp = self._pbp(other)
        pbp["homeTeam"]["score"], pbp["awayTeam"]["score"] = 4, 5
        feeds = [self._pbp(goal, other)] + [pbp] * self.NO_REASON_MISSES
        assert "Carolina Hurricanes 4-5 Florida Panthers" in self._retractions(self._run(nhl_command, feeds))[0]

    # -- the explanation ----------------------------------------------------------------

    def _reason_text(self, nhl_command, *extra_plays):
        goal = self._goal(time_in_period="05:25", period_number=3)
        return self._retractions(self._run(nhl_command, [self._pbp(goal)] + [self._pbp(*extra_plays)] * self.NO_REASON_MISSES))[0]

    def test_offside_challenge_even_half_a_minute_before_the_goals_clock(self, nhl_command):
        # real case: the stoppage sat at 04:54, the goal at 05:25
        text = self._reason_text(nhl_command, stoppage_play("chlg-vis-off-side", "04:54", 3))
        assert text.endswith("was disallowed (offside challenge)")

    def test_goaltender_interference_challenge_just_after_the_goals_clock(self, nhl_command):
        text = self._reason_text(nhl_command, stoppage_play("chlg-hm-goal-interference", "05:27", 3))
        assert text.endswith("(goaltender interference challenge)")

    def test_an_unknown_challenge_reason_is_just_a_challenge(self, nhl_command):
        text = self._reason_text(nhl_command, stoppage_play("chlg-hm-something-new", "05:25", 3))
        assert text.endswith("(challenge)")

    def test_a_stoppage_that_is_not_a_challenge_explains_nothing(self, nhl_command):
        assert not self._reason_text(nhl_command, stoppage_play("icing", "05:25", 3)).endswith(")")

    def test_a_challenge_too_far_from_the_goal_or_in_another_period_explains_nothing(self, nhl_command):
        assert not self._reason_text(nhl_command, stoppage_play("chlg-hm-off-side", "03:00", 3)).endswith(")")
        assert not self._reason_text(nhl_command, stoppage_play("chlg-hm-off-side", "05:00", 2)).endswith(")")
        assert not self._reason_text(nhl_command, stoppage_play("chlg-hm-off-side", "05:40", 3)).endswith(")")

    def test_a_failed_challenge_is_not_the_reason(self, nhl_command):
        # a failed challenge costs the challenging team a bench penalty and the goal stands
        text = self._reason_text(nhl_command, stoppage_play("chlg-vis-off-side", "05:25", 3),
                                 penalty_play("delaying-game-unsuccessful-challenge", "05:25", 3))
        assert not text.endswith(")")

    def test_the_nearest_challenge_wins(self, nhl_command):
        text = self._reason_text(nhl_command, stoppage_play("chlg-hm-goal-interference", "04:40", 3),
                                 stoppage_play("chlg-hm-off-side", "05:20", 3))
        assert text.endswith("(offside challenge)")

    def test_a_challenge_recorded_only_in_the_secondary_reason_is_the_reason(self, nhl_command):
        # real case (2026-10-15): the stoppage 3 s before the goal's clock, the generic referee reason in "reason"
        # and the challenge code only in "secondaryReason"
        text = self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:22", 3, secondary="chlg-vis-off-side"))
        assert text.endswith("was disallowed (offside challenge)")

    def test_the_secondary_field_gives_the_kind_of_challenge_too(self, nhl_command):
        assert self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:25", 3,
                                                            secondary="chlg-hm-goal-interference")).endswith("(goaltender interference challenge)")
        assert self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:25", 3,
                                                            secondary="chlg-hm-something-new")).endswith("(challenge)")

    def test_a_challenge_code_in_the_main_field_wins_over_another_secondary_reason(self, nhl_command):
        text = self._reason_text(nhl_command, stoppage_play("chlg-hm-off-side", "05:25", 3, secondary="tv-timeout"))
        assert text.endswith("(offside challenge)")

    def test_with_a_challenge_code_in_both_fields_the_main_one_decides(self, nhl_command):
        text = self._reason_text(nhl_command, stoppage_play("chlg-hm-off-side", "05:25", 3, secondary="chlg-hm-goal-interference"))
        assert text.endswith("(offside challenge)")

    def test_a_failed_challenge_in_the_secondary_field_is_not_the_reason(self, nhl_command):
        text = self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:25", 3, secondary="chlg-vis-off-side"),
                                 penalty_play("delaying-game-unsuccessful-challenge", "05:25", 3))
        assert not text.endswith(")")

    def test_the_nearest_of_a_secondary_field_challenge_and_a_video_review_wins(self, nhl_command):
        assert self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:24", 3, secondary="chlg-vis-off-side"),
                                 review_play("05:00", 3)).endswith("(offside challenge)")
        assert self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:00", 3, secondary="chlg-vis-off-side"),
                                 review_play("05:24", 3)).endswith("(video review)")

    @pytest.mark.parametrize("secondary", ["tv-timeout", "", None, "puck-in-benches"])
    def test_other_secondary_reasons_explain_nothing(self, nhl_command, secondary):
        assert not self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:25", 3, secondary=secondary)).endswith(")")

    def test_a_video_review_just_after_the_goals_clock_is_the_reason(self, nhl_command):
        # real case (2026-10-14): the goal at 09:27, a referee stoppage with the secondary reason video-review at
        # 09:29, other stoppages around it, and no challenge entry
        text = self._reason_text(nhl_command, stoppage_play("goalie-stopped-after-sog", "04:10", 3), review_play("05:27", 3),
                                 stoppage_play("icing", "06:20", 3))
        assert text.endswith("was disallowed (video review)")

    def test_a_video_review_before_the_goals_clock_counts_too(self, nhl_command):
        assert self._reason_text(nhl_command, review_play("05:00", 3)).endswith("(video review)")

    def test_a_video_review_too_far_from_the_goal_or_in_another_period_explains_nothing(self, nhl_command):
        assert not self._reason_text(nhl_command, review_play("03:00", 3)).endswith(")")
        assert not self._reason_text(nhl_command, review_play("05:00", 2)).endswith(")")
        assert not self._reason_text(nhl_command, review_play("05:40", 3)).endswith(")")

    def test_a_plain_referee_stoppage_explains_nothing(self, nhl_command):
        # the 2026-10-13 case: the same stoppage reason, but no video-review secondary reason
        assert not self._reason_text(nhl_command, stoppage_play("referee-or-linesman", "05:27", 3)).endswith(")")

    def test_the_nearest_of_a_challenge_and_a_video_review_wins(self, nhl_command):
        assert self._reason_text(nhl_command, stoppage_play("chlg-hm-off-side", "05:00", 3),
                                 review_play("05:24", 3)).endswith("(video review)")
        assert self._reason_text(nhl_command, review_play("05:00", 3),
                                 stoppage_play("chlg-hm-off-side", "05:24", 3)).endswith("(offside challenge)")

    def test_a_failed_challenges_penalty_does_not_hide_a_video_review(self, nhl_command):
        before = self._reason_text(nhl_command, stoppage_play("chlg-vis-off-side", "05:10", 3),
                                   penalty_play("delaying-game-unsuccessful-challenge", "05:10", 3), review_play("05:26", 3))
        after = self._reason_text(nhl_command, review_play("05:26", 3),
                                  penalty_play("delaying-game-unsuccessful-challenge", "05:27", 3))
        assert before.endswith("(video review)") and after.endswith("(video review)")

    def test_the_failed_challenge_alone_still_explains_nothing(self, nhl_command):
        assert not self._reason_text(nhl_command, stoppage_play("chlg-vis-off-side", "05:25", 3),
                                     penalty_play("delaying-game-unsuccessful-challenge", "05:25", 3)).endswith(")")

    # -- waiting for the explanation (#64) ------------------------------------------------

    def _polls_until_retracted(self, nhl_command, feeds):
        """The 1-based number of the missed poll that posted the NO GOAL: line, or None."""
        goal = self._goal(time_in_period="05:25", period_number=3)
        for n in range(1, len(feeds) + 1):
            nhl_command._channels.clear()
            if self._retractions(self._run(nhl_command, [self._pbp(goal)] + feeds[:n])):
                return n
        return None

    def test_a_reason_already_in_the_feed_is_not_waited_for(self, nhl_command):
        challenge = self._pbp(stoppage_play("chlg-vis-off-side", "05:20", 3))
        assert self._polls_until_retracted(nhl_command, [challenge] * 8) == 4

    def test_with_no_reason_the_retraction_waits_three_more_polls_and_goes_out_without_one(self, nhl_command, capsys):
        assert self._polls_until_retracted(nhl_command, [self._quiet()] * 8) == 7
        capsys.readouterr()
        lines = self._run(nhl_command, [self._pbp(self._goal())] + [self._quiet()] * 8)
        assert self._retractions(lines)[0].endswith("was disallowed")
        out = capsys.readouterr().out
        assert out.count("is gone, no reason in the feed yet, waiting up to 3 more poll(s)") == 1
        assert "goal 05:25 3rd by P1 X is gone" in out

    def test_a_challenge_that_reaches_the_feed_during_the_wait_is_the_reason(self, nhl_command):
        # real case (2026-10-22): two offside challenges entered the feed after their goals had left it
        challenge = self._pbp(stoppage_play("chlg-hm-off-side", "05:20", 3))
        feeds = [self._quiet()] * 5 + [challenge] * 3
        assert self._polls_until_retracted(nhl_command, feeds) == 6
        nhl_command._channels.clear()
        lines = self._run(nhl_command, [self._pbp(self._goal())] + feeds)
        assert len(self._retractions(lines)) == 1
        assert self._retractions(lines)[0].endswith("was disallowed (offside challenge)")

    def test_a_goal_back_during_the_wait_is_neither_retracted_nor_announced_again(self, nhl_command):
        goal = self._goal()
        lines = self._run(nhl_command, [self._pbp(goal)] + [self._quiet()] * 5 + [self._pbp(goal)] * 2)
        assert self._retractions(lines) == [] and len(self._goals(lines)) == 1

    def test_a_goal_with_an_unreadable_clock_gets_no_explanation(self, nhl_command):
        goal = self._goal(time_in_period="")
        text = self._retractions(self._run(nhl_command, [self._pbp(goal)] + [self._pbp(
            stoppage_play("chlg-hm-off-side", "05:25", 3))] * self.NO_REASON_MISSES))[0]
        assert not text.endswith(")")

    # -- what is kept for the corrections that build on this -------------------------------

    def test_the_posted_scorer_assists_and_label_are_stored_with_the_goal(self, nhl_command):
        goal = self._goal(scorer=1, assist1=2, assist2=3)
        self._run(nhl_command, [self._pbp(goal)])
        record = nhl_command._channels["#nhl.fi"]["games"][1]["announced"][("score", self.AWAY, 0, 1)]
        assert record["posted"] == {"team": "Florida Panthers", "scorer": 1, "scorer_name": "P1 X",
                                    "assists": [2, 3], "period": 3, "clock": "05:25", "label": "05:25 3rd"}
        assert record["ids"] == [1] and record["missing"] == 0 and record["retracted"] is False


class TestJournalLinesForIgnoredRepeats:
    """A line in the bot's log whenever a repeated goal is ignored, so the server journal shows the fix acting."""

    def _pbp(self, *plays):
        return make_pbp(game_id=77, home_id=10, away_id=20, plays=list(plays))

    def _goal(self, event_id, home=0, away=1, **kw):
        return goal_play(event_id=event_id, event_owner_team_id=20, scoring_player_id=1, home_score=home, away_score=away, **kw)

    def test_a_goal_that_comes_back_after_missed_polls_is_logged(self, nhl_command, capsys):
        first = nhl_command._resolve_goals(self._pbp(self._goal(1)), {})[2]
        quiet = self._pbp({"typeDescKey": "faceoff", "eventId": 900, "periodDescriptor": {"number": 1, "periodType": "REG"},
                           "timeInPeriod": "01:00", "details": {}})
        for _ in range(2):
            _, _, first = nhl_command._resolve_goals(quiet, first)
        capsys.readouterr()
        nhl_command._resolve_goals(self._pbp(self._goal(1)), first)
        assert "NHL: game 77: goal (team 20, 0-1) is back after 2 missed poll(s), not announced again" in capsys.readouterr().out

    def test_a_second_play_for_an_announced_goal_is_logged(self, nhl_command, capsys):
        record = nhl_command._resolve_goals(self._pbp(self._goal(279)), {})[2]
        capsys.readouterr()
        nhl_command._resolve_goals(self._pbp(self._goal(278), self._goal(279)), record)
        assert "NHL: game 77: goal (team 20, 0-1) listed again as event [278], not announced again" in capsys.readouterr().out

    def test_a_renumbered_goal_is_logged(self, nhl_command, capsys):
        record = nhl_command._resolve_goals(self._pbp(self._goal(7, away=3)), {})[2]
        capsys.readouterr()
        nhl_command._resolve_goals(self._pbp(self._goal(7, away=2)), record)
        assert "is now (team 20, 0-2), not announced again" in capsys.readouterr().out

    def test_ordinary_polls_and_seeding_log_nothing(self, nhl_command, capsys):
        goal = self._goal(1)
        record = nhl_command._resolve_goals(self._pbp(goal), {}, seed=True)[2]
        nhl_command._resolve_goals(self._pbp(goal), record)
        nhl_command._resolve_goals(self._pbp(goal, self._goal(2, away=2)), record)
        assert capsys.readouterr().out == ""

    def test_seeding_a_feed_with_a_doubly_listed_goal_logs_nothing(self, nhl_command, capsys):
        nhl_command._resolve_goals(self._pbp(self._goal(278), self._goal(279)), {}, seed=True)
        assert capsys.readouterr().out == ""

    def test_the_key_text_of_a_shootout_goal(self, nhl_command):
        assert nhl_command._key_text(("id", 1253)) == "(id, 1253)"


class TestRenumberedGoals:
    """Issue #25: a disallowed goal renumbers the same team's later goals into
    its place. The later goal is not announced again, and it is the goal that
    is gone that gets retracted."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _quiet, _goal, _run = TestRetraction._pbp, TestRetraction._quiet, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals

    def _scenario(self):
        first = self._goal(1, team=self.HOME, home=1, away=0, scorer=1, time_in_period="04:00")
        second = self._goal(2, team=self.HOME, home=2, away=0, scorer=2, time_in_period="06:00")
        renumbered = self._goal(2, team=self.HOME, home=1, away=0, scorer=2, time_in_period="06:00")
        return first, second, renumbered

    def test_the_later_goal_is_not_announced_again(self, nhl_command):
        first, second, renumbered = self._scenario()
        lines = self._run(nhl_command, [self._pbp(first), self._pbp(first, second)] + [self._pbp(renumbered)] * 3)
        assert len(self._goals(lines)) == 2

    def test_the_disallowed_goal_is_retracted_and_the_valid_one_is_not(self, nhl_command):
        first, second, renumbered = self._scenario()
        lines = self._run(nhl_command, [self._pbp(first), self._pbp(first, second)] + [self._pbp(renumbered)] * 8)
        retractions = self._retractions(lines)
        assert len(retractions) == 1
        assert "04:00" in retractions[0] and "P1" in retractions[0] and "P2" not in retractions[0]

    def test_a_displaced_goal_nobody_saw_posted_is_never_retracted(self, nhl_command):
        first, second, renumbered = self._scenario()
        record = {("score", self.HOME, 1, 0): seeded(1)}
        lines = self._run(nhl_command, [self._pbp(first, second)] + [self._pbp(renumbered)] * 8, seeded_record=record)
        assert len(self._goals(lines)) == 1 and self._retractions(lines) == []


class TestSecondListingAtAnotherScore:
    """Issue #92 (2026-11-21, Detroit - Islanders): the feed listed an announced goal a second time, under a new
    event id at the next running score (1-3 next to the real 1-2), then dropped the first entry and moved the
    second down to 1-2. The bot announced the 1-3 copy and then retracted the goal, which stood."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals

    def _night(self):
        earlier = [self._goal(181, team=self.HOME, home=1, away=0, scorer=3, period_number=1, time_in_period="08:39"),
                   self._goal(632, team=self.AWAY, home=1, away=1, scorer=4, period_number=2, time_in_period="09:10")]
        first = self._goal(870, home=1, away=2, scorer=1, assist1=5, assist2=6, time_in_period="03:26")
        copy = self._goal(880, home=1, away=3, scorer=1, time_in_period="03:26")
        moved = self._goal(880, home=1, away=2, scorer=1, assist1=5, assist2=6, time_in_period="03:26")
        return earlier, first, copy, moved

    def test_the_night_as_it_happened_gives_one_line_and_no_retraction(self, nhl_command):
        earlier, first, copy, moved = self._night()
        feeds = ([self._pbp(*earlier, first), self._pbp(*earlier, first, copy)] + [self._pbp(*earlier, copy)] * 3
                 + [self._pbp(*earlier, moved)] * 8)
        lines = self._run(nhl_command, feeds)
        assert len(self._goals(lines)) == 3 and self._retractions(lines) == []
        assert not any("1-3" in line for line in lines)

    def test_the_copy_listed_before_the_first_entry_is_held_the_same(self, nhl_command):
        earlier, first, copy, moved = self._night()
        feeds = [self._pbp(*earlier, first), self._pbp(*earlier, copy, first)] + [self._pbp(*earlier, moved)] * 8
        lines = self._run(nhl_command, feeds)
        assert len(self._goals(lines)) == 3 and self._retractions(lines) == []

    def test_a_copy_that_goes_straight_to_the_real_score_is_the_same_goal(self, nhl_command):
        earlier, first, copy, moved = self._night()
        feeds = [self._pbp(*earlier, first), self._pbp(*earlier, first, copy)] + [self._pbp(*earlier, moved)] * 8
        lines = self._run(nhl_command, feeds)
        assert len(self._goals(lines)) == 3 and self._retractions(lines) == []

    def test_a_copy_a_second_off_on_the_clock_is_still_the_same_goal(self, nhl_command):
        earlier, first, _, moved = self._night()
        copy = self._goal(880, home=1, away=3, scorer=1, time_in_period="03:25")
        feeds = [self._pbp(*earlier, first), self._pbp(*earlier, first, copy)] + [self._pbp(*earlier, moved)] * 8
        lines = self._run(nhl_command, feeds)
        assert len(self._goals(lines)) == 3 and self._retractions(lines) == []

    def test_a_real_second_goal_by_the_same_player_in_the_period_is_announced(self, nhl_command):
        earlier, first, _, _ = self._night()
        second = self._goal(900, home=1, away=3, scorer=1, time_in_period="11:02")
        lines = self._run(nhl_command, [self._pbp(*earlier, first), self._pbp(*earlier, first, second)])
        assert len(self._goals(lines)) == 4 and "1-3" in self._goals(lines)[-1]

    def test_a_goal_by_another_player_at_the_next_score_is_announced(self, nhl_command):
        earlier, first, _, _ = self._night()
        other = self._goal(890, home=1, away=3, scorer=2, time_in_period="03:26")
        lines = self._run(nhl_command, [self._pbp(*earlier, first), self._pbp(*earlier, first, other)])
        assert len(self._goals(lines)) == 4

    def test_a_disallowed_goal_with_no_copy_is_still_retracted(self, nhl_command):
        earlier, first, _, _ = self._night()
        lines = self._run(nhl_command, [self._pbp(*earlier, first)] + [self._pbp(*earlier)] * 8)
        assert len(self._retractions(lines)) == 1

    def test_both_steps_are_journaled(self, nhl_command, capsys):
        earlier, first, copy, moved = self._night()
        self._run(nhl_command, [self._pbp(*earlier, first), self._pbp(*earlier, first, copy),
                                self._pbp(*earlier, copy), self._pbp(*earlier, moved)])
        out = capsys.readouterr().out
        assert ("NHL: game 1: goal (team 20, 1-3) as event [880] has the scorer, period and clock of goal "
                "(team 20, 1-2), which is still listed, not announcing it") in out
        assert ("NHL: game 1: goal (team 20, 1-2) is now (team 20, 1-3) as event [880], same scorer, period and "
                "clock, not announced again") in out


class TestGoalListedBeforeKnownGoals:
    """Issue #95 (2026-11-25, Detroit - Vancouver): one goal was listed twice at 2-0 (04:02 and 04:05, two
    scorers) and announced once; the 04:05 entry moved to 3-0 and took the record along; the 04:02 entry left;
    then a third entry for the same goal appeared at 2-0 (03:39, a third scorer) for about 100 s. It went out as
    a GOAL and then a NO GOAL, though nothing was disallowed."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals

    def _entries(self):
        g = lambda event_id, home, scorer, clock: self._goal(event_id, team=self.HOME, home=home, away=0,  # noqa: E731
                                                            scorer=scorer, period_number=1, time_in_period=clock)
        first = g(66, 1, 1, "01:16")
        return first, g(99, 2, 2, "04:02"), (lambda home: g(100, home, 3, "04:05")), g(101, 2, 4, "03:39")

    def _night(self):
        first, kasper, finnie, rasmussen = self._entries()
        return ([self._pbp(first, kasper, finnie(2)), self._pbp(first, kasper, finnie(3)), self._pbp(first, finnie(3))]
                + [self._pbp(first, rasmussen, finnie(3))] * 4 + [self._pbp(first, finnie(2))] * 10)

    def test_the_night_as_it_happened_gives_no_extra_line_and_no_retraction(self, nhl_command):
        lines = self._run(nhl_command, self._night())
        assert len(self._goals(lines)) == 2 and self._retractions(lines) == []
        assert "03:39" not in " ".join(lines)

    def test_a_real_goal_entered_late_is_announced_after_the_hold(self, nhl_command):
        # one poll at the announced goal's score (#68), then the hold
        first, _, finnie, rasmussen = self._entries()
        hold = nhl_command.INSERTED_GOAL_HOLD_POLLS
        feeds = [self._pbp(first, finnie(2))] + [self._pbp(first, rasmussen, finnie(3))] * (hold + 2)
        assert len(self._goals(self._run(nhl_command, feeds[:-1]))) == 2
        lines = self._run(nhl_command, feeds)
        assert len(self._goals(lines)) == 3 and "03:39" in self._goals(lines)[-1] and self._retractions(lines) == []

    def test_a_goal_after_every_known_goal_is_announced_at_once(self, nhl_command):
        first, _, finnie, _ = self._entries()
        later = self._goal(102, team=self.AWAY, home=2, away=1, scorer=5, period_number=1, time_in_period="04:30")
        lines = self._run(nhl_command, [self._pbp(first, finnie(2)), self._pbp(first, finnie(2), later)])
        assert len(self._goals(lines)) == 3

    def test_goals_already_in_the_feed_at_tracking_start_are_not_held(self, nhl_command):
        first, _, finnie, rasmussen = self._entries()
        record = nhl_command._resolve_goals(self._pbp(first, rasmussen, finnie(3)), {}, seed=True)[2]
        assert not any(key[0] == "held" for key in record) and len(record) == 3

    def test_a_goal_that_reaches_a_known_ones_moment_is_not_held(self, nhl_command):
        # the same goal re-listed with its clock a second earlier is handled before the hold (#60)
        first, _, finnie, _ = self._entries()
        rekeyed = self._goal(103, team=self.HOME, home=2, away=0, scorer=3, period_number=1, time_in_period="04:04")
        lines = self._run(nhl_command, [self._pbp(first, finnie(2)), self._pbp(first, rekeyed)] + [self._pbp(first, rekeyed)] * 8)
        assert len(self._goals(lines)) == 2 and self._retractions(lines) == []

    def test_the_hold_and_its_end_are_journaled(self, nhl_command, capsys):
        self._run(nhl_command, self._night())
        out = capsys.readouterr().out
        assert ("NHL: game 1: goal (team 10, 2-0) as event [101] is listed before a goal already known, holding it "
                "up to 6 poll(s)") in out
        assert "NHL: game 1: held goal event 101 left the feed after 4 poll(s), never announced" in out

    def test_an_announcement_after_the_hold_is_journaled(self, nhl_command, capsys):
        first, _, finnie, rasmussen = self._entries()
        feeds = [self._pbp(first, finnie(2))] + [self._pbp(first, rasmussen, finnie(3))] * 8
        self._run(nhl_command, feeds)
        assert ("NHL: game 1: goal (team 10, 2-0) as event [101] is still listed after 6 poll(s) on hold, "
                "announcing it") in capsys.readouterr().out


class TestEntryToAnnounce:
    """Issue #99 (2026-11-27, Columbus - Detroit): one goal was listed twice at 0-2 in the poll that first saw it,
    Johansson 04:18 and DeBrincat 04:36. The first listed (04:18) was announced; the feed removed it 40 s later
    and the official scorer is DeBrincat. In all four doubly listed goals the probes saw, the entry with the
    earlier clock was the one removed."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals

    def _entries(self):
        first = self._goal(301, team=self.AWAY, home=0, away=1, scorer=1, period_number=1, time_in_period="11:51")
        johansson = self._goal(798, team=self.AWAY, home=0, away=2, scorer=2, period_number=3, time_in_period="04:18")
        debrincat = lambda away: self._goal(800, team=self.AWAY, home=0, away=away, scorer=3,  # noqa: E731
                                            period_number=3, time_in_period="04:36")
        return first, johansson, debrincat

    def _night(self):
        """The feeds as the bot saw them: both entries new in one poll, then event 800 briefly at 0-3 while 798
        was still at 0-2, then 800 alone at 0-2."""
        first, johansson, debrincat = self._entries()
        return ([self._pbp(first), self._pbp(first, johansson, debrincat(2)), self._pbp(first, johansson, debrincat(3))]
                + [self._pbp(first, debrincat(2))] * 10)

    def test_the_night_as_it_happened_names_the_entry_that_stayed(self, nhl_command):
        lines = self._run(nhl_command, self._night())
        goals = self._goals(lines)
        assert len(goals) == 2 and self._retractions(lines) == []
        assert "04:36 3rd" in goals[1] and "P3 X" in goals[1] and "P2 X" not in goals[1]

    def test_the_order_the_feed_lists_them_in_does_not_matter(self, nhl_command):
        first, johansson, debrincat = self._entries()
        lines = self._run(nhl_command, [self._pbp(first), self._pbp(first, debrincat(2), johansson)])
        assert len(self._goals(lines)) == 2 and "P3 X" in self._goals(lines)[1]

    def test_what_was_posted_is_the_entry_announced(self, nhl_command):
        first, johansson, debrincat = self._entries()
        record = nhl_command._resolve_goals(self._pbp(first, johansson, debrincat(2)), {})[2]
        posted = record[("score", self.AWAY, 0, 2)]
        assert posted["posted"]["scorer"] == 3 and posted["posted"]["clock"] == "04:36"
        assert posted["ids"] == [798, 800]

    # -- the rule on its own ------------------------------------------------

    def test_the_latest_period_and_clock_wins(self, nhl_command):
        a = goal_play(event_id=1, period_number=2, time_in_period="18:00")
        b = goal_play(event_id=2, period_number=3, time_in_period="01:00")
        c = goal_play(event_id=3, period_number=3, time_in_period="00:59")
        assert nhl_command._entry_to_announce([a, b, c]) is b

    def test_a_tie_keeps_the_first_listed(self, nhl_command):
        a, b = goal_play(event_id=1, time_in_period="04:31"), goal_play(event_id=2, time_in_period="04:31")
        assert nhl_command._entry_to_announce([a, b]) is a

    def test_an_entry_without_a_clock_is_not_chosen_over_one_with(self, nhl_command):
        a, b = goal_play(event_id=1, time_in_period=None), goal_play(event_id=2, time_in_period="04:31")
        assert nhl_command._entry_to_announce([a, b]) is b

    def test_with_no_clock_at_all_the_first_listed(self, nhl_command):
        a, b = goal_play(event_id=1, time_in_period=None), goal_play(event_id=2, time_in_period="")
        assert nhl_command._entry_to_announce([a, b]) is a


class TestScorerChangedAfterARenumber:
    """Issue #112 (2026-12-02, Pittsburgh at St. Louis): a power-play goal went out as Broberg at 2-2, 04:47. One
    poll later the feed listed a new St. Louis entry before it, not yet a goal the bot counts (no scorer), and
    moved Broberg's entry to 3-2; the poll after, the new entry was Neighbours at 2-2 (Broberg assisting) and
    Broberg's entry was gone. The channel got GOAL Broberg, GOAL Neighbours, then NO GOAL Broberg "disallowed",
    though the goal stood with its scorer changed. No probe ran that night: the scorer-less entry is inferred
    from the journal (a renumber with no `also listed` line)."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals
    POLLS_UNTIL_RETRACTED = TestRetraction.NO_REASON_MISSES + 1

    def _entries(self):
        earlier = [self._goal(101, team=self.HOME, home=1, away=0, scorer=1, period_number=1, time_in_period="13:36"),
                   self._goal(102, team=self.AWAY, home=1, away=1, scorer=2, period_number=1, time_in_period="18:20"),
                   self._goal(103, team=self.AWAY, home=1, away=2, scorer=3, period_number=2, time_in_period="01:22")]
        broberg = lambda home: self._goal(530, team=self.HOME, home=home, away=2, scorer=4,  # noqa: E731
                                          period_number=2, time_in_period="04:47")
        new_entry = lambda scorer, clock: self._goal(535, team=self.HOME, home=2, away=2, scorer=scorer,  # noqa: E731
                                                     assist1=4 if scorer else None, period_number=2,
                                                     time_in_period=clock)
        return earlier, broberg, new_entry

    def _night(self):
        """The feeds at the bot's polls: Broberg alone; the scorer-less entry listed before him and his entry at
        3-2; then Neighbours alone at 2-2, first at 04:38 and later at the official 04:47."""
        earlier, broberg, new_entry = self._entries()
        return ([self._pbp(*earlier), self._pbp(*earlier, broberg(2)),
                 self._pbp(*earlier, new_entry(None, "04:38"), broberg(3))]
                + [self._pbp(*earlier, new_entry(5, "04:38"))] * 3
                + [self._pbp(*earlier, new_entry(5, "04:47"))] * self.POLLS_UNTIL_RETRACTED)

    def test_the_night_as_it_happened_retracts_nothing(self, nhl_command):
        lines = self._run(nhl_command, self._night())
        goals = self._goals(lines)
        assert self._retractions(lines) == []
        assert len(goals) == 5 and "P5 X" in goals[-1] and "2-2" in goals[-1]

    def test_with_neighbours_already_scored_in_the_middle_poll_nothing_is_retracted(self, nhl_command):
        # the other alignment: the new entry already had its scorer when Broberg's entry sat at 3-2
        earlier, broberg, new_entry = self._entries()
        feeds = ([self._pbp(*earlier, broberg(2)), self._pbp(*earlier, new_entry(5, "04:38"), broberg(3))]
                 + [self._pbp(*earlier, new_entry(5, "04:38"))] * self.POLLS_UNTIL_RETRACTED)
        lines = self._run(nhl_command, feeds)
        assert self._retractions(lines) == [] and "P5 X" in self._goals(lines)[-1]

    def test_a_goal_that_moves_up_and_is_then_disallowed_is_still_retracted(self, nhl_command):
        # the renumber alone proves nothing: with no new goal at the score it left, it is a disallowed goal
        earlier, broberg, new_entry = self._entries()
        feeds = ([self._pbp(*earlier, broberg(2)), self._pbp(*earlier, new_entry(None, "04:38"), broberg(3))]
                 + [self._pbp(*earlier)] * self.POLLS_UNTIL_RETRACTED)
        assert len(self._retractions(self._run(nhl_command, feeds))) == 1

    def test_a_challenge_near_the_goal_that_left_still_retracts_it(self, nhl_command):
        # a goal taken off by a challenge is disallowed even when a new goal reaches the score it left
        earlier, broberg, new_entry = self._entries()
        challenge = stoppage_play("chlg-vis-goal-interference", "04:50", 2)
        feeds = ([self._pbp(*earlier, broberg(2)), self._pbp(*earlier, new_entry(None, "04:38"), broberg(3))]
                 + [self._pbp(*earlier, new_entry(5, "04:38"), challenge)] * self.POLLS_UNTIL_RETRACTED)
        assert len(self._retractions(self._run(nhl_command, feeds))) == 1

    def test_the_replacement_is_journaled(self, nhl_command, capsys):
        self._run(nhl_command, self._night())
        assert ("NHL: game 1: goal (team 10, 2-2) as event [535] replaces goal 04:47 2nd by P4 X, which moved to "
                "(team 10, 3-2) and left the feed, not retracting it") in capsys.readouterr().out

    # -- the rule on its own ------------------------------------------------

    def _moved_record(self, nhl_command):
        earlier, broberg, new_entry = self._entries()
        record = nhl_command._resolve_goals(self._pbp(*earlier, broberg(2)), {})[2]
        return nhl_command._resolve_goals(self._pbp(*earlier, new_entry(None, "04:38"), broberg(3)), record)[2]

    def test_a_goal_moved_away_and_gone_is_replaced(self, nhl_command):
        record = self._moved_record(nhl_command)
        pbp = self._pbp(*self._entries()[0])
        assert nhl_command._replaced_after_move(pbp, record, ("score", self.HOME, 2, 2), {101, 102, 103}) == \
            ("score", self.HOME, 3, 2)

    def test_a_goal_moved_away_and_still_listed_is_not_replaced(self, nhl_command):
        record = self._moved_record(nhl_command)
        pbp = self._pbp(*self._entries()[0])
        assert nhl_command._replaced_after_move(pbp, record, ("score", self.HOME, 2, 2), {101, 102, 103, 530}) is None

    def test_a_new_goal_at_another_score_replaces_nothing(self, nhl_command):
        record = self._moved_record(nhl_command)
        pbp = self._pbp(*self._entries()[0])
        assert nhl_command._replaced_after_move(pbp, record, ("score", self.HOME, 4, 2), {101, 102, 103}) is None


class TestScorerChangedWhileAnotherGoalWasAway:
    """Issue #112, second variant (2026-12-10, Anaheim at Montréal): Carlsson's 3-3 goal at 13:58 of the 3rd was
    listed for one poll; the feed then took Montréal's 3-2 goal out for about 100 s and listed the same Anaheim goal
    as Gauthier under a new event id, at 2-3 because the Montréal goal was missing. The channel got GOAL Carlsson
    3-3, GOAL Gauthier 2-3, then NO GOAL Carlsson "disallowed", though the goal stood with its scorer changed
    (official: Gauthier, 3-3, 14:07). Montréal's goal came back under a new id and Gauthier's entry moved to 3-3."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals
    SLAFKOVSKY, CARLSSON, GAUTHIER = 4, 5, 6

    def _earlier(self):
        return [self._goal(285, team=self.AWAY, home=0, away=1, scorer=1, period_number=1, time_in_period="08:35"),
                self._goal(370, team=self.HOME, home=1, away=1, scorer=2, period_number=1, time_in_period="14:30"),
                self._goal(675, team=self.HOME, home=2, away=1, scorer=3, period_number=2, time_in_period="12:46"),
                self._goal(809, team=self.AWAY, home=2, away=2, scorer=7, period_number=3, time_in_period="02:51")]

    def _slafkovsky(self, event_id=200):
        return self._goal(event_id, team=self.HOME, home=3, away=2, scorer=self.SLAFKOVSKY, time_in_period="13:43")

    def _carlsson(self):
        return self._goal(201, team=self.AWAY, home=3, away=3, scorer=self.CARLSSON, time_in_period="13:58")

    def _gauthier(self, home, clock):
        return self._goal(206, team=self.AWAY, home=home, away=3, scorer=self.GAUTHIER, assist1=8,
                          time_in_period=clock)

    def _night(self, clocks=("13:58", "14:08", "14:06", "14:07"), extra=()):
        """The feeds at the bot's ten polls from 02:24:16 UTC, every 30 s (the journal's timestamps and the
        retraction count fix the alignment): Carlsson seen at one poll only, the probe at 20 s never saw him.
        `clocks` are Gauthier's entry's clocks as the feed moved it, `extra` plays listed from his first poll."""
        e = self._earlier()
        first, second, third, last = clocks
        return [self._pbp(*e),
                self._pbp(*e, self._slafkovsky()), self._pbp(*e, self._slafkovsky()),
                self._pbp(*e, self._slafkovsky(), self._carlsson()),
                self._pbp(*e, self._slafkovsky()),
                self._pbp(*e, self._gauthier(2, first), *extra), self._pbp(*e, self._gauthier(2, second), *extra),
                self._pbp(*e, self._gauthier(2, third), *extra),
                self._pbp(*e, self._slafkovsky(207), self._gauthier(2, last), *extra),
                self._pbp(*e, self._slafkovsky(207), self._gauthier(2, last), *extra)] + \
            [self._pbp(*e, self._slafkovsky(207), self._gauthier(3, last), *extra)] * TestRetraction.NO_REASON_MISSES

    def test_the_night_as_it_happened_retracts_nothing(self, nhl_command):
        lines = self._run(nhl_command, self._night())
        goals = self._goals(lines)
        assert self._retractions(lines) == []
        assert len(goals) == 7 and f"P{self.GAUTHIER} X" in goals[-1]

    def test_a_goal_gone_with_no_goal_of_its_team_near_it_is_still_retracted(self, nhl_command):
        # Gauthier's entry 30 s of game clock after Carlsson's: a different goal, so Carlsson's was disallowed
        lines = self._run(nhl_command, self._night(clocks=("14:28",) * 4))
        assert len(self._retractions(lines)) == 1 and "P5 X" in self._retractions(lines)[0]

    def test_a_challenge_near_the_goal_that_left_still_retracts_it(self, nhl_command):
        challenge = stoppage_play("chlg-hm-off-side", "13:58", 3)
        lines = self._run(nhl_command, self._night(extra=(challenge,)))
        assert len(self._retractions(lines)) == 1 and "P5 X" in self._retractions(lines)[0]

    def test_the_replacement_is_journaled(self, nhl_command, capsys):
        self._run(nhl_command, self._night())
        assert ("NHL: game 1: goal (team 20, 2-3) as event [206] replaces goal 13:58 3rd by P5 X, which left the "
                "feed, same team and period, not retracting it") in capsys.readouterr().out

    # -- the rule on its own ------------------------------------------------

    def _record_after_carlsson_left(self, nhl_command):
        e = self._earlier()
        record = nhl_command._resolve_goals(self._pbp(*e, self._slafkovsky(), self._carlsson()), {})[2]
        return nhl_command._resolve_goals(self._pbp(*e, self._slafkovsky()), record)[2]

    def test_a_gone_goal_of_the_team_near_the_new_one_is_replaced(self, nhl_command):
        record = self._record_after_carlsson_left(nhl_command)
        pbp = self._pbp(*self._earlier())
        assert nhl_command._replaced_nearby(pbp, record, ("score", self.AWAY, 2, 3), self._gauthier(2, "14:08"),
                                            {285, 370, 675, 809}) == ("score", self.AWAY, 3, 3)

    def test_a_goal_still_listed_is_not_replaced(self, nhl_command):
        record = self._record_after_carlsson_left(nhl_command)
        pbp = self._pbp(*self._earlier())
        assert nhl_command._replaced_nearby(pbp, record, ("score", self.AWAY, 2, 3), self._gauthier(2, "13:58"),
                                            {285, 370, 675, 809, 201}) is None

    def test_a_gone_goal_of_the_other_team_is_not_replaced(self, nhl_command):
        record = self._record_after_carlsson_left(nhl_command)
        pbp = self._pbp(*self._earlier())
        home_goal = self._goal(300, team=self.HOME, home=3, away=2, scorer=9, time_in_period="13:58")
        assert nhl_command._replaced_nearby(pbp, record, ("score", self.HOME, 3, 2), home_goal,
                                            {285, 370, 675, 809}) is None

    def test_a_gone_goal_in_another_period_is_not_replaced(self, nhl_command):
        record = self._record_after_carlsson_left(nhl_command)
        pbp = self._pbp(*self._earlier())
        overtime = self._goal(206, team=self.AWAY, home=2, away=3, scorer=self.GAUTHIER, period_number=4,
                              time_in_period="13:58")
        assert nhl_command._replaced_nearby(pbp, record, ("score", self.AWAY, 2, 3), overtime,
                                            {285, 370, 675, 809}) is None


class TestRunningScoresDisagree:
    """Issue #47 (2026-12-03, Toronto - Florida): the feed listed a Toronto goal at 11:58 of the 2nd (2-1) next to
    Florida's goal at 12:25 (1-2), whose running score leaves it out; the Toronto entry left 20-40 s later and the
    official play-by-play never had it. The channel got GOAL 2-1 and GOAL 1-2 in the same second, then NO GOAL
    "disallowed" 3.5 min later. Seen before on 2026-10-13, where the phantom appeared after the later goal had
    been announced."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals
    HOLD = NHLGoalLedgerMixin.CONTRADICTION_HOLD_POLLS

    def _entries(self):
        g = lambda event_id, team, home, away, scorer, period, clock: self._goal(  # noqa: E731
            event_id, team=team, home=home, away=away, scorer=scorer, period_number=period, time_in_period=clock)
        earlier = [g(72, self.AWAY, 0, 1, 1, 1, "01:37"), g(351, self.HOME, 1, 1, 2, 1, "17:17")]
        nylander = g(653, self.HOME, 2, 1, 3, 2, "11:58")
        jones = g(657, self.AWAY, 1, 2, 4, 2, "12:25")
        return earlier, nylander, jones

    def _night(self):
        """The feeds at the bot's polls: the first two goals; both new entries in one poll; Jones alone from the
        next poll on, long enough for the retraction that went out."""
        earlier, nylander, jones = self._entries()
        return ([self._pbp(*earlier), self._pbp(*earlier, nylander, jones)]
                + [self._pbp(*earlier, jones)] * (TestRetraction.NO_REASON_MISSES + 1))

    def test_the_night_as_it_happened_announces_only_the_real_goal(self, nhl_command):
        lines = self._run(nhl_command, self._night())
        goals = self._goals(lines)
        assert self._retractions(lines) == []
        assert len(goals) == 3 and "12:25 2nd" in goals[-1] and "11:58" not in " ".join(lines)

    def test_a_phantom_listed_for_two_polls_is_not_announced(self, nhl_command):
        earlier, nylander, jones = self._entries()
        feeds = [self._pbp(*earlier)] + [self._pbp(*earlier, nylander, jones)] * 2 + [self._pbp(*earlier, jones)] * 8
        lines = self._run(nhl_command, feeds)
        assert len(self._goals(lines)) == 3 and self._retractions(lines) == []

    def test_a_phantom_after_the_later_goal_was_announced_is_not_announced(self, nhl_command):
        # 2026-10-13: the later goal alone first, then the earlier entry that contradicts it
        earlier, nylander, jones = self._entries()
        feeds = ([self._pbp(*earlier), self._pbp(*earlier, jones), self._pbp(*earlier, nylander, jones)]
                 + [self._pbp(*earlier, jones)] * 8)
        lines = self._run(nhl_command, feeds)
        assert len(self._goals(lines)) == 3 and self._retractions(lines) == []

    def test_the_real_goal_waits_only_while_the_scores_disagree(self, nhl_command):
        earlier, nylander, jones = self._entries()
        feeds = [self._pbp(*earlier), self._pbp(*earlier, nylander, jones), self._pbp(*earlier, jones)]
        assert len(self._goals(self._run(nhl_command, feeds[:2]))) == 2
        assert len(self._goals(self._run(nhl_command, feeds))) == 3

    def test_goals_are_announced_once_the_hold_runs_out(self, nhl_command):
        # a feed whose running scores stay wrong must not silence the game
        earlier, nylander, jones = self._entries()
        feeds = [self._pbp(*earlier)] + [self._pbp(*earlier, nylander, jones)] * (self.HOLD + 1)
        assert len(self._goals(self._run(nhl_command, feeds[:-1]))) == 2
        assert len(self._goals(self._run(nhl_command, feeds))) == 4

    def test_a_new_goal_is_not_held_when_the_scores_agree(self, nhl_command):
        earlier, _, jones = self._entries()
        lines = self._run(nhl_command, [self._pbp(*earlier), self._pbp(*earlier, jones)])
        assert len(self._goals(lines)) == 3

    def test_goals_in_the_feed_at_tracking_start_are_not_held(self, nhl_command):
        earlier, nylander, jones = self._entries()
        record = nhl_command._resolve_goals(self._pbp(*earlier, nylander, jones), {}, seed=True)[2]
        assert len([key for key in record if key[0] == "score"]) == 4

    def test_the_hold_is_journaled(self, nhl_command, capsys):
        self._run(nhl_command, self._night())
        out = capsys.readouterr().out
        assert ("NHL: game 1: the feed's running scores disagree, holding goal (team 10, 2-1) as event [653] up to "
                f"{self.HOLD} poll(s)") in out
        assert "NHL: game 1: the feed's running scores agree again after 1 poll(s)" in out

    def test_the_end_of_the_hold_is_journaled(self, nhl_command, capsys):
        earlier, nylander, jones = self._entries()
        self._run(nhl_command, [self._pbp(*earlier)] + [self._pbp(*earlier, nylander, jones)] * (self.HOLD + 1))
        assert (f"NHL: game 1: the feed's running scores still disagree after {self.HOLD} poll(s), announcing goal "
                "(team 10, 2-1) as event [653]") in capsys.readouterr().out

    # -- the rule on its own ------------------------------------------------

    def test_scores_that_only_go_up_agree(self, nhl_command):
        earlier, _, jones = self._entries()
        assert nhl_command._running_scores_agree([*earlier, jones])

    def test_a_score_that_goes_down_disagrees(self, nhl_command):
        earlier, nylander, jones = self._entries()
        assert not nhl_command._running_scores_agree([*earlier, nylander, jones])

    def test_play_order_does_not_matter_only_period_and_clock(self, nhl_command):
        earlier, nylander, jones = self._entries()
        assert not nhl_command._running_scores_agree([jones, *earlier, nylander])
        assert nhl_command._running_scores_agree([jones, *earlier])

    def test_goals_without_a_clock_or_score_are_left_out(self, nhl_command):
        earlier, nylander, jones = self._entries()
        nylander["timeInPeriod"] = None
        jones_no_score = dict(jones, details=dict(jones["details"], homeScore=None))
        assert nhl_command._running_scores_agree([*earlier, nylander, jones])
        assert nhl_command._running_scores_agree([*earlier, jones_no_score, self._entries()[1]])

    def test_shootout_goals_are_left_out(self, nhl_command):
        earlier, _, _ = self._entries()
        shootout = goal_play(event_id=900, period_number=5, period_type="SO", time_in_period="00:00",
                             home_score=0, away_score=0)
        assert nhl_command._running_scores_agree([*earlier, shootout])


class TestSameScorerListedAgainAMinuteLater:
    """Issue #135 (2026-12-17/18, Boston - St. Louis): McTavish's 0-2 goal at 03:04 of the 1st was announced, and
    at the next poll the feed listed it a second time, under a new event id at 0-3 and 04:07, next to the first
    entry. A poll later neither entry was listed, then the first came back alone. The channel got GOAL 0-2, GOAL 0-3
    and NO GOAL "disallowed" for the 0-3 one; the official play-by-play has one goal, 0-2 at 04:11, no challenge."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals
    NEIGHBOURS, MCTAVISH = 2, 4

    def _neighbours(self):
        return self._goal(89, home=0, away=1, scorer=self.NEIGHBOURS, period_number=1, time_in_period="02:56")

    def _first(self, clock="03:04"):
        return self._goal(151, home=0, away=2, scorer=self.MCTAVISH, period_number=1, time_in_period=clock)

    def _copy(self):
        return self._goal(160, home=0, away=3, scorer=self.MCTAVISH, period_number=1, time_in_period="04:07")

    def _night(self):
        """The feeds at the bot's polls from 00:15:19 UTC, every 30 s. The journal fixes the alignment: the copy
        was announced at 00:16:20, the first entry was 'back after 1 missed poll' at 00:17:20, and the copy was
        'gone' at 00:18:20 and retracted at 00:19:50 with no reason, so both were missing at 00:16:50 only."""
        n = self._neighbours()
        return [self._pbp(n),
                self._pbp(n, self._first()),
                self._pbp(n, self._first(), self._copy()),
                self._pbp(n),
                self._pbp(n, self._first())] + \
            [self._pbp(n, self._first("04:11"))] * TestRetraction.NO_REASON_MISSES

    def test_the_night_as_it_happened_gives_one_line_and_no_retraction(self, nhl_command):
        lines = self._run(nhl_command, self._night())
        mctavish = [line for line in self._goals(lines) if f"P{self.MCTAVISH} X" in line]
        assert self._retractions(lines) == []
        assert len(mctavish) == 1 and "0-2" in mctavish[0]

    def test_the_held_copy_is_journaled(self, nhl_command, capsys):
        self._run(nhl_command, self._night())
        out = capsys.readouterr().out
        assert ("NHL: game 1: goal (team 20, 0-3) as event [160] has the scorer and period of goal (team 20, 0-2), "
                f"which is still listed, holding it up to {NHLGoalLedgerMixin.SAME_SCORER_HOLD_POLLS} poll(s)") in out
        assert ("NHL: game 1: goal held as a possible copy, event 160 left the feed after 1 poll(s), "
                "never announced") in out

    def _second_goal(self, clock="04:07"):
        return self._goal(160, home=0, away=3, scorer=self.MCTAVISH, period_number=1, time_in_period=clock)

    def test_a_real_second_goal_by_the_scorer_is_announced_after_the_hold(self, nhl_command, capsys):
        n, first = self._neighbours(), self._first()
        hold = NHLGoalLedgerMixin.SAME_SCORER_HOLD_POLLS
        feeds = [self._pbp(n), self._pbp(n, first)] + [self._pbp(n, first, self._second_goal())] * (hold + 2)
        lines = self._run(nhl_command, feeds)
        mctavish = [line for line in self._goals(lines) if f"P{self.MCTAVISH} X" in line]
        assert self._retractions(lines) == []
        assert len(mctavish) == 2 and "0-3" in mctavish[1]
        assert ("NHL: game 1: goal (team 20, 0-3) as event [160] is still listed after "
                f"{hold} poll(s) held as a possible copy, announcing it") in capsys.readouterr().out

    def test_the_second_goal_is_not_held_one_poll_longer_than_the_hold(self, nhl_command):
        n, first = self._neighbours(), self._first()
        feeds = [self._pbp(n), self._pbp(n, first)] + \
            [self._pbp(n, first, self._second_goal())] * (NHLGoalLedgerMixin.SAME_SCORER_HOLD_POLLS + 1)
        lines = self._run(nhl_command, feeds)
        assert len([line for line in self._goals(lines) if f"P{self.MCTAVISH} X" in line]) == 2

    def test_a_second_goal_by_the_scorer_further_away_is_not_held(self, nhl_command):
        n, first = self._neighbours(), self._first()
        lines = self._run(nhl_command, [self._pbp(n), self._pbp(n, first), self._pbp(n, first, self._second_goal("04:35"))])
        assert len([line for line in self._goals(lines) if f"P{self.MCTAVISH} X" in line]) == 2

    # -- the rule on its own ------------------------------------------------

    def _record_after_first(self, nhl_command):
        return nhl_command._resolve_goals(self._pbp(self._neighbours(), self._first()), {})[2]

    def test_a_listed_goal_of_the_scorer_near_the_new_one_is_found(self, nhl_command):
        record = self._record_after_first(nhl_command)
        assert nhl_command._scorer_listed_nearby(record, ("score", self.AWAY, 0, 3), self._copy(),
                                                 {89, 151}) == ("score", self.AWAY, 0, 2)

    def test_a_goal_of_the_scorer_no_longer_listed_is_not_found(self, nhl_command):
        record = self._record_after_first(nhl_command)
        assert nhl_command._scorer_listed_nearby(record, ("score", self.AWAY, 0, 3), self._copy(), {89}) is None

    def test_another_scorer_is_not_found(self, nhl_command):
        record = self._record_after_first(nhl_command)
        other = self._goal(160, home=0, away=3, scorer=7, period_number=1, time_in_period="04:07")
        assert nhl_command._scorer_listed_nearby(record, ("score", self.AWAY, 0, 3), other, {89, 151}) is None

    def test_another_period_is_not_found(self, nhl_command):
        record = self._record_after_first(nhl_command)
        later = self._goal(160, home=0, away=3, scorer=self.MCTAVISH, period_number=2, time_in_period="03:04")
        assert nhl_command._scorer_listed_nearby(record, ("score", self.AWAY, 0, 3), later, {89, 151}) is None

    def test_the_window_is_the_constant(self, nhl_command):
        record = self._record_after_first(nhl_command)
        window = NHLGoalLedgerMixin.SAME_SCORER_CLOCK_SECONDS
        edge, past = 184 + window, 184 + window + 1  # the first entry is at 03:04, 184 s
        at = lambda s: self._goal(160, home=0, away=3, scorer=self.MCTAVISH, period_number=1,  # noqa: E731
                                  time_in_period=f"{s // 60:02}:{s % 60:02}")
        assert nhl_command._scorer_listed_nearby(record, ("score", self.AWAY, 0, 3), at(edge), {89, 151}) is not None
        assert nhl_command._scorer_listed_nearby(record, ("score", self.AWAY, 0, 3), at(past), {89, 151}) is None


class TestTwoGoalsInOneRecord:
    """Issue #136 (2026-12-20/21, Colorado - Seattle): Seattle's 1-1 goal (Wood, 13:43 of the 1st) left the feed,
    Seattle's 1-2 goal (Montour, 15:06) was renumbered into its place, and Wood was retracted (#29). About eleven
    minutes later Wood came back under a new event id, listed at 1-1 in the same poll as Montour's renumbered
    entry, and was taken into Montour's record. From then on that one record held both goals' ids and was moved
    between 1-1 and 1-2 on every poll until the FINAL (452 journal lines). Nothing extra went to the channel, but
    while either goal is listed the shared record never counts as missing."""

    HOME, AWAY = TestRetraction.HOME, TestRetraction.AWAY
    _pbp, _goal, _run = TestRetraction._pbp, TestRetraction._goal, TestRetraction._run
    _retractions, _goals = TestRetraction._retractions, TestRetraction._goals
    MACKINNON, WOOD, MONTOUR = 2, 4, 6

    def _mackinnon(self):
        return self._goal(10, team=self.HOME, home=1, away=0, scorer=self.MACKINNON, period_number=1,
                          time_in_period="10:14")

    def _wood(self, event_id=20):
        return self._goal(event_id, home=1, away=1, scorer=self.WOOD, period_number=1, time_in_period="13:43")

    def _montour(self, away=2):
        return self._goal(30, home=1, away=away, scorer=self.MONTOUR, period_number=1, time_in_period="15:06")

    def _night(self, after=6):
        """The feeds at the bot's polls, every 30 s; the journal's timestamps fix the alignment. Wood's entry left
        about 01:41:06, so it had missed RETRACT_AFTER_MISSING_POLLS polls by the 'gone, waiting' line at
        01:42:36; Montour's entry was renumbered to 1-1 at 01:42:06 and stayed there for 19 polls, to 01:51:07.
        At 01:51:37 Wood was back as event 21 at 1-1 next to Montour's 1-1 entry ('listed again as event [21]'),
        and from 01:52:07 Wood was at 1-1 and Montour at 1-2 again, `after` polls of that here."""
        m = self._mackinnon()
        return [self._pbp(m),
                self._pbp(m, self._wood()),
                self._pbp(m, self._wood(), self._montour()),
                self._pbp(m, self._montour()), self._pbp(m, self._montour())] + \
            [self._pbp(m, self._montour(away=1))] * 19 + \
            [self._pbp(m, self._wood(21), self._montour(away=1))] + \
            [self._pbp(m, self._wood(21), self._montour())] * after

    def test_the_night_as_it_happened_stops_moving_the_goals_once_both_are_listed_apart(self, nhl_command, capsys):
        self._run(nhl_command, self._night())
        out = capsys.readouterr().out
        after_return = out[out.index("event 21 listed at (team 20, 1-1)"):]
        moves = [line for line in after_return.splitlines() if " is now (team" in line]
        # Montour's entry going back to its own score is the one real move left
        assert moves == ["NHL: game 1: goal (team 20, 1-1) is now (team 20, 1-2), not announced again"]
        assert "listed again as event [21]" not in out

    def test_the_returned_goal_is_announced_again_after_the_hold(self, nhl_command):
        # Kept apart, Wood's entry is the retracted goal back in the feed, which is announced again (as on
        # 2026-10-06, #29) once its hold as a goal listed before a known one is over. Wood's retraction itself is
        # #29's (a valid goal away eleven minutes with no reason), not this issue's.
        lines = self._run(nhl_command, self._night(after=NHLGoalLedgerMixin.INSERTED_GOAL_HOLD_POLLS + 2))
        goals = self._goals(lines)
        assert len(goals) == 4 and f"P{self.WOOD} X" in goals[-1] and "1-1" in goals[-1]
        assert len(self._retractions(lines)) == 1 and f"P{self.WOOD} X" in self._retractions(lines)[0]

    def test_a_goal_taken_away_after_the_return_is_still_retracted(self, nhl_command):
        # Montour's goal leaves for good after the night's polls, with Wood's entry still listed at 1-1
        m = self._mackinnon()
        gone = [self._pbp(m, self._wood(21))] * TestRetraction.NO_REASON_MISSES
        lines = self._run(nhl_command, self._night() + gone)
        retractions = self._retractions(lines)
        assert len(retractions) == 2 and f"P{self.MONTOUR} X" in retractions[-1]

    # -- the rule on its own ------------------------------------------------

    def _record(self, nhl_command):
        pbp = self._pbp(self._wood(), self._montour(away=1))
        wood = dict(nhl_command._new_record([20], nhl_command._posted_info(pbp, self._wood())), retracted=True)
        montour = nhl_command._new_record([30], nhl_command._posted_info(pbp, self._montour()))
        return {("displaced", 20): wood, ("score", self.AWAY, 1, 1): montour}

    def test_an_entry_with_a_retracted_goals_scorer_period_and_clock_is_that_goal(self, nhl_command):
        record, key = self._record(nhl_command), ("score", self.AWAY, 1, 1)
        assert nhl_command._known_as_another_goal(record, key, self._wood(21)) == ("displaced", 20)
        assert nhl_command._returning_elsewhere(record, key, [self._wood(21), self._montour(away=1)], [30]) == [
            (self._wood(21), ("displaced", 20))]

    def test_the_records_own_goal_listed_again_is_not_another_goal(self, nhl_command):
        record, key = self._record(nhl_command), ("score", self.AWAY, 1, 1)
        copy = self._goal(31, home=1, away=1, scorer=self.MONTOUR, period_number=1, time_in_period="15:06")
        assert nhl_command._known_as_another_goal(record, key, copy) is None
        assert nhl_command._returning_elsewhere(record, key, [copy, self._montour(away=1)], [30]) == []

    def test_a_different_clock_or_period_is_not_the_same_goal(self, nhl_command):
        record, key = self._record(nhl_command), ("score", self.AWAY, 1, 1)
        seconds = 13 * 60 + 43 + NHLGoalLedgerMixin.SAME_GOAL_CLOCK_SECONDS + 1
        later = self._goal(21, home=1, away=1, scorer=self.WOOD, period_number=1,
                           time_in_period=f"{seconds // 60:02}:{seconds % 60:02}")
        other_period = self._goal(21, home=1, away=1, scorer=self.WOOD, period_number=2, time_in_period="13:43")
        assert nhl_command._known_as_another_goal(record, key, later) is None
        assert nhl_command._known_as_another_goal(record, key, other_period) is None

    def test_an_entry_with_no_scorer_or_clock_is_not_matched(self, nhl_command):
        record, key = self._record(nhl_command), ("score", self.AWAY, 1, 1)
        no_clock = self._wood(21)
        no_clock["timeInPeriod"] = None
        no_scorer = self._wood(21)
        no_scorer["details"] = dict(no_scorer["details"], scoringPlayerId=None)
        assert nhl_command._known_as_another_goal(record, key, no_clock) is None
        assert nhl_command._known_as_another_goal(record, key, no_scorer) is None
