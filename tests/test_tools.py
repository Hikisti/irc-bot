"""The pure parts of the read-only probes in tools/ (the polling loops talk to the live
feeds and are verified by running them, see tools/README.md)."""
import datetime
import os
import sys

import pytest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import auto_fetch  # noqa: E402
import goal_check  # noqa: E402
import goal_probe  # noqa: E402
import liiga_sampler  # noqa: E402
import pre_push  # noqa: E402
import probe_common  # noqa: E402
import start_extras  # noqa: E402
import untappd_probe  # noqa: E402

ROSTER = [{"playerId": i, "firstName": {"default": n}, "lastName": {"default": "X"}}
          for i, n in ((1, "Alice"), (2, "Bob"), (3, "Cara"), (4, "Dan"))]


def goal(event_id, scorer, a1=None, a2=None, clock="07:12", home=1, away=0, team=20, period_type="REG"):
    return {"typeDescKey": "goal", "eventId": event_id, "timeInPeriod": clock,
            "periodDescriptor": {"number": 1, "periodType": period_type},
            "details": {"scoringPlayerId": scorer, "assist1PlayerId": a1, "assist2PlayerId": a2,
                        "homeScore": home, "awayScore": away, "eventOwnerTeamId": team}}


def feed(*plays, home=None, away=None, outcome=None):
    return {"rosterSpots": ROSTER, "plays": list(plays), "homeTeam": {"score": home},
            "awayTeam": {"score": away}, "gameOutcome": {"lastPeriodType": outcome} if outcome else {}}


@pytest.fixture
def log_lines(monkeypatch):
    lines = []
    monkeypatch.setattr(goal_probe, "log", lines.append)
    return lines


class TestScoreConflict:
    """Issue #47: a goal listed after a later goal contradicts it (0-2 next to 1-1): the probe keeps the whole list."""

    def late(self):  # the 2026-10-13 shape: a visiting goal at 18:25 (0-2) listed with the home goal at 18:33 (1-1)
        return feed(goal(1, 1, clock="06:07", home=0, away=1, team=20),
                    goal(2, 2, clock="18:25", home=0, away=2, team=20),
                    goal(3, 3, clock="18:33", home=1, away=1, team=10))

    def test_a_score_that_goes_down_is_a_conflict_and_lists_every_goal(self):
        assert goal_probe.score_conflict(self.late()) == [
            (1, "06:07", 0, 1, 20, 1), (1, "18:25", 0, 2, 20, 2), (1, "18:33", 1, 1, 10, 3)]

    def test_goals_are_ordered_by_the_clock_not_by_the_feeds_list(self):
        pbp = self.late()
        pbp["plays"].reverse()
        assert goal_probe.score_conflict(pbp) is not None

    def test_a_consistent_game_listed_out_of_order_is_not_a_conflict(self):
        """Only the clock decides the order: listed backwards, 1-1 comes before 1-0 and would look like a fall."""
        pbp = feed(goal(2, 2, clock="10:00", home=1, away=1, team=10), goal(1, 1, clock="05:00", home=1, away=0, team=10))
        assert goal_probe.score_conflict(pbp) is None

    def test_a_shootout_goal_with_a_lower_score_than_an_earlier_goal_is_ignored(self):
        shootout = dict(goal(2, 2, clock="00:00", home=0, away=0, period_type="SO"),
                        periodDescriptor={"number": 5, "periodType": "SO"})  # the 5th period, after the regular goal
        pbp = feed(goal(1, 1, clock="05:00", home=1, away=0), shootout)
        assert goal_probe.score_conflict(pbp) is None

    def test_a_consistent_list_is_not_a_conflict(self):
        pbp = feed(goal(1, 1, clock="06:07", home=0, away=1), goal(2, 2, clock="18:25", home=0, away=2),
                   goal(3, 3, clock="18:40", home=1, away=2, team=10))
        assert goal_probe.score_conflict(pbp) is None

    def test_shootout_goals_all_carry_the_tie_and_are_left_out(self):
        pbp = feed(goal(1, 1, clock="06:07", home=2, away=2),
                   goal(2, 2, clock="00:00", home=2, away=2, period_type="SO"),
                   goal(3, 3, clock="00:00", home=2, away=2, period_type="SO"))
        assert goal_probe.score_conflict(pbp) is None

    def test_goals_without_numeric_scores_and_other_plays_are_ignored(self):
        pbp = feed(goal(1, 1, home=None, away=None), {"typeDescKey": "stoppage"}, goal(2, 2, clock="08:00", home=1, away=0))
        assert goal_probe.score_conflict(pbp) is None
        assert goal_probe.score_conflict({}) is None

    def test_a_missing_clock_does_not_crash(self):
        # a goal with no clock sorts first (0 s): 1-0 then 0-1 is a score that goes down
        pbp = feed(goal(1, 1, clock=None, home=1, away=0), goal(2, 2, clock="05:00", home=0, away=1))
        assert goal_probe.score_conflict(pbp) == [(1, None, 1, 0, 20, 1), (1, "05:00", 0, 1, 20, 2)]

    def test_it_is_logged_once_again_when_the_list_changes_and_once_when_it_clears(self):
        state = {}
        first = goal_probe.check_scores(state, "A@B", self.late())
        assert len(first) == 1 and first[0].startswith("A@B: SCORES CONTRADICT in the feed (home-away): P1 06:07 0-1 team 20 id 1 | P1 18:25 0-2")
        assert goal_probe.check_scores(state, "A@B", self.late()) == []  # unchanged: nothing more
        changed = self.late()
        changed["plays"].append(goal(4, 4, clock="19:10", home=1, away=3))
        assert len(goal_probe.check_scores(state, "A@B", changed)) == 1
        cleared = feed(goal(1, 1, clock="06:07", home=0, away=1), goal(3, 3, clock="18:33", home=1, away=1, team=10))
        assert goal_probe.check_scores(state, "A@B", cleared) == ["A@B: scores consistent again"]
        assert goal_probe.check_scores(state, "A@B", cleared) == []  # and only once

    def test_each_game_has_its_own_state(self):
        state = {}
        assert len(goal_probe.check_scores(state, "A@B", self.late())) == 1
        assert len(goal_probe.check_scores(state, "C@D", self.late())) == 1


class TestObserve:
    def test_first_sight_then_a_scorer_correction_that_swaps_roles(self):
        goals = {}
        first = goal_probe.observe(goals, "A@B", feed(goal(1, 2)), 0.0)
        assert first == ["A@B P1 07:12: FIRST SEEN Bob X [no assists]"]
        later = goal_probe.observe(goals, "A@B", feed(goal(1, 1, 2, 3, clock="07:14")), 40.0)
        assert any("SCORER Bob X -> Alice X after 40s" in e and "assists: YES" in e for e in later)
        assert any("ASSISTS [none] -> [Bob X, Cara X] after 40s" in e for e in later)
        assert any("CLOCK 07:12 -> 07:14" in e for e in later)

    def test_nothing_changed_nothing_logged(self):
        goals = {}
        goal_probe.observe(goals, "A@B", feed(goal(1, 2)), 0.0)
        assert goal_probe.observe(goals, "A@B", feed(goal(1, 2)), 15.0) == []

    def test_lost_and_gained_assists_are_both_recorded(self):
        goals = {}
        goal_probe.observe(goals, "A@B", feed(goal(1, 1, 2, 3)), 0.0)
        goal_probe.observe(goals, "A@B", feed(goal(1, 1, 2)), 60.0)
        goal_probe.observe(goals, "A@B", feed(goal(1, 1, 2, 4)), 90.0)
        steps = goals[("A@B", 1)]["assist_events"]
        assert steps == [(60.0, 2, 1), (90.0, 1, 2)]

    def test_a_goal_that_leaves_the_feed_and_returns(self):
        goals = {}
        goal_probe.observe(goals, "A@B", feed(goal(1, 1)), 0.0)
        gone = goal_probe.observe(goals, "A@B", feed(), 40.0)
        back = goal_probe.observe(goals, "A@B", feed(goal(1, 1)), 82.0)
        assert "REMOVED from the feed 40s after first seen" in gone[0]
        assert "REAPPEARED in the feed after 42s away" in back[0]

    def test_a_removed_goal_is_reported_only_once(self):
        goals = {}
        goal_probe.observe(goals, "A@B", feed(goal(1, 1)), 0.0)
        assert len(goal_probe.observe(goals, "A@B", feed(), 40.0)) == 1
        assert goal_probe.observe(goals, "A@B", feed(), 55.0) == []

    def test_a_goal_listed_twice_is_flagged_once(self):
        goals = {}
        both = feed(goal(278, 1, home=2, away=0), goal(279, 2, home=2, away=0))
        first = goal_probe.observe(goals, "A@B", both, 0.0)
        assert any("DOUBLY LISTED" in e and "[278, 279]" in e for e in first)
        assert not any("DOUBLY LISTED" in e for e in goal_probe.observe(goals, "A@B", both, 10.0))

    def test_goals_of_other_games_are_not_reported_removed(self):
        goals = {}
        goal_probe.observe(goals, "A@B", feed(goal(1, 1)), 0.0)
        assert goal_probe.observe(goals, "C@D", feed(), 5.0) == []


class TestShootoutGoalsAreNotDoublyListed:
    def test_shootout_goals_share_a_running_score_and_are_not_flagged(self):
        so = [goal(5, 1, home=3, away=3, period_type="SO"), goal(6, 2, home=3, away=3, period_type="SO")]
        events = goal_probe.observe({}, "A@B", feed(goal(1, 1, home=3, away=3), *so), 0.0)
        assert not any("DOUBLY LISTED" in e for e in events)

    def test_two_ordinary_goals_with_the_same_team_and_score_still_are(self):
        events = goal_probe.observe({}, "A@B", feed(goal(1, 1, home=1, away=0), goal(2, 1, home=1, away=0)), 0.0)
        assert any("DOUBLY LISTED" in e for e in events)


