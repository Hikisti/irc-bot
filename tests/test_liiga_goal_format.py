from unittest.mock import MagicMock

from irc_format import BOLD, RESET
from tests.test_liiga_command import goal_event, make_game


class TestShootoutWinningShot:
    """Issue #38: the feed's score on the shootout's winning shot is the tie from before the shootout; the line
    gives the result after the shot, like the FINAL: line."""

    def _game(self, **kw):
        game = make_game(home="Ässät", away="HPK", ended=True, **kw)
        game["periods"] += [{"index": 4, "startTime": 3600, "endTime": 3900}, {"index": 5, "startTime": 3900, "endTime": 3900}]
        return game

    def _line(self, liiga_command, side, **event):
        return liiga_command._format_goal(self._game(), side, goal_event(period=5, game_time=3900, **event))

    def test_the_away_teams_winning_shot_adds_its_goal(self, liiga_command):
        line = self._line(liiga_command, "awayTeam", home_score=2, away_score=2, tags=["VL"])
        assert f"{BOLD}Ässät 2-3 HPK{RESET} 00:00 SO | HPK" in line

    def test_the_home_teams_winning_shot_adds_its_goal(self, liiga_command):
        line = self._line(liiga_command, "homeTeam", home_score=1, away_score=1, tags=["VL"])
        assert f"{BOLD}Ässät 2-1 HPK{RESET}" in line

    def test_a_shootout_event_without_the_winning_shot_tag_is_unchanged(self, liiga_command):
        line = self._line(liiga_command, "awayTeam", home_score=2, away_score=2, tags=[])
        assert f"{BOLD}Ässät 2-2 HPK{RESET}" in line

    def test_a_winning_shot_whose_score_already_has_the_goal_is_left_alone(self, liiga_command):
        line = self._line(liiga_command, "awayTeam", home_score=2, away_score=3, tags=["VL"])
        assert f"{BOLD}Ässät 2-3 HPK{RESET}" in line

    def test_a_winning_shot_without_numeric_scores_is_left_alone(self, liiga_command):
        event = goal_event(period=5, game_time=3900, tags=["VL"])
        del event["homeTeamScore"], event["awayTeamScore"]
        assert f"{BOLD}Ässät ?-? HPK{RESET}" in liiga_command._format_goal(self._game(), "awayTeam", event)

    def test_the_result_matches_the_final_line_of_the_same_game(self, liiga_command):
        game = self._game(home_goals=[goal_event(home_score=1, away_score=0), goal_event(home_score=2, away_score=1)],
                          away_goals=[goal_event(home_score=1, away_score=1), goal_event(home_score=2, away_score=2),
                                      goal_event(period=5, game_time=3900, home_score=2, away_score=2, tags=["VL"])])
        game["homeTeam"]["goals"], game["awayTeam"]["goals"] = 2, 3
        bot = MagicMock()
        liiga_command._announce_end(bot, "#chan", game)
        final = bot.send_message.call_args[0][1]
        assert "Ässät 2-3 HPK" in final
        assert "Ässät 2-3 HPK" in liiga_command._format_goal(game, "awayTeam", game["awayTeam"]["goalEvents"][-1])


class TestFormatClock:
    def test_computes_elapsed_time_into_the_period(self, liiga_command):
        game = make_game()  # periods: index 1 starts at 0, index 2 at 1200, index 3 at 2400
        event = goal_event(period=2, game_time=1325)  # 125s into period 2
        assert liiga_command._format_clock(game, event) == "02:05"

    def test_missing_game_time_returns_empty_string(self, liiga_command):
        game = make_game()
        event = goal_event(period=1)
        del event["gameTime"]
        assert liiga_command._format_clock(game, event) == ""

    def test_missing_period_returns_empty_string(self, liiga_command):
        game = make_game()
        event = goal_event(game_time=125)
        del event["period"]
        assert liiga_command._format_clock(game, event) == ""

    def test_unmatched_period_defaults_start_to_zero(self, liiga_command):
        game = make_game()
        event = goal_event(period=99, game_time=45)  # no periods entry has index 99
        assert liiga_command._format_clock(game, event) == "00:45"
