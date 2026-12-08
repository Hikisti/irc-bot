"""The Liiga tracker's end of a game, split out of liiga_command.py: the FINAL line, the (OT) or (SO) it
states, and the attendance figure."""
from irc_format import ORANGE, prefix as irc_prefix


class LiigaFinalMixin:
    """What the Liiga tracker posts when a game ends. Mixed into LiigaCommand, whose team helpers and _safe_send
    it uses."""

    FINAL_PREFIX = irc_prefix("FINAL:", ORANGE)
    # The smallest real crowd sampled since 2026-10 was 2414; 0 and 1 are the feed's placeholders.
    MIN_ATTENDANCE = 100

    def _end_suffix(self, game):
        """(' (OT)' / ' (SO)' / '', what finishedType alone says, what the periods list alone says) for a game
        that has ended: the one rule every Liiga final line uses."""
        finished = game.get("finishedType") or ""
        if "SHOOTOUT" in finished or "WINNING_SHOT" in finished:
            suffix_from_type = " (SO)"
        elif "OVERTIME" in finished or "EXTENDED" in finished:
            # "ENDED_DURING_EXTENDED_GAME_TIME" is what the feed says for a game decided in overtime (seen on
            # 2026-10-10 and 2026-10-16); it has neither "OVERTIME" nor "SHOOTOUT" in it.
            suffix_from_type = " (OT)"
        else:
            suffix_from_type = ""

        # Corroborating source, independent of finishedType's exact enum
        # wording: the periods list itself carries a "category" per
        # period, confirmed live (2701280, Sport-Jokerit,
        # 2026-09-01) to include "OVERTIME"/"WINNING_SHOT_COMPETITION"
        # entries. Checked in addition to finishedType (not instead of)
        # since a decided-but-scoreless overtime period can still appear
        # in the list even when nothing happened in it.
        suffix_from_periods = ""
        for period in game.get("periods") or []:
            category = period.get("category") or ""
            goals = (period.get("homeTeamGoals") or 0) + (period.get("awayTeamGoals") or 0)
            if category == "WINNING_SHOT_COMPETITION" and goals:
                suffix_from_periods = " (SO)"
                break
            if category == "OVERTIME" and goals:
                suffix_from_periods = " (OT)"

        # A shootout only ever follows a scoreless overtime, so it's
        # strictly the more specific/final outcome of the two - and
        # periods is the source confirmed live to catch it reliably
        # (see comment above). finishedType is otherwise trusted first:
        # a generic "OVERTIME" finishedType (which doesn't distinguish
        # "decided in OT" from "OT then shootout") would otherwise always
        # win over periods here, since it's non-empty and short-circuits
        # the "or" below before periods ever gets consulted.
        if suffix_from_periods == " (SO)":
            suffix = " (SO)"
        else:
            suffix = suffix_from_type or suffix_from_periods
        return suffix, suffix_from_type, suffix_from_periods

    def _announce_end(self, irc_bot, channel, game):
        home = self._team_name(game, "homeTeam")
        away = self._team_name(game, "awayTeam")
        home_goals = self._team_goals(game, "homeTeam")
        away_goals = self._team_goals(game, "awayTeam")

        suffix, suffix_from_type, suffix_from_periods = self._end_suffix(game)
        finished = game.get("finishedType") or ""
        if suffix_from_type != suffix_from_periods:
            # Diagnostic for a reported case where a real shootout final
            # was announced with no suffix at all - couldn't reproduce
            # the exact stale snapshot after the fact (by the time this
            # was investigated, a fresh fetch of that same game already
            # had a correct/consistent finishedType), so this is here to
            # capture hard evidence if it recurs rather than guessing.
            print(
                f"Liiga: end-suffix mismatch for game {game.get('id')} in {channel}: "
                f"finishedType={finished!r} (-> {suffix_from_type!r}) vs periods (-> {suffix_from_periods!r})"
            )

        spectators = game.get("spectators")
        # Confirmed live (game 2701291, HPK-Ilves, 2026-09-08): matches
        # liiga.fi's own "Yleisöä: N" figure exactly. Omitted when absent
        # (e.g. some preseason/training games don't carry an attendance
        # figure at all) rather than printing a misleading "0". A figure
        # under MIN_ATTENDANCE is a placeholder, left out the same way:
        # 2026-11-28 Jukurit-Lukko ended with spectators=1, later 2144.
        attendance = (
            f" | Yleisöä: {spectators}"
            if isinstance(spectators, (int, float)) and spectators >= self.MIN_ATTENDANCE
            else ""
        )

        self._safe_send(
            irc_bot, channel, f"{self.FINAL_PREFIX} {home} {home_goals}-{away_goals} {away}{suffix}{attendance}"
        )