class TestHeaderCheck:
    def _pbp(self, header, running, outcome=None, period_type="REG"):
        plays = [goal(1, 1, home=running[0], away=running[1], period_type=period_type)]
        return feed(*plays, home=header[0], away=header[1], outcome=outcome)

    def test_live_games_need_no_fast_polling(self, log_lines):
        assert goal_probe.check_header({}, "A@B", "LIVE", self._pbp((1, 0), (1, 0)), 0.0) is False
        assert log_lines == []

    def test_agreement_is_logged_and_needs_no_more_polling(self, log_lines):
        assert goal_probe.check_header({}, "A@B", "FINAL", self._pbp((1, 0), (1, 0)), 0.0) is False
        assert "AGREE" in log_lines[0]

    def test_a_stale_header_is_flagged_and_its_catch_up_timed(self, log_lines):
        ends = {}
        assert goal_probe.check_header(ends, "A@B", "FINAL", self._pbp((0, 0), (1, 0)), 100.0) is True
        assert "MISMATCH" in log_lines[0]
        assert goal_probe.check_header(ends, "A@B", "FINAL", self._pbp((1, 0), (1, 0)), 135.0) is False
        assert "header caught up 35s" in log_lines[-1]

    def test_an_overtime_game_needs_the_overtime_outcome_in_the_header(self, log_lines):
        stale = self._pbp((1, 0), (1, 0), outcome="REG", period_type="OT")
        assert goal_probe.check_header({}, "A@B", "FINAL", stale, 0.0) is True
        fresh = self._pbp((1, 0), (1, 0), outcome="OT", period_type="OT")
        assert goal_probe.check_header({}, "C@D", "FINAL", fresh, 0.0) is False

    def test_shootout_goals_do_not_count_towards_the_running_score(self):
        so = goal(5, 1, home=0, away=0, period_type="SO")
        header, running, outcome, period_type = goal_probe.header_state(
            feed(goal(1, 1, home=1, away=1), so, home=2, away=1, outcome="SO"))
        assert (header, running, outcome, period_type) == ((2, 1), (1, 1), "SO", "SO")

    def _shootout(self, header, outcome="SO"):
        plays = [goal(1, 1, home=3, away=3), goal(5, 1, home=3, away=3, period_type="SO"),
                 goal(6, 2, home=3, away=3, period_type="SO")]
        return feed(*plays, home=header[0], away=header[1], outcome=outcome)

    def test_a_shootout_header_one_goal_ahead_of_the_running_score_is_the_right_one(self, log_lines):
        assert goal_probe.check_header({}, "A@B", "FINAL", self._shootout((4, 3)), 0.0) is False
        assert "AGREE" in log_lines[0] and "MISMATCH" not in log_lines[0]

    def test_a_shootout_that_agreed_at_the_first_check_logs_no_catch_up(self, log_lines):
        ends = {}
        goal_probe.check_header(ends, "A@B", "FINAL", self._shootout((4, 3)), 0.0)
        goal_probe.check_header(ends, "A@B", "FINAL", self._shootout((4, 3)), 20.0)
        assert not any("caught up" in line for line in log_lines)

    def test_the_summary_says_agreed_for_a_shootout_that_agreed_at_the_first_check(self, log_lines):
        ends = {}
        goal_probe.check_header(ends, "A@B", "FINAL", self._shootout((4, 3)), 0.0)
        goal_probe.summarize({}, ends)
        assert "A@B: header at first check in an end state: agreed" in log_lines[-1]

    def test_a_shootout_header_equal_to_the_running_score_is_the_stale_one(self, log_lines):
        assert goal_probe.check_header({}, "A@B", "OVER", self._shootout((3, 3)), 0.0) is True
        assert "MISMATCH" in log_lines[0]

    def test_a_shootout_header_two_goals_ahead_or_without_the_shootout_outcome_is_a_mismatch(self, log_lines):
        assert goal_probe.check_header({}, "A@B", "FINAL", self._shootout((5, 3)), 0.0) is True
        assert goal_probe.check_header({}, "C@D", "FINAL", self._shootout((4, 3), outcome="REG"), 0.0) is True

    def test_a_shootout_header_without_numbers_is_a_mismatch_not_a_crash(self, log_lines):
        assert goal_probe.check_header({}, "A@B", "FINAL", self._shootout((None, None)), 0.0) is True

    def test_no_goals_means_0_0(self):
        assert goal_probe.header_state(feed(home=0, away=0))[1] == (0, 0)


def stoppage(event_id, clock, reason="offside", secondary=None, period=1):
    return {"typeDescKey": "stoppage", "eventId": event_id, "timeInPeriod": clock,
            "periodDescriptor": {"number": period}, "details": {"reason": reason, "secondaryReason": secondary}}


class TestReviewStoppages:
    """Issue #64: how long after a goal leaves the feed its challenge or video-review entry appears."""

    def reviews(self):
        return {"seen": set(), "games": set(), "delays": []}

    def test_which_stoppages_count(self):
        pbp = feed(stoppage(1, "06:38", "chlg-hm-off-side"),
                   stoppage(2, "06:38", "referee-or-linesman", "chlg-vis-off-side"),
                   stoppage(3, "10:00", "referee-or-linesman", "video-review"),
                   stoppage(4, "06:38", "offside"), stoppage(5, "12:00", "icing"))
        assert goal_probe.review_stoppages(pbp) == {
            1: (1, "06:38", "chlg-hm-off-side"), 2: (1, "06:38", "chlg-vis-off-side"), 3: (1, "10:00", "video-review")}

    def test_the_delay_after_the_goal_left_the_feed(self):
        goals, reviews = {}, self.reviews()
        goal_probe.observe(goals, "A@B", feed(goal(1, 1, clock="07:01")), 100.0)
        goal_probe.observe_reviews(reviews, goals, "A@B", feed(goal(1, 1, clock="07:01")), 100.0)
        goal_probe.observe(goals, "A@B", feed(), 180.0)
        assert goal_probe.observe_reviews(reviews, goals, "A@B", feed(), 180.0) == []
        late = feed(stoppage(9, "06:38", "referee-or-linesman", "chlg-vis-off-side"))
        events = goal_probe.observe_reviews(reviews, goals, "A@B", late, 400.0)
        assert events == ["A@B P1 06:38: REVIEW STOPPAGE chlg-vis-off-side, 220s after the goal at 07:01 "
                          "(Alice X [no assists]) left the feed"]
        assert reviews["delays"] == [220.0]
        assert goal_probe.observe_reviews(reviews, goals, "A@B", late, 420.0) == []  # once only

    def test_one_before_the_goal_has_left_is_logged_untimed(self):
        goals, reviews = {}, self.reviews()
        goal_probe.observe_reviews(reviews, goals, "A@B", feed(goal(1, 1, clock="07:01")), 0.0)
        pbp = feed(goal(1, 1, clock="07:01"), stoppage(9, "06:38", "chlg-hm-goal-interference"))
        goal_probe.observe(goals, "A@B", pbp, 20.0)
        assert goal_probe.observe_reviews(reviews, goals, "A@B", pbp, 20.0) == [
            "A@B P1 06:38: REVIEW STOPPAGE chlg-hm-goal-interference, no removed goal near it yet"]
        assert reviews["delays"] == []

    @pytest.mark.parametrize("clock, period", [("05:00", 1), ("07:12", 1), ("06:38", 2)])
    def test_a_removed_goal_outside_the_bots_look_back_is_not_matched(self, clock, period):
        goals, reviews = {}, self.reviews()
        goal_probe.observe(goals, "A@B", feed(goal(1, 1, clock="07:01")), 0.0)
        goal_probe.observe_reviews(reviews, goals, "A@B", feed(), 0.0)
        goal_probe.observe(goals, "A@B", feed(), 20.0)
        events = goal_probe.observe_reviews(reviews, goals, "A@B", feed(stoppage(9, clock, "chlg-vis-off-side",
                                                                                  period=period)), 40.0)
        assert events[0].endswith("no removed goal near it yet")

    def test_stoppages_already_there_at_a_games_first_look_are_not_timed(self):
        goals, reviews = {}, self.reviews()
        events = goal_probe.observe_reviews(reviews, goals, "A@B", feed(stoppage(9, "06:38", "chlg-vis-off-side")), 0.0)
        assert events == ["A@B P1 06:38: REVIEW STOPPAGE chlg-vis-off-side (already in the feed at the first look)"]

    def test_the_summary_lists_the_delays(self, log_lines):
        goal_probe.summarize({}, {}, {"seen": {("A@B", 1), ("A@B", 2)}, "games": {"A@B"}, "delays": [220.4, 35.0]})
        assert "  review stoppages: 2; seconds after a removed goal near it left the feed: [35, 220]" in log_lines

    def test_the_run_loop_logs_them(self, log_lines):
        command = FakeNhl([{1: score_game()}], {1: feed(stoppage(9, "06:38", "chlg-vis-off-side"))})
        clock = FakeClock()
        goal_probe.run(command, "2026-10-08", 30.0, 10, sleep=clock.sleep, clock=clock.now)
        assert log_lines.count("B@A P1 06:38: REVIEW STOPPAGE chlg-vis-off-side (already in the feed at the first look)") == 1


def score_game(abbrev_home="A", abbrev_away="B", state="LIVE"):
    return {"gameState": state, "homeTeam": {"abbrev": abbrev_home}, "awayTeam": {"abbrev": abbrev_away}}


class FakeNhl:
    """Stands in for NHLCommand: `scores` is a list of results (None = the request failed), one per
    cycle, the last one repeating; `pbp` maps a game id to its feed (None = failed)."""

    def __init__(self, scores, pbp):
        self.scores, self.pbp, self.calls = list(scores), pbp, 0

    def _fetch_scores(self, date):
        result = self.scores[min(self.calls, len(self.scores) - 1)]
        self.calls += 1
        if isinstance(result, Exception):
            raise result
        return result

    def _fetch_play_by_play(self, gid):
        return self.pbp.get(gid)


class FakeClock:
    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


