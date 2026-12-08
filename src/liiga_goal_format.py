"""The Liiga tracker's GOAL line, split out of liiga_command.py: the line itself, its tags and assists, the
score after a shootout's winning shot, and the clock within the period."""
from irc_format import BOLD, RESET, GREEN, prefix as irc_prefix


class LiigaGoalFormatMixin:
    """How the Liiga tracker words a goal. Mixed into LiigaCommand, whose team helpers and PERIOD_LABELS it
    uses."""

    GOAL_PREFIX = irc_prefix("GOAL:", GREEN)

    def _format_goal(self, game, side, event) -> str:
        home = self._team_name(game, "homeTeam")
        away = self._team_name(game, "awayTeam")
        scoring_team = home if side == "homeTeam" else away
        home_score = event.get("homeTeamScore", "?")
        away_score = event.get("awayTeamScore", "?")
        home_score, away_score = self._score_after_winning_shot(side, event, home_score, away_score)

        scorer = event.get("scorerPlayer") or {}
        scorer_name = f"{scorer.get('firstName', '')} {scorer.get('lastName', '')}".strip() or "Unknown"

        assists = event.get("assistantPlayers") or []
        assist_names = ", ".join(
            f"{a.get('firstName', '')} {a.get('lastName', '')}".strip() for a in assists
        )
        assist_str = f" (assists: {assist_names})" if assist_names else ""

        tags = event.get("goalTypes") or []
        tag_str = f" ({'/'.join(tags)})" if tags else ""

        period_label = self.PERIOD_LABELS.get(event.get("period"), "")
        clock = self._format_clock(game, event)
        time_str = f" {clock} {period_label}".rstrip() if clock else f" {period_label}".rstrip()

        # Score (bolded) and time/period lead the line, GOAL: only - the
        # number everyone actually wants is the first thing read; scorer
        # and assist detail trail after the pipe.
        return (
            f"{self.GOAL_PREFIX} {BOLD}{home} {home_score}-{away_score} {away}{RESET}"
            f"{time_str} | {scoring_team} — {scorer_name}{tag_str}{assist_str}"
        )

    SHOOTOUT_WINNER_TAG = "VL"  # voittolaukaus, the winning shot of a shootout

    def _score_after_winning_shot(self, side, event, home_score, away_score):
        """The feed's score on the shootout's winning shot is the tie from before the shootout (2-2), and only the
        final result adds the winner's goal (2-3): announced as it came, the line and the FINAL: line seemed to
        disagree (issue #38). The event is the decisive goal, so the line gives the result after it. A score that
        is not a tie is left alone, in case the feed ever includes the winner's goal itself."""
        if (self.SHOOTOUT_WINNER_TAG not in (event.get("goalTypes") or [])
                or not isinstance(home_score, int) or not isinstance(away_score, int) or home_score != away_score):
            return home_score, away_score
        return (home_score + 1, away_score) if side == "homeTeam" else (home_score, away_score + 1)

    def _format_clock(self, game, event) -> str:
        game_time = event.get("gameTime")
        period = event.get("period")
        if game_time is None or period is None:
            return ""
        period_start = 0
        for p in game.get("periods") or []:
            if p.get("index") == period:
                period_start = p.get("startTime", 0)
                break
        elapsed = max(0, game_time - period_start)
        minutes, seconds = divmod(elapsed, 60)
        return f"{minutes:02d}:{seconds:02d}"