class TestRun:
    def run(self, command, poll=10, deadline=100000.0):
        clock = FakeClock()
        goals, ends, reviews, reason = goal_probe.run(command, "2026-10-08", deadline, poll, sleep=clock.sleep,
                                                      clock=clock.now)
        return clock, reason

    def test_it_stops_after_ten_silent_cycles_in_a_row_and_says_so(self, log_lines):
        clock, reason = self.run(FakeNhl([None], {}))
        assert reason == "API silent"
        assert len(clock.sleeps) == goal_probe.MAX_SILENT_CYCLES - 1  # no sleep after the cycle that gave up
        assert log_lines[-1] == "stopping: the API has not answered in 10 cycles in a row"

    def test_one_answer_starts_the_count_over(self, log_lines):
        answers = [None] * 9 + [{}] + [None] * 9
        clock, reason = self.run(FakeNhl(answers, {}), poll=10, deadline=190.0)
        assert reason == "deadline" and not any("stopping" in line for line in log_lines)

    def test_live_games_whose_play_by_play_never_arrives_count_as_silent(self, log_lines):
        _, reason = self.run(FakeNhl([{1: score_game()}], {1: None}))
        assert reason == "API silent"

    def test_one_play_by_play_among_failures_counts_as_an_answer(self, log_lines):
        scores = {1: score_game(), 2: score_game("C", "D")}
        _, reason = self.run(FakeNhl([scores], {1: None, 2: feed(goal(1, 1))}), deadline=500.0)
        assert reason == "deadline"

    def test_an_exception_counts_as_silent_and_is_logged(self, log_lines):
        _, reason = self.run(FakeNhl([RuntimeError("boom")], {}))
        assert reason == "API silent"
        assert "error: RuntimeError: boom" in log_lines

    def test_it_stops_when_every_game_has_been_over_for_a_while(self, log_lines):
        final = {1: score_game(state="FINAL")}
        clock, reason = self.run(FakeNhl([final], {1: feed(goal(1, 1), home=1, away=0)}), poll=100)
        assert reason == "all games settled"
        assert clock.t > goal_probe.WATCH_AFTER_END

    def test_goals_are_logged_while_polling(self, log_lines):
        self.run(FakeNhl([{1: score_game()}], {1: feed(goal(1, 1))}), deadline=15.0)
        assert any("FIRST SEEN" in line for line in log_lines)

    @pytest.mark.parametrize("poll, ending", [(10, 5), (20, 10), (30, 15), (8, 5)])
    def test_the_interval_between_cycles_is_the_given_one_and_half_of_it_while_a_game_is_ending(self, log_lines, poll, ending):
        over = {1: score_game(state="OVER")}
        live = {1: score_game()}
        pbp_over = feed(goal(1, 1), home=0, away=0)  # header behind the plays: the game still needs fast polling
        clock, _ = self.run(FakeNhl([live, over], {1: pbp_over}), poll=poll, deadline=poll * 2 + ending + 0.5)
        assert clock.sleeps[0] == poll and clock.sleeps[1] == ending


class TestParseArgs:
    def test_the_defaults(self):
        assert goal_probe.parse_args(["goal_probe.py", "2026-10-08"]) == ("2026-10-08", 14, goal_probe.LIVE_POLL)

    def test_hours_and_interval(self):
        assert goal_probe.parse_args(["goal_probe.py", "2026-10-08", "6", "20"]) == ("2026-10-08", 6.0, 20.0)

    @pytest.mark.parametrize("argv", [
        ["goal_probe.py"],                                  # no date
        ["goal_probe.py", "d", "1", "20", "extra"],         # too many
        ["goal_probe.py", "d", "many"],                     # hours not a number
        ["goal_probe.py", "d", "6", "fast"],                # interval not a number
        ["goal_probe.py", "d", "6", "2"],                   # faster than the fastest ending poll
        ["goal_probe.py", "d", "0"],                        # no time at all
    ])
    def test_a_usage_error_is_none(self, argv):
        assert goal_probe.parse_args(argv) is None


class TestLiigaJudge:
    BASE = {"gameTime": 1241, "home": 0, "away": 0, "events_home": 0, "events_away": 0, "ended": False, "period": 2}

    def test_first_poll_has_nothing_to_compare(self):
        assert liiga_sampler.judge(None, self.BASE) == []

    def test_forward_movement_is_not_flagged(self):
        assert liiga_sampler.judge(self.BASE, dict(self.BASE, gameTime=1252, home=1)) == []

    def test_clock_and_score_going_back(self):
        prev = dict(self.BASE, gameTime=1252, home=1)
        assert liiga_sampler.judge(prev, self.BASE) == ["CLOCK-BACK 11s", "SCORE-BACK 1-0->0-0"]

    def test_ended_flipping_back_and_the_period_going_back(self):
        assert liiga_sampler.judge(dict(self.BASE, ended=True), self.BASE) == ["ENDED-FLAP"]
        assert liiga_sampler.judge(self.BASE, dict(self.BASE, period=1)) == ["PERIOD-BACK 2->1"]

    def test_the_goal_event_list_shrinking_is_flagged_on_its_own(self):
        prev = dict(self.BASE, events_home=1, home=1)
        assert liiga_sampler.judge(prev, dict(self.BASE, home=1)) == ["EVENTS-BACK 1-0->0-0"]
        assert liiga_sampler.judge(self.BASE, dict(self.BASE, events_away=1)) == []

    def test_a_missing_clock_is_not_a_backwards_step(self):
        assert liiga_sampler.judge(self.BASE, dict(self.BASE, gameTime=None)) == []

    def test_a_value_of_another_type_is_not_compared(self):
        # A feed that starts sending a number as a string must not raise and cost the whole poll.
        as_strings = dict(self.BASE, gameTime="1230", period="1", home="1")
        assert liiga_sampler.judge(self.BASE, as_strings) == []
        assert liiga_sampler.judge(as_strings, self.BASE) == []
        assert liiga_sampler.judge(as_strings, dict(as_strings, gameTime="1100")) == []

    def _game(self, home=(), away=()):
        def event(event_id, period, game_time, scorer, name=True):
            e = {"eventId": event_id, "period": period, "gameTime": game_time}
            if name:
                e["scorerPlayer"] = {"playerId": scorer, "firstName": "A", "lastName": "B"}
            return e
        return {"homeTeam": {"goalEvents": [event(*g) for g in home]}, "awayTeam": {"goalEvents": [event(*g) for g in away]}}

    def test_goal_identities_are_numbers_only_per_side_in_feed_order(self):
        game = self._game(home=[(11, 1, 125, 501), (12, 2, 40, 502)], away=[(219, 5, 3900, 777)])
        assert liiga_sampler.goal_identities(game) == (((11, 1, 125, 501), (12, 2, 40, 502)), ((219, 5, 3900, 777),))

    def test_an_event_without_a_scorer_is_a_disallowed_goal_and_is_left_out(self):
        game = {"homeTeam": {"goalEvents": [{"eventId": 3, "period": 1, "gameTime": 446}]}, "awayTeam": {}}
        assert liiga_sampler.goal_identities(game) == ((), ())

    def test_a_rekeyed_goal_gives_different_identities(self):
        before, after = self._game(away=[(218, 5, 3900, 777)]), self._game(away=[(219, 5, 3900, 777)])
        assert liiga_sampler.goal_identities(before) != liiga_sampler.goal_identities(after)

    def test_a_missing_part_is_shown_as_a_dash(self):
        game = self._game(away=[(None, 5, 3900, 777)])
        assert liiga_sampler.describe_goals(liiga_sampler.goal_identities(game)) == "home - | away -/5/3900/777"

    def test_the_description_lists_both_sides(self):
        game = self._game(home=[(11, 1, 125, 501), (12, 2, 40, 502)], away=[(219, 5, 3900, 777)])
        assert liiga_sampler.describe_goals(liiga_sampler.goal_identities(game)) == \
            "home 11/1/125/501, 12/2/40/502 | away 219/5/3900/777"

    def test_a_game_with_no_goals_is_described_without_error(self):
        assert liiga_sampler.describe_goals(liiga_sampler.goal_identities({})) == "home - | away -"

    def test_cache_node_id_from_a_via_header(self):
        via = "1.1 b7248001409a22dcf06ac3c9df2f5fac.cloudfront.net (CloudFront), 1.1 7995acb4.cloudfront.net (CloudFront)"
        assert liiga_sampler.edge_of(via) == "b72480"
        assert liiga_sampler.edge_of("") == "?"

    def test_state_of_a_game(self):
        game = {"gameTime": 10, "homeTeam": {"goals": 2, "goalEvents": [{}, {}]}, "awayTeam": {}, "ended": 1,
                "currentPeriod": 3}
        assert liiga_sampler.state_of(game) == {"gameTime": 10, "home": 2, "away": 0, "events_home": 2,
                                                "events_away": 0, "ended": True, "period": 3}


class TestLogger:
    def test_lines_are_stamped_and_appended(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(probe_common, "LOG_DIR", str(tmp_path / "logs"))
        log = probe_common.make_logger("x")
        log("hello")
        log("again")
        text = (tmp_path / "logs" / "x.log").read_text().splitlines()
        assert len(text) == 2 and text[0].endswith("hello") and "Z (" in text[0] and " local) " in text[0]
        assert "hello" in capsys.readouterr().out


class TestStartExtras:
    """The daily timer's decision: which probe to start, from when, with which date and hours."""
    UTC = start_extras.UTC

    def at(self, day, hour, minute=0):
        import datetime
        return datetime.datetime(2026, 11, day, hour, minute, tzinfo=self.UTC)

    def test_a_big_nhl_slate_gets_the_probe_with_its_eastern_date(self):
        # 11 games from 00:00 UTC on the 20th: the slate of the 19th in US Eastern time.
        starts = [self.at(20, 0)] * 10 + [self.at(20, 3)]
        (run,) = start_extras.plan(self.at(19, 10), None, starts)
        assert run.script == "goal_probe.py"
        assert run.args == ("2026-11-19", "8", "20")  # 23:30 to 07:00 (last start + 4 h), rounded up
        assert run.start_at == self.at(19, 23, 30)

    def test_a_big_liiga_day_gets_the_sampler_with_its_helsinki_date(self):
        starts = [self.at(20, 16, 30)] * 6
        (run,) = start_extras.plan(self.at(20, 10), starts, None)
        assert (run.script, run.args, run.start_at) == ("liiga_sampler.py", ("2026-11-20", "4"), self.at(20, 16))

    def test_the_start_is_in_utc_whatever_zone_the_schedule_used(self):
        helsinki = start_extras.LiigaCommand.HELSINKI_TZ  # the trackers' parser returns Helsinki-local times
        (run,) = start_extras.plan(self.at(19, 10), None, [self.at(20, 0).astimezone(helsinki)] * 10)
        assert run.start_at.utcoffset().total_seconds() == 0 and f"{run.start_at:%H:%M}" == "23:30"

    def test_small_days_get_nothing(self):
        assert start_extras.plan(self.at(19, 10), [self.at(19, 16, 30)] * 4, [self.at(20, 0)] * 9) == []

    def test_both_leagues_in_the_order_they_start(self):
        runs = start_extras.plan(self.at(20, 10), [self.at(20, 16, 30)] * 7, [self.at(21, 0)] * 12)
        assert [r.script for r in runs] == ["liiga_sampler.py", "goal_probe.py"]

    def test_a_run_whose_start_has_passed_starts_now_for_the_hours_left(self):
        (run,) = start_extras.plan(self.at(20, 18), [self.at(20, 16, 30)] * 5, None)
        assert run.start_at == self.at(20, 18) and run.args[1] == "2"  # until 20:00

    def test_a_day_already_over_gets_nothing(self):
        assert start_extras.plan(self.at(20, 23), [self.at(20, 16, 30)] * 5, None) == []

    def test_a_schedule_that_could_not_be_read_gets_nothing(self):
        assert start_extras.plan(self.at(20, 10), None, None) == []

    def test_todays_starts_reads_the_trackers_own_schedule(self):
        class Command:
            START_TIME_KEY = "start"
            def _fetch_today_games(self):
                return {1: {"start": "2026-11-20T16:30:00Z"}, 2: {"start": None}, 3: {}}
            _parse_start_dt = start_extras.LiigaCommand._parse_start_dt
            HELSINKI_TZ = start_extras.LiigaCommand.HELSINKI_TZ
        assert [dt.astimezone(self.UTC) for dt in start_extras.todays_starts(Command())] == [self.at(20, 16, 30)]
        Command._fetch_today_games = lambda self: None
        assert start_extras.todays_starts(Command()) is None

    @pytest.mark.parametrize("command", [start_extras.LiigaCommand, start_extras.NHLCommand])
    def test_the_real_trackers_still_have_what_it_reads(self, command):
        # The test above uses a stand-in, so a tracker renaming one of these would pass it and crash the
        # server's timer instead, leaving that night without probe data.
        assert callable(command._fetch_today_games)
        assert callable(command._parse_start_dt)
        assert isinstance(command.START_TIME_KEY, str)
        assert command.HELSINKI_TZ is not None
        assert start_extras.NHLCommand.EASTERN_TZ is not None

    def test_main_waits_until_each_start_and_skips_a_probe_already_running(self, monkeypatch, capsys):
        runs = [start_extras.Run("liiga_sampler.py", ("2026-11-20", "4"), self.at(20, 16)),
                start_extras.Run("goal_probe.py", ("2026-11-20", "8", "20"), self.at(20, 23, 30))]
        monkeypatch.setattr(start_extras, "plan", lambda now, liiga, nhl: runs)
        monkeypatch.setattr(start_extras, "todays_starts", lambda command: [])
        monkeypatch.setattr(start_extras, "already_running", lambda script: script == "goal_probe.py")
        now = [self.at(20, 10)]
        slept, launched = [], []

        def sleep(seconds):
            assert len(slept) < 5, "slept again and again"
            slept.append(seconds)
            now[0] += __import__("datetime").timedelta(seconds=seconds)

        class Process:
            def wait(self):
                pass

        def launch(argv, **kwargs):
            launched.append(argv[1:])
            return Process()

        start_extras.main(clock=lambda: now[0], sleep=sleep, launch=launch)
        assert slept == [6 * 3600, 7.5 * 3600]
        assert [os.path.basename(a[0]) for a in launched] == ["liiga_sampler.py"]
        assert launched[0][1:] == ["2026-11-20", "4"]
        assert "goal_probe.py is already running" in capsys.readouterr().out

    def test_main_with_nothing_to_do_says_so(self, monkeypatch, capsys):
        monkeypatch.setattr(start_extras, "todays_starts", lambda command: None)
        assert start_extras.main(clock=lambda: self.at(20, 10)) == []
        assert "nothing to start today (2026-11-20)" in capsys.readouterr().out

    def test_a_dry_run_prints_the_plan_and_starts_nothing(self, monkeypatch, capsys):
        runs = [start_extras.Run("goal_probe.py", ("2026-11-19", "8", "20"), self.at(19, 23, 30))]
        monkeypatch.setattr(start_extras, "plan", lambda now, liiga, nhl: runs)
        monkeypatch.setattr(start_extras, "todays_starts", lambda command: [])

        def launch(*args, **kwargs):
            raise AssertionError("a dry run started a probe")

        assert start_extras.main(clock=lambda: self.at(19, 10), launch=launch, dry_run=True) == []
        assert "goal_probe.py 2026-11-19 8 20 from 23:30 UTC" in capsys.readouterr().out

    def test_every_line_is_flushed_so_the_plan_reaches_the_journal_at_once(self, monkeypatch):
        # Under systemd stdout is a pipe, so unflushed prints stay buffered until the service ends, after the night.
        runs = [start_extras.Run("goal_probe.py", ("2026-11-19", "8", "20"), self.at(19, 23, 30)),
                start_extras.Run("liiga_sampler.py", ("2026-11-19", "4"), self.at(19, 23, 30))]
        monkeypatch.setattr(start_extras, "plan", lambda now, liiga, nhl: runs)
        monkeypatch.setattr(start_extras, "todays_starts", lambda command: [])
        monkeypatch.setattr(start_extras, "already_running", lambda script: script == "goal_probe.py")
        printed = []
        monkeypatch.setattr("builtins.print", lambda *args, **kwargs: printed.append(kwargs))

        class Process:
            def wait(self):
                pass

        start_extras.main(clock=lambda: self.at(19, 23, 30), launch=lambda argv, **kwargs: Process())
        monkeypatch.setattr(start_extras, "plan", lambda now, liiga, nhl: [])
        start_extras.main(clock=lambda: self.at(20, 10))
        # Two plan lines, already running, starting, nothing to start today.
        assert len(printed) == 5 and all(kwargs.get("flush") is True for kwargs in printed)

    def test_already_running_asks_pgrep_for_the_script(self, monkeypatch):
        calls = []
        monkeypatch.setattr(start_extras.subprocess, "run",
                            lambda argv, **kw: calls.append(argv) or type("R", (), {"returncode": 1})())
        assert start_extras.already_running("goal_probe.py") is False
        assert calls == [["pgrep", "-f", "tools/goal_probe.py"]]


class TestPrePush:
    UTC = pre_push.UTC

    def at(self, hour, minute=0):
        return pre_push.datetime.datetime(2026, 11, 21, hour, minute, tzinfo=self.UTC)

    def test_the_bot_runs_the_commit_a_no_restart_deploy_names(self):
        log = ("Deploy\tDeploy over SSH\techo \"restart: changed since ...\"\n"
               "Deploy\tDeploy over SSH\t2026-11-21T21:52:16.6793966Z no restart needed: nothing the bot runs "
               "changed since it started from 6b946bd28f90b9969f8d5e5882ed7bb9df708d0e\n")
        assert pre_push.started_from(log, "3aed7d4") == "6b946bd28f90b9969f8d5e5882ed7bb9df708d0e"

    def test_after_a_restart_the_bot_runs_the_deployed_commit(self):
        log = "Deploy\tDeploy over SSH\t2026-11-19T10:00:01.1Z restart: changed since the running bot started: src/x.py\n"
        assert pre_push.started_from(log, "abc1234") == "abc1234"

    def test_the_scripts_own_source_lines_are_not_a_decision(self):
        log = ('Deploy\tDeploy over SSH\techo "restart: the commit the running bot was started from is not known"\n'
               "Deploy\tDeploy over SSH\tsudo -n systemctl restart \"***\"\n")
        assert pre_push.started_from(log, "abc1234") is None

    @pytest.mark.parametrize("start, expected", [
        ((20, 30), "live"),   # started 1 h 43 min ago, within the NHL's 4 h
        ((22, 13), "live"),   # starting this minute
        ((23, 0), "soon"),    # within SOON_HOURS
        ((23, 30), "later"),
        ((18, 0), "over"),    # 4 h 13 min ago, past the NHL's 4 h
    ])
    def test_game_status(self, start, expected):
        assert pre_push.game_status(self.at(22, 13), self.at(*start), 4) == expected

    def test_added_lines_carry_their_file_and_new_line_number(self):
        diff = ("diff --git a/CLAUDE.md b/CLAUDE.md\n--- a/CLAUDE.md\n+++ b/CLAUDE.md\n"
                "@@ -10,2 +10,3 @@\n-old\n+new one\n+new two\n"
                "diff --git a/gone.py b/gone.py\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n")
        assert pre_push.added_lines(diff) == [("CLAUDE.md", 10, "new one"), ("CLAUDE.md", 11, "new two")]

    def test_a_pure_move_has_no_differences(self):
        diff = ("--- a/a.py\n+++ b/a.py\n@@ -1,2 +0,0 @@\n-def f():\n-    return 1\n"
                "--- /dev/null\n+++ b/b.py\n@@ -0,0 +1,3 @@\n+def f():\n+\n+    return 1\n")
        assert pre_push.move_differences(diff) == ([], [])

    def test_an_edited_line_in_a_move_shows_on_both_sides(self):
        diff = "--- a/a.py\n+++ b/b.py\n@@ -1 +1 @@\n-    return 1\n+    return 2\n"
        assert pre_push.move_differences(diff) == (["    return 1"], ["    return 2"])

    def test_server_values_split_the_login_from_the_host_and_skip_placeholders(self):
        conf = ('# comment\nSERVER="someone@203.0.113.7"\nSERVICE="botunit"\nBOT_DIR="<the checkout>"\n')
        assert pre_push.server_values(conf) == {"login": "someone", "host": "203.0.113.7", "service": "botunit"}

    def test_server_values_include_the_bot_user(self):
        assert pre_push.server_values('SERVICE="botunit"\nBOT_USER="botuser"\n') == {"service": "botunit",
                                                                                   "bot_user": "botuser"}

    def test_server_hits_name_what_matched_but_not_the_value(self):
        address = ".".join(("10", "1", "2", "3"))  # built here so this file holds no address the scan flags
        lines = [("a.md", 3, "restart botunit by hand"), ("b.md", 9, f"seen from {address}"),
                 ("c.py", 1, "version 3.14.0 is fine")]
        assert pre_push.server_hits(lines, {"service": "botunit"}) == [
            ("a.md", 3, "service"), ("b.md", 9, "an IP address")]

    def test_every_line_of_every_outgoing_commit_message_is_scanned(self):
        log = "\x1eabc1234\nFix the deploy\n\nRestarted botunit by hand.\n\n\x1edef5678\nDocs only\n"
        lines = pre_push.commit_message_lines(log)
        assert lines[0] == ("commit abc1234 message", 1, "Fix the deploy")
        assert pre_push.server_hits(lines, {"service": "botunit"}) == [("commit abc1234 message", 3, "service")]
        assert ("commit def5678 message", 1, "Docs only") in lines

    def test_changed_file_paths_are_scanned(self):
        lines = pre_push.changed_path_lines("src/a.py\nnotes/botunit-restart.md\n")
        assert pre_push.server_hits(lines, {"service": "botunit"}) == [("file path", 0, "service")]

    def test_a_commit_message_from_real_git_output_is_flagged(self, tmp_path):
        import subprocess
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.invalid", "HOME": str(tmp_path), "PATH": os.environ["PATH"]}
        run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, env=env, capture_output=True,  # noqa: E731
                                        text=True, check=True, timeout=20).stdout
        run("init", "-q", "-b", "main")
        (tmp_path / "a.txt").write_text("one\n")
        run("add", "a.txt")
        run("commit", "-q", "-m", "base")
        base = run("rev-parse", "HEAD").strip()
        (tmp_path / "a.txt").write_text("one\ntwo\n")
        run("commit", "-q", "-am", "Tidy up\n\nLogged in as botuser to check.")
        hits = pre_push.server_hits(pre_push.outgoing_lines(run, base), {"bot_user": "botuser"})
        assert len(hits) == 1 and hits[0][0].endswith(" message") and hits[0][1:] == (3, "bot_user")

    def test_documentation_addresses_are_not_flagged(self):
        lines = [("t.py", n, f"host {ip}") for n, ip in enumerate(("192.0.2.1", "198.51.100.4", "203.0.113.7"))]
        assert pre_push.server_hits(lines, {}) == []

    def test_issue_numbers_are_only_reported_in_claude_md(self):
        lines = [("CLAUDE.md", 5, "posted by the second poll (#70), so"), ("CLAUDE.md", 6, "colour &#39; or C#9"),
                 ("README.md", 2, "see #70")]
        assert pre_push.issue_refs(lines) == [(5, "posted by the second poll (#70), so")]

    def test_open_pull_requests_are_listed_oldest_first_with_their_age(self):
        prs = [{"number": 93, "title": "Bump requests", "author": {"login": "app/dependabot"},
                "createdAt": "2026-11-21T09:00:00Z"},
               {"number": 91, "title": "Bump ruff from 0.17.4 to 0.17.5", "author": {"login": "app/dependabot"},
                "createdAt": "2026-11-20T08:00:00Z"}]
        assert pre_push.pr_lines(prs, self.at(22, 13)) == [
            "  #91 Bump ruff from 0.17.4 to 0.17.5 (app/dependabot, 1 d old)",
            "  #93 Bump requests (app/dependabot, 0 d old)"]

    def test_a_pull_request_with_an_odd_shape_is_still_listed(self):
        assert pre_push.pr_lines([{"number": 5, "title": "x"}], self.at(22, 13)) == ["  #5 x (?, age unknown)"]

    def test_a_failing_gh_means_the_list_is_unknown_not_empty(self, monkeypatch):
        failed = type("R", (), {"returncode": 1, "stdout": ""})()
        monkeypatch.setattr(pre_push.subprocess, "run", lambda *a, **kw: failed)
        assert pre_push.open_prs() is None

    def test_gh_output_is_read_as_json(self, monkeypatch):
        ok = type("R", (), {"returncode": 0, "stdout": '[{"number": 91, "title": "t"}]'})()
        monkeypatch.setattr(pre_push.subprocess, "run", lambda *a, **kw: ok)
        assert pre_push.open_prs() == [{"number": 91, "title": "t"}]


class TestFetchNight:
    """tools/fetch_night.sh, run with --dry-run from a copy beside a made-up conf: it prints the one login's
    command line and the files it would copy, and touches no network."""

    SCRIPT = os.path.join(os.path.dirname(__file__), "..", "tools", "fetch_night.sh")

    def _run(self, tmp_path, *args, bot_user=None):
        import shutil
        import subprocess
        (tmp_path / "tools").mkdir(exist_ok=True)
        shutil.copy(self.SCRIPT, tmp_path / "tools" / "fetch_night.sh")
        conf = 'SERVER="someone@host.invalid"\nSERVICE="botunit"\nBOT_DIR="/srv/bot"\n'
        if bot_user:
            conf += f'BOT_USER="{bot_user}"\n'
        (tmp_path / "tools" / "fetch_night.conf").write_text(conf)
        return subprocess.run(["bash", str(tmp_path / "tools" / "fetch_night.sh"), *args, "--dry-run"],
                              capture_output=True, text=True, timeout=20)

    def test_one_night_reads_its_window(self, tmp_path):
        result = self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00")
        assert result.returncode == 0
        command, copies = result.stdout.splitlines()
        assert "~/nightcheck.sh '2026-11-23 23:00' '2026-11-24 06:00' > ~/fetch_night/nightcheck_n1.txt" in command
        assert "$J -u 'botunit' -a --since '2026-11-23 23:00' --until '2026-11-24 06:00' > ~/fetch_night/journal_n1.txt" in command
        assert copies == ("scp <server>:fetch_night/nightcheck_n1.txt <server>:fetch_night/journal_n1.txt into tools/logs/, "
                          "renamed to .log")

    def test_several_nights_go_in_one_login_with_a_file_pair_each(self, tmp_path):
        result = self._run(tmp_path, "a", "2026-11-23 23:00", "2026-11-24 06:00", "--probe",
                           "b", "2026-11-24 15:30", "2026-11-25 05:30", bot_user="botuser")
        assert result.returncode == 0
        command, copies = result.stdout.splitlines()
        assert command.count("~/nightcheck.sh") == 2 and command.count("$J -u") == 2
        assert "--since '2026-11-24 15:30' --until '2026-11-25 05:30' > ~/fetch_night/journal_b.txt" in command
        for name in ("nightcheck_a", "journal_a", "nightcheck_b", "journal_b", "goal_probe_server"):
            assert f"<server>:fetch_night/{name}.txt" in copies

    def test_each_run_empties_its_own_folder_on_the_server_first(self, tmp_path):
        command = self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00").stdout
        assert command.split("; ")[:5] == ['ssh -t <server> "set -eo pipefail', "umask 077", "mkdir -p ~/fetch_night",
                                           "chmod 700 ~/fetch_night", "rm -f ~/fetch_night/*"]
        assert "rm -rf" not in command

    def test_the_journal_is_read_without_sudo_only_by_a_login_that_may(self, tmp_path):
        command = self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00").stdout
        assert "if id -nG | grep -qwE 'systemd-journal|adm'; then J=journalctl; else J='sudo journalctl'; fi" in command

    @pytest.mark.parametrize("flag", ["--probe", "--sampler"])
    def test_a_probe_log_without_a_bot_user_is_refused_not_copied_as_root(self, tmp_path, flag):
        result = self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00", flag)
        assert result.returncode == 2 and "need BOT_USER" in result.stderr and result.stdout == ""

    def test_a_probe_log_is_read_only_as_the_bot_user_with_a_cap_and_a_time_limit(self, tmp_path):
        command = self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00", "--sampler",
                            bot_user="botuser").stdout
        assert (f"timeout 300 sudo -n -u 'botuser' cat '/srv/bot/tools/logs/liiga_sampler.log' "
                f"| head -c {100 * 1024 * 1024} > ~/fetch_night/liiga_sampler_server.txt") in command
        assert "sudo cp" not in command and "chown" not in command  # never as root: the bot owns the file

    @pytest.mark.parametrize("args", [
        ("n1", "2026-11-23 23:00"),                                   # not a whole window
        ("n1", "2026-11-23 23:00", "2026-11-24 06:00", "n2"),         # a second window cut short
        ("n;1", "2026-11-23 23:00", "2026-11-24 06:00"),              # a name that is not a plain word
        ("n1", "2026-11-23 23:00'", "2026-11-24 06:00"),              # a time with a quote in it
        ("n1", "2026-11-23 23:00", "2026-11-24 06:00", "--bogus"),
    ])
    def test_malformed_arguments_are_refused(self, tmp_path, args):
        result = self._run(tmp_path, *args)
        assert result.returncode == 2 and result.stdout == ""

    @pytest.mark.parametrize("line,word", [('SERVICE="bot\'unit"', "SERVICE"), ('BOT_DIR="srv/bot"', "BOT_DIR"),
                                            ('BOT_DIR="/srv/bot dir"', "BOT_DIR")])
    def test_a_service_or_checkout_value_that_could_break_the_command_is_refused(self, tmp_path, line, word):
        self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00")  # writes the script and a good conf
        conf = tmp_path / "tools" / "fetch_night.conf"
        conf.write_text(conf.read_text() + line + "\n")
        import subprocess
        result = subprocess.run(["bash", str(tmp_path / "tools" / "fetch_night.sh"), "n1", "2026-11-23 23:00",
                                 "2026-11-24 06:00", "--dry-run"], capture_output=True, text=True, timeout=20)
        assert result.returncode == 2 and word in result.stderr and result.stdout == ""

    def test_a_bot_user_that_is_not_a_user_name_is_refused(self, tmp_path):
        result = self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00", bot_user="x'; rm")
        assert result.returncode == 2 and "BOT_USER" in result.stderr

    def test_the_database_copy_alone_needs_no_night(self, tmp_path):
        result = self._run(tmp_path, "--db", bot_user="botuser")
        assert result.returncode == 0, result.stderr
        command, copy = result.stdout.splitlines()
        assert ("if ! timeout 300 sudo -n -u 'botuser' cat '/srv/bot/tools/backups/kukistibot-latest.sqlite3' "
                f"| head -c {100 * 1024 * 1024} > ~/fetch_night/kukistibot_server.sqlite3; "
                "then : > ~/fetch_night/kukistibot_server.sqlite3; fi") in command
        assert "nightcheck" not in command and "journalctl -u" not in command
        assert copy == "scp <server>:fetch_night/kukistibot_server.sqlite3 into tools/backups/kukistibot-<today, UTC>.sqlite3"

    def test_the_database_copy_goes_in_the_same_login_as_the_nights(self, tmp_path):
        result = self._run(tmp_path, "n1", "2026-11-23 23:00", "2026-11-24 06:00", "--db", bot_user="botuser")
        command, logs, copy = result.stdout.splitlines()
        assert command.count("ssh -t") == 1 and "journal_n1.txt" in command and "kukistibot_server.sqlite3" in command
        assert "journal_n1.txt" in logs and "kukistibot_server" not in logs and "tools/backups/" in copy

    def test_the_database_copy_without_a_bot_user_is_refused(self, tmp_path):
        result = self._run(tmp_path, "--db")
        assert result.returncode == 2 and "need BOT_USER" in result.stderr and result.stdout == ""

    def test_no_night_and_no_database_is_refused(self, tmp_path):
        assert self._run(tmp_path, bot_user="botuser").returncode == 2

    def _fetch(self, tmp_path, served, *args):
        """A real run (not --dry-run) with stand-ins for ssh and scp: scp copies the files in `served`
        ({name: bytes}) into tools/logs/, as the real one would from the server's folder."""
        import shutil
        import subprocess
        self._run(tmp_path, "--db", bot_user="botuser")  # writes the script and the conf
        server, bin_dir = tmp_path / "server", tmp_path / "bin"
        server.mkdir(exist_ok=True)
        bin_dir.mkdir(exist_ok=True)
        for name, content in served.items():
            (server / name).write_bytes(content)
        (bin_dir / "ssh").write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / "scp").write_text(f'#!/bin/sh\nfor a in "$@"; do last=$a; done\n'
                                     f'for a in "$@"; do [ "$a" = "$last" ] || cp "{server}/${{a##*/}}" "$last"; done\n')
        for tool in ("ssh", "scp"):
            (bin_dir / tool).chmod(0o755)
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
        bash = shutil.which("bash", path="/bin") or "bash"  # macOS's own bash 3.2 where there is one
        return subprocess.run([bash, str(tmp_path / "tools" / "fetch_night.sh"), *args], capture_output=True,
                              text=True, timeout=20, env=env, cwd=tmp_path)

    def test_a_fetched_database_copy_is_kept_under_todays_date_for_the_owner_only(self, tmp_path):
        result = self._fetch(tmp_path, {"kukistibot_server.sqlite3": b"SQLite format 3\x00rest"}, "--db")
        assert result.returncode == 0, result.stderr
        today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        copy = tmp_path / "tools" / "backups" / f"kukistibot-{today}.sqlite3"
        assert copy.read_bytes() == b"SQLite format 3\x00rest" and (copy.stat().st_mode & 0o777) == 0o600
        assert ((tmp_path / "tools" / "backups").stat().st_mode & 0o777) == 0o700
        assert not (tmp_path / "tools" / "logs" / "kukistibot_server.sqlite3").exists()

    def test_an_empty_copy_means_none_on_the_server_yet_and_the_nights_still_arrive(self, tmp_path):
        served = {"kukistibot_server.sqlite3": b"", "nightcheck_n1.txt": b"ok\n", "journal_n1.txt": b"a\nb\n"}
        result = self._fetch(tmp_path, served, "n1", "2026-11-23 23:00", "2026-11-24 06:00", "--db")
        assert result.returncode == 0, result.stderr
        assert "no database copy on the server yet" in result.stdout
        assert (tmp_path / "tools" / "logs" / "journal_n1.log").read_text() == "a\nb\n"
        assert not (tmp_path / "tools" / "backups").exists()

    def test_a_copy_that_is_not_sqlite_is_not_saved(self, tmp_path):
        result = self._fetch(tmp_path, {"kukistibot_server.sqlite3": b"<html>error</html>"}, "--db")
        assert result.returncode == 1 and "not an SQLite file" in result.stderr
        assert not (tmp_path / "tools" / "backups").exists()

    def test_the_newest_thirty_copies_stay_on_the_mac(self, tmp_path):
        backups = tmp_path / "tools" / "backups"
        backups.mkdir(parents=True)
        for day in range(1, 36):
            (backups / f"kukistibot-2026-{1 + day // 29:02d}-{1 + day % 28:02d}.sqlite3").write_text("old")
        (backups / "keep-me.txt").write_text("not a copy")
        result = self._fetch(tmp_path, {"kukistibot_server.sqlite3": b"SQLite format 3\x00new"}, "--db")
        assert result.returncode == 0, result.stderr
        dated = sorted(p.name for p in backups.glob("kukistibot-*.sqlite3"))
        assert len(dated) == 30 and dated[-1].startswith("kukistibot-20")
        today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        assert f"kukistibot-{today}.sqlite3" in dated and (backups / "keep-me.txt").exists()


class TestAutoFetch:
    """tools/auto_fetch.py: which nights the morning job fetches, and with which windows and flags."""

    UTC = datetime.timezone.utc

    def _at(self, day, hh, mm=0):
        return datetime.datetime(2026, 11, day, hh, mm, tzinfo=self.UTC)

    def test_no_games_is_no_night(self):
        assert auto_fetch.night_window(datetime.date(2026, 11, 26), [], []) is None

    def test_a_liiga_evening_gets_an_hour_before_and_two_after_the_end(self):
        night = auto_fetch.night_window(datetime.date(2026, 11, 26), [self._at(26, 16, 30)], [])
        assert night == auto_fetch.Night("2026-11-26_liiga", self._at(26, 15, 30), self._at(26, 21, 30), False, False)

    def test_a_late_nhl_slate_ends_at_the_cutoff_when_the_games_allow(self):
        nhl = [self._at(27, 0), self._at(27, 2)]  # last end 05:00, +2 h would be 07:00
        night = auto_fetch.night_window(datetime.date(2026, 11, 26), [], nhl)
        assert (night.name, night.start, night.end) == ("2026-11-26_nhl", self._at(26, 23), self._at(27, 6))

    def test_a_game_ending_past_the_cutoff_still_gets_half_an_hour(self):
        night = auto_fetch.night_window(datetime.date(2026, 11, 26), [], [self._at(27, 3, 30)])
        assert night.end == self._at(27, 7)  # ends 06:30, so 07:00 rather than 06:00

    def test_both_leagues_make_one_window_and_the_probe_flags_follow_the_server_rule(self):
        liiga = [self._at(26, 16, 30)] * auto_fetch.LIIGA_MIN_GAMES
        nhl = [self._at(27, 0)] * auto_fetch.NHL_MIN_GAMES
        night = auto_fetch.night_window(datetime.date(2026, 11, 26), liiga, nhl)
        assert night.name == "2026-11-26" and night.probe and night.sampler
        smaller = auto_fetch.night_window(datetime.date(2026, 11, 26), liiga[1:], nhl[1:])
        assert not smaller.probe and not smaller.sampler

    def test_the_nights_after_the_newest_journal_up_to_yesterday(self):
        today = datetime.date(2026, 11, 27)
        assert auto_fetch.nights_to_check(today, datetime.date(2026, 11, 25)) == [datetime.date(2026, 11, 26)]
        assert auto_fetch.nights_to_check(today, datetime.date(2026, 11, 26)) == []
        assert len(auto_fetch.nights_to_check(today, None)) == auto_fetch.MAX_NIGHTS
        assert auto_fetch.nights_to_check(today, datetime.date(2026, 10, 1))[0] == datetime.date(2026, 11, 20)

    def test_the_newest_journal_is_read_from_the_file_names(self):
        names = ["journal_2026-11-23_nhl.log", "journal_2026-11-25.log", "nightcheck_2026-11-26.log",
                 "goal_probe_server.log", "journal_test.log"]
        assert auto_fetch.last_fetched(names) == datetime.date(2026, 11, 25)
        assert auto_fetch.last_fetched(["goal_probe_server.log"]) is None

    def test_a_half_fetched_journal_does_not_count(self):
        """A fetch that stops before fetch_night.sh renames its copies leaves journal_NAME.txt behind."""
        names = ["journal_2026-12-19.log", "journal_2026-12-20_nhl.txt", "nightcheck_2026-12-20_nhl.txt"]
        assert auto_fetch.last_fetched(names) == datetime.date(2026, 12, 19)

    def test_every_night_goes_in_one_fetch_with_the_flags_once(self):
        a = auto_fetch.Night("2026-11-24", self._at(24, 15, 30), self._at(25, 6), False, True)
        b = auto_fetch.Night("2026-11-25", self._at(25, 15, 30), self._at(26, 6, 30), True, False)
        assert auto_fetch.fetch_args([a, b]) == ["2026-11-24", "2026-11-24 15:30", "2026-11-25 06:00",
                                                 "2026-11-25", "2026-11-25 15:30", "2026-11-26 06:30",
                                                 "--probe", "--sampler"]

    def _main(self, monkeypatch, tmp_path, schedules, now, journals=("journal_2026-11-24.log",)):
        for name in journals:
            (tmp_path / name).write_text("")
        monkeypatch.setattr(auto_fetch, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(auto_fetch, "starts_on", lambda night, liiga, nhl: schedules.get(night, ([], [])))
        calls = []
        code = auto_fetch.main([], now=now, run=lambda cmd: calls.append(cmd) or type("R", (), {"returncode": 0})(),
                               sleep=self.waits.append)
        return code, calls

    @pytest.fixture(autouse=True)
    def _no_real_waits(self, monkeypatch):
        self.waits = []
        # The nights' tests: today's database copy is already here, so only the nights are fetched.
        monkeypatch.setattr(auto_fetch, "database_copy_wanted", lambda now: False)

    def test_the_database_copy_is_wanted_until_todays_is_here(self, monkeypatch, tmp_path):
        monkeypatch.undo()
        monkeypatch.setattr(auto_fetch, "BACKUP_DIR", str(tmp_path))
        (tmp_path / "kukistibot-2026-11-26.sqlite3").write_text("")
        assert auto_fetch.database_copy_wanted(self._at(27, 7, 30))
        (tmp_path / "kukistibot-2026-11-27.sqlite3").write_text("")
        assert not auto_fetch.database_copy_wanted(self._at(27, 7, 30))

    def test_the_database_copy_rides_along_with_the_nights(self, monkeypatch, tmp_path):
        monkeypatch.setattr(auto_fetch, "database_copy_wanted", lambda now: True)
        schedules = {datetime.date(2026, 11, 25): ([self._at(25, 16, 30)], [])}
        code, calls = self._main(monkeypatch, tmp_path, schedules, self._at(27, 7, 30))
        assert code == 0 and len(calls) == 1 and calls[0][1] == "2026-11-25_liiga" and calls[0][-1] == "--db"

    def test_a_morning_without_games_still_fetches_the_database_copy(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(auto_fetch, "database_copy_wanted", lambda now: True)
        code, calls = self._main(monkeypatch, tmp_path, {}, self._at(27, 7, 30))
        assert code == 0 and [call[1:] for call in calls] == [["--db"]]
        assert "the database copy" in capsys.readouterr().out

    def test_a_journal_name_with_an_impossible_date_is_ignored(self):
        assert auto_fetch.last_fetched(["journal_2026-13-01.log", "journal_2026-11-24.log"]) == datetime.date(2026, 11, 24)

    def test_an_odd_feed_value_stops_before_later_nights_without_a_traceback(self, monkeypatch, tmp_path, capsys):
        (tmp_path / "journal_2026-11-24.log").write_text("")
        monkeypatch.setattr(auto_fetch, "LOG_DIR", str(tmp_path))
        def broken(night, liiga, nhl):
            if night == datetime.date(2026, 11, 25):
                raise OverflowError("date value out of range")
            return [self._at(26, 16)], []
        monkeypatch.setattr(auto_fetch, "starts_on", broken)
        calls = []
        assert auto_fetch.main([], now=self._at(27, 7, 30), run=calls.append) == 0 and calls == []
        assert "2026-11-25: could not work out the night (OverflowError" in capsys.readouterr().out

    def test_main_fetches_the_finished_nights_in_one_call(self, monkeypatch, tmp_path):
        schedules = {datetime.date(2026, 11, 25): ([self._at(25, 16, 30)], [self._at(26, 0)])}
        code, calls = self._main(monkeypatch, tmp_path, schedules, self._at(27, 7, 30))
        assert code == 0 and len(calls) == 1
        assert calls[0][1:] == ["2026-11-25", "2026-11-25 15:30", "2026-11-26 05:00"]  # 11-26 had no games

    def test_main_fetches_nothing_on_a_morning_without_games(self, monkeypatch, tmp_path):
        assert self._main(monkeypatch, tmp_path, {}, self._at(27, 7, 30)) == (0, [])

    def test_a_night_not_over_yet_and_the_nights_after_it_wait(self, monkeypatch, tmp_path):
        schedules = {datetime.date(2026, 11, 25): ([], [self._at(26, 3)])}  # its window ends 06:30
        code, calls = self._main(monkeypatch, tmp_path, schedules, self._at(26, 6))
        assert calls == []

    def test_an_unreadable_schedule_stops_before_later_nights(self, monkeypatch, tmp_path):
        schedules = {datetime.date(2026, 11, 25): None, datetime.date(2026, 11, 26): ([self._at(26, 16)], [])}
        assert self._main(monkeypatch, tmp_path, schedules, self._at(27, 7, 30)) == (0, [])

    def _flaky(self, monkeypatch, tmp_path, failures):
        """main() with schedules that cannot be read for the first `failures` reads, then can."""
        (tmp_path / "journal_2026-11-24.log").write_text("")
        monkeypatch.setattr(auto_fetch, "LOG_DIR", str(tmp_path))
        reads = []
        def starts_on(night, liiga, nhl):
            reads.append(night)
            if len(reads) <= failures:
                return None
            return ([self._at(25, 16, 30)], []) if night == datetime.date(2026, 11, 25) else ([], [])
        monkeypatch.setattr(auto_fetch, "starts_on", starts_on)
        calls = []
        code = auto_fetch.main([], now=self._at(27, 7, 30), sleep=self.waits.append,
                               run=lambda cmd: calls.append(cmd) or type("R", (), {"returncode": 0})())
        return code, calls, reads

    def test_a_schedule_unreadable_at_wake_is_read_again_after_the_wait(self, monkeypatch, tmp_path, capsys):
        # 2026-11-28: the run at wake started before the network was up
        code, calls, reads = self._flaky(monkeypatch, tmp_path, failures=1)
        assert code == 0 and len(calls) == 1 and calls[0][1] == "2026-11-25_liiga"
        assert self.waits == [auto_fetch.RETRY_WAIT_SECONDS] and reads[:2] == [datetime.date(2026, 11, 25)] * 2
        assert "2026-11-25: a schedule could not be read, trying again in 120 s" in capsys.readouterr().out

    def test_still_unreadable_after_the_wait_leaves_the_night_for_the_next_run(self, monkeypatch, tmp_path, capsys):
        code, calls, reads = self._flaky(monkeypatch, tmp_path, failures=2)
        assert (code, calls, len(reads), len(self.waits)) == (0, [], 2, 1)
        assert "2026-11-25: a schedule could not be read, left for the next run" in capsys.readouterr().out

    def test_one_wait_per_run_however_many_nights(self, monkeypatch, tmp_path):
        # the first night reads on the retry, the second fails: no second wait, the second night waits a day
        (tmp_path / "journal_2026-11-24.log").write_text("")
        monkeypatch.setattr(auto_fetch, "LOG_DIR", str(tmp_path))
        answers = iter([None, ([self._at(25, 16, 30)], []), None])
        monkeypatch.setattr(auto_fetch, "starts_on", lambda night, liiga, nhl: next(answers))
        calls = []
        auto_fetch.main([], now=self._at(27, 7, 30), sleep=self.waits.append,
                        run=lambda cmd: calls.append(cmd) or type("R", (), {"returncode": 0})())
        assert self.waits == [auto_fetch.RETRY_WAIT_SECONDS] and calls[0][1:] == ["2026-11-25_liiga", "2026-11-25 15:30",
                                                                                  "2026-11-25 21:30"]

    def test_a_readable_morning_does_not_wait(self, monkeypatch, tmp_path):
        self._main(monkeypatch, tmp_path, {}, self._at(27, 7, 30))
        assert self.waits == []


class TestGoalCheck:
    """tools/goal_check.py: posted GOAL lines against the official play-by-play (#100)."""

    HOME, AWAY = "Carolina Hurricanes", "Florida Panthers"

    def _journal(self, *messages, day=27):
        return [f"Nov {day} 22:{i:02d}:00 host python3[1]: > PRIVMSG #nhl.fi :{m}" for i, m in enumerate(messages)]

    def _goal_line(self, h, a, clock, period, team, scorer):
        return f"GOAL: {self.HOME} {h}-{a} {self.AWAY} {clock} {period} | {team} \u2014 {scorer} (assists: Y Z)"

    def _entries(self, *messages):
        from journal_report import parse_journal
        return parse_journal(self._journal(*messages), 2026)

    def _official(self, h, a, clock, period, team, scorer):
        return {"team": team, "h": h, "a": a, "clock": clock, "period": period, "scorer": scorer}

    def _posted(self, h, a, clock, period, team, scorer):
        return {"team": team, "h": h, "a": a, "clock": clock, "period": period, "scorer": scorer}

    # -- which lines stood -------------------------------------------------------------------

    def test_a_no_goal_line_takes_back_its_goal(self):
        entries = self._entries(
            self._goal_line(0, 1, "11:51", "1st", self.AWAY, "A B"),
            self._goal_line(0, 2, "04:18", "3rd", self.AWAY, "C D"),
            f"NO GOAL: {self.HOME} 0-1 {self.AWAY} 04:18 3rd | C D ({self.AWAY}) was disallowed (offside challenge)")
        goals = goal_check.posted_goals(entries)[("#nhl.fi", self.HOME, self.AWAY)]
        assert [g["scorer"] for g in goals] == ["A B"] and goals[0]["team"] == self.AWAY

    def test_shootout_goals_are_left_out(self):
        entries = self._entries(f"GOAL: {self.HOME} 2-2 {self.AWAY} SO 0-1 | {self.AWAY} \u2014 E F")
        assert goal_check.posted_goals(entries) == {}

    # -- the comparison ------------------------------------------------------------------------

    def test_a_right_line_is_ok_and_a_second_or_two_off_still_is(self):
        rows, never = goal_check.compare([self._posted(0, 2, "04:36", "3rd", self.AWAY, "C D")],
                                         [self._official(0, 2, "04:38", "3rd", self.AWAY, "C D")])
        assert [r[0] for r in rows] == ["ok"] and never == []

    def test_the_2026_11_27_line_differs_in_scorer_and_clock(self):
        rows, _ = goal_check.compare([self._posted(0, 2, "04:18", "3rd", self.AWAY, "Albert Johansson")],
                                     [self._official(0, 2, "04:37", "3rd", self.AWAY, "Alex DeBrincat")])
        assert rows[0][0] == "scorer+clock"

    def test_a_clock_off_by_more_than_the_tolerance_differs(self):
        rows, _ = goal_check.compare([self._posted(4, 3, "15:58", "3rd", self.HOME, "G H")],
                                     [self._official(4, 3, "16:02", "3rd", self.HOME, "G H")])
        assert rows[0][0] == "clock"

    def test_a_renumbered_goal_is_matched_by_team_period_and_clock(self):
        # posted at 0-3 before an earlier goal was disallowed; officially it is 0-2
        rows, never = goal_check.compare([self._posted(0, 3, "10:00", "2nd", self.AWAY, "C D")],
                                         [self._official(0, 2, "10:01", "2nd", self.AWAY, "C D")])
        assert rows[0][0] == "ok" and never == []

    def test_no_match_and_never_posted_are_both_reported(self):
        rows, never = goal_check.compare([self._posted(0, 3, "10:00", "2nd", self.AWAY, "C D")],
                                         [self._official(0, 2, "12:00", "2nd", self.AWAY, "C D"),
                                          self._official(1, 2, "13:00", "2nd", self.HOME, "G H")])
        assert rows[0][0] == "unmatched" and rows[0][2] is None and len(never) == 2

    def test_each_official_goal_matches_one_posted_goal_only(self):
        posted = [self._posted(0, 1, "05:00", "1st", self.AWAY, "C D"), self._posted(0, 1, "05:00", "1st", self.AWAY, "C D")]
        rows, _ = goal_check.compare(posted, [self._official(0, 1, "05:00", "1st", self.AWAY, "C D")])
        assert [r[0] for r in rows] == ["ok", "unmatched"]

    # -- the official side, as the bot writes it ----------------------------------------------------

    def _pbp(self, *plays):
        from tests.nhl_test_helpers import make_pbp, roster_spot
        return make_pbp(plays=list(plays), roster=[roster_spot(1, "Alex", "DeBrincat"), roster_spot(2, "Al", "Jo")])

    def test_official_goals_use_the_bots_team_names_period_labels_and_names(self):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play
        pbp = self._pbp(goal_play(event_id=8, period_number=3, time_in_period="04:37", scoring_player_id=1,
                                  event_owner_team_id=20, home_score=0, away_score=2),
                        goal_play(event_id=9, period_number=5, period_type="SO", scoring_player_id=2,
                                  event_owner_team_id=10, home_score=0, away_score=2))
        assert goal_check.official_goals(NHLCommand(), pbp) == [
            {"team": self.AWAY, "h": 0, "a": 2, "period": "3rd", "clock": "04:37", "scorer": "Alex DeBrincat"}]

    # -- the fetching and the report --------------------------------------------------------------

    def test_check_matches_games_by_team_names_and_counts_failed_fetches(self):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play
        pbp = self._pbp(goal_play(event_id=8, period_number=3, time_in_period="04:37", scoring_player_id=1,
                                  event_owner_team_id=20, home_score=0, away_score=2))
        command = NHLCommand()
        dates = []
        command._fetch_scores = lambda date: dates.append(date) or {1: {}, 2: {}}
        command._fetch_concurrently = lambda ids, fn: {1: pbp, 2: None}
        entries = self._entries(self._goal_line(0, 2, "04:18", "3rd", self.AWAY, "Al Jo"),
                                "GOAL: Lukko 1-0 Jukurit 00:38 1st | Lukko \u2014 Felix Robert")
        results, unfetched = goal_check.check(entries, command)
        assert dates == ["2026-11-27"] and unfetched == 1
        assert list(results) == [("#nhl.fi", self.HOME, self.AWAY)]  # the Liiga line is left out
        text = goal_check.render(results, unfetched)
        assert "scorer+clock: posted 0-2 04:18 3rd Al Jo; official 0-2 04:37 3rd Alex DeBrincat" in text
        assert "1 game(s) whose play-by-play could not be fetched" in text
        assert text.endswith("Summary: 1 goal(s) posted in 1 game(s): 0 as official, 1 scorer differs, 1 clock "
                             "differs, 0 no official match; 0 official goal(s) never posted\n")

    def test_the_same_teams_on_two_dates_are_told_apart_by_start_time(self):
        """2026-12-19/20: a late goal pulled in the next Eastern date, where the same two teams met again; the
        later game replaced the night's own and every goal of it read as wrong."""
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play
        tonight = self._pbp(goal_play(event_id=8, period_number=1, time_in_period="06:04", scoring_player_id=1,
                                      event_owner_team_id=20, home_score=0, away_score=1))
        tonight["startTimeUTC"] = "2026-11-27T22:00:00Z"
        tomorrow = self._pbp(goal_play(event_id=8, period_number=1, time_in_period="09:54", scoring_player_id=2,
                                       event_owner_team_id=20, home_score=0, away_score=1))
        tomorrow["startTimeUTC"] = "2026-11-28T22:00:00Z"
        command = NHLCommand()
        command._fetch_scores = lambda date: {1: {}, 2: {}}
        for order in ({2: tomorrow, 1: tonight}, {1: tonight, 2: tomorrow}):
            command._fetch_concurrently = lambda ids, fn, order=order: order
            entries = self._entries(self._goal_line(0, 1, "06:04", "1st", self.AWAY, "Alex DeBrincat"))
            results, _ = goal_check.check(entries, command)
            rows, never = results[("#nhl.fi", self.HOME, self.AWAY)]
            assert [r[0] for r in rows] == ["ok"] and never == []

    def test_pick_game_without_a_fitting_start(self):
        utc = datetime.timezone.utc
        at = datetime.datetime(2026, 11, 27, 22, tzinfo=utc)
        later, latest = at + datetime.timedelta(days=1), at + datetime.timedelta(days=2)
        assert goal_check.pick_game([(latest, "b"), (later, "a")], at) == "a"  # none started yet: the earliest
        assert goal_check.pick_game([(None, "a"), (None, "b")], at) == "a"
        assert goal_check.pick_game([(None, "a"), (at, "b")], later) == "b"

    def test_a_goal_after_midnight_utc_is_on_the_previous_eastern_date(self):
        entries = self._entries(self._goal_line(0, 1, "01:00", "1st", self.AWAY, "A B"))
        entries[0]["ts"] = datetime.datetime(2026, 11, 28, 3, 0)
        assert goal_check.eastern_dates(entries) == [datetime.date(2026, 11, 27)]

    def test_main_needs_one_journal(self, capsys):
        assert goal_check.main([]) == 2 and "usage:" in capsys.readouterr().err

    def test_the_report_lists_no_match_and_never_posted(self):
        posted = self._posted(0, 3, "10:00", "2nd", self.AWAY, "C D")
        never = self._official(1, 2, "13:00", "2nd", self.HOME, "G H")
        right = self._posted(0, 1, "05:00", "1st", self.AWAY, "Right One")
        rows = [("ok", right, right), ("unmatched", posted, None)]
        text = goal_check.render({("#nhl.fi", self.HOME, self.AWAY): (rows, [never])})
        assert "Right One" not in text and "2 goal(s) posted in 1 game(s): 1 as official" in text
        assert f"no official match: 0-3 10:00 2nd C D ({self.AWAY})" in text
        assert f"never posted: 1-2 13:00 2nd G H ({self.HOME})" in text
        assert "1 no official match; 1 official goal(s) never posted" in text

    def test_a_clock_that_cannot_be_read_differs_and_is_never_matched_nearby(self):
        assert goal_check.clock_seconds("soon") is None and goal_check.clock_seconds(None) is None
        rows, _ = goal_check.compare([self._posted(0, 1, None, "1st", self.AWAY, "C D")],
                                     [self._official(0, 1, "05:00", "1st", self.AWAY, "C D")])
        assert rows[0][0] == "clock"

    def test_main_reads_the_journal_with_its_year(self, monkeypatch, tmp_path, capsys):
        path = tmp_path / "journal.log"
        path.write_text("\n".join(self._journal(self._goal_line(0, 1, "05:00", "1st", self.AWAY, "C D"))) + "\n")
        seen = []
        monkeypatch.setattr(goal_check, "check", lambda entries, command: seen.append(entries) or ({}, 0))
        assert goal_check.main([str(path), "--year", "2025"]) == 0
        assert seen[0][0]["ts"].year == 2025 and "Summary: 0 goal(s) posted" in capsys.readouterr().out


def test_untappd_probe_scrub_replaces_every_secret_and_skips_empty_ones():
    assert untappd_probe.scrub("id=abc&secret=xyz", ("abc", "xyz", None, "")) == "id=<redacted>&secret=<redacted>"


def test_untappd_probe_shape_walks_dicts_and_the_first_list_item():
    reply = {"meta": {"code": 200}, "items": [{"beer": {"bid": 1, "beer_name": "K" * 70}}, {"x": 1}],
             "empty": [], "none": None}
    lines = untappd_probe.shape(reply)
    assert lines == [
        "meta: dict (1 keys)",
        "meta.code: int = 200",
        "items: list (2 items)",
        "items[]: dict (1 keys)",
        "items[].beer: dict (2 keys)",
        "items[].beer.bid: int = 1",
        "items[].beer.beer_name: str = " + "K" * 60 + "...",
        "empty: list (0 items)",
        "none: NoneType",
    ]


def test_untappd_probe_shape_without_values_prints_types_only():
    assert untappd_probe.shape({"user": {"user_name": "someone"}}, with_values=False) == [
        "user: dict (1 keys)", "user.user_name: str"]


def test_untappd_probe_first_beer_id_tolerates_other_shapes():
    hit = {"response": {"beers": {"items": [{"beer": {"bid": 4499}}]}}}
    assert untappd_probe.first_beer_id(hit) == 4499
    assert untappd_probe.first_beer_id({"response": {"beers": {"items": []}}}) is None
    assert untappd_probe.first_beer_id({"response": []}) is None
    assert untappd_probe.first_beer_id(None) is None


def test_untappd_probe_without_keys_makes_no_call(monkeypatch, capsys):
    monkeypatch.delenv("UNTAPPD_CLIENT_ID", raising=False)
    monkeypatch.delenv("UNTAPPD_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(untappd_probe.requests.Session, "get",
                        lambda *a, **k: pytest.fail("no request without keys"))
    assert untappd_probe.main([]) == 2
    assert "must be set" in capsys.readouterr().out


def test_untappd_probe_never_prints_the_key_or_user_from_a_failed_request(monkeypatch, capsys):
    monkeypatch.setenv("UNTAPPD_CLIENT_ID", "the-id")
    monkeypatch.setenv("UNTAPPD_CLIENT_SECRET", "the-secret")
    calls = []

    def failing_get(self, url, params=None, timeout=None, allow_redirects=True):
        assert allow_redirects is False, "a redirect would re-send the key in the query string"
        calls.append(url)
        assert len(calls) <= 4, "at most four calls"
        raise untappd_probe.requests.ConnectionError(
            f"{url}?client_id={params['client_id']}&client_secret={params['client_secret']}")

    monkeypatch.setattr(untappd_probe.requests.Session, "get", failing_get)
    assert untappd_probe.main(["--user", "somebody"]) == 0
    out = capsys.readouterr().out
    assert "request failed" in out
    for secret in ("the-id", "the-secret", "somebody"):
        assert secret not in out
    assert len(calls) == 3  # search, trending, user feed: no beer info without a hit
