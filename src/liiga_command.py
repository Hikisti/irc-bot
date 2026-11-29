import datetime
import traceback

import requests

from irc_format import BOLD, RESET, GREEN, ORANGE, prefix as irc_prefix
from liiga_goal_ledger import LiigaGoalLedgerMixin
from liiga_scoreboard import LiigaScoreboardMixin
from live_tracker_command import LiveTrackerCommand
from team_next import TeamNextMixin


class LiigaCommand(LiigaGoalLedgerMixin, LiigaScoreboardMixin, TeamNextMixin, LiveTrackerCommand):
    """
    Live-tracks today's Finnish Liiga (ice hockey) games in a channel,
    announcing goals and final scores as they happen. Uses the unofficial
    liiga.fi JSON API (the same one that powers the liiga.fi site).

    Usage:
      !liiga start  -> start polling today's games in this channel
      !liiga stop   -> stop polling in this channel
      !liiga next   -> show the next upcoming gameday's games and times
      !liiga now    -> today's board: live, finished and upcoming games
                       (see LiigaScoreboardMixin)
      !liiga results -> finished games of the latest gameday that has any

    All network I/O (the initial lookup and every later poll) happens on a
    background thread, never on the caller's thread, so a slow or hanging
    liiga.fi response can't stall the bot's main IRC loop.

    See live_tracker_command.py for the shared start/stop/next lifecycle
    this inherits; only the actual fetching/announcing (_run, _poll_once,
    _fetch_next_period, ...) is Liiga-specific.
    """

    ALIASES = ("!liiga",)

    DISPLAY_NAME = "Liiga"
    COMMAND_NAME = "!liiga"
    CACHE_SLUG = "Liiga"
    TRACKED_NOUN = "games"
    TRACKED_NOUN_COUNTED = "game(s)"
    PERIOD_NOUN = "gameday"
    STATE_KEY = "games"
    START_TIME_KEY = "start"
    # The start-of-tracking guard ("already finished") looks at "over", which also covers a game that was
    # postponed (see _not_played), not at "ended" alone.
    ENDED_STATE_KEY = "over"
    AUTO_START = True

    SUBCOMMANDS = ("start", "stop", "next [team [count]]", "now", "results")
    TEAM_NEXT_EXAMPLE = "jyp"

    BASE_URL = "https://www.liiga.fi/api/v2/games"
    TOURNAMENTS = ["runkosarja", "playoffs", "playout", "qualifications", "valmistavat_ottelut"]

    PERIOD_LABELS = {1: "1st", 2: "2nd", 3: "3rd", 4: "OT", 5: "SO"}

    GOAL_PREFIX = irc_prefix("GOAL:", GREEN)
    FINAL_PREFIX = irc_prefix("FINAL:", ORANGE)
    # The smallest real crowd sampled since 2026-10 was 2414; 0 and 1 are the feed's placeholders.
    MIN_ATTENDANCE = 100

    # ---- "next"/"run" lookup hooks (see LiveTrackerCommand._run_next / _run) --

    def _fetch_next_period(self, context):
        return self._fetch_next_gameday()

    def _format_period_summary(self, items):
        # The day may be partly played: show scores and (final) so a game
        # that is over or underway doesn't read as still to come.
        return self._format_games_summary(items, with_scores=True)

    def _fetch_today_items(self, context):
        return self._fetch_today_games()

    def _build_initial_state(self, items) -> dict:
        return {gid: self._snapshot(g) for gid, g in items.items()}

    # ---- "next <team> [count]" (see TeamNextMixin) ------------------------

    def _season_games(self):
        """Every regular-season game of the current season in one request
        (no date asks for the whole list), or None on failure. Playoffs and
        the other tournaments are separate and not included."""
        def fetch():
            season = self._current_season(datetime.datetime.now(self.HELSINKI_TZ))
            try:
                resp = self.session.get(
                    self.BASE_URL,
                    params={"tournament": "runkosarja", "season": season},
                    timeout=self.REQUEST_TIMEOUT_SECONDS,
                )
                resp.raise_for_status()
                games = resp.json()
            except (ValueError, requests.exceptions.RequestException) as e:
                print(f"Liiga season schedule request failed: {e}")
                return None
            return games if isinstance(games, list) else None

        return self._cached("season", fetch)

    def _team_directory(self):
        """{team name: the names it answers to}, read from the schedule
        itself (teams change between seasons). The teamId's slug
        ('...:k-espoo') is a second spelling."""
        games = self._season_games()
        if games is None:
            return None
        teams = {}
        for game in games:
            for side in ("homeTeam", "awayTeam"):
                team = game.get(side) or {}
                name = team.get("teamName")
                if name:
                    teams[name] = [name, str(team.get("teamId") or "").partition(":")[2]]
        return teams

    def _upcoming_games(self, team_name):
        games = self._season_games()
        if games is None:
            return None
        now = datetime.datetime.now(datetime.timezone.utc)
        upcoming = []
        for game in games:
            if team_name not in (self._team_name(game, "homeTeam"), self._team_name(game, "awayTeam")):
                continue
            start = self._parse_start_dt(game.get("start"))
            if start is not None and start > now and not game.get("started") and not game.get("ended"):
                upcoming.append((start, game))
        return [game for _, game in sorted(upcoming, key=lambda pair: pair[0])]

    def _format_team_game(self, game) -> str:
        start = self._parse_start_dt(game.get("start"))
        when = start.strftime("%a %d.%m. %H:%M") if start else "??"
        return f"{when} {self._team_name(game, 'homeTeam')}-{self._team_name(game, 'awayTeam')}"

    # ---- polling ---------------------------------------------------------

    def _poll_once(self, irc_bot, channel, *context_args) -> bool:
        """Fetch current game states and announce diffs since the last poll.

        Returns True once every tracked game has ended (nothing left to watch).
        """
        games = self._fetch_today_games()
        if games is None:
            return False

        prev_state = self._get_state(channel)
        if prev_state is None:
            return True

        if self._game_day_is_over(prev_state):
            return True

        all_ended = bool(games)
        new_state = {}

        for gid, game in games.items():
            try:
                prev = prev_state.get(gid)
                if prev is None:
                    # A game we weren't tracking yet (e.g. added after start).
                    # Seed a baseline silently instead of replaying old goals.
                    new_state[gid] = self._snapshot(game)
                    if not new_state[gid]["over"]:
                        all_ended = False
                    continue

                self._announce_new_goals(irc_bot, channel, game, prev, "homeTeam")
                self._announce_new_goals(irc_bot, channel, game, prev, "awayTeam")

                # The feed was seen flipping `ended` true -> false -> true within 30 s
                # (an older cached copy), which would have announced FINAL: twice, so a
                # game seen as ended stays ended.
                ended = bool(game.get("ended")) or prev["ended"]
                if ended and not prev["ended"]:
                    self._announce_end(irc_bot, channel, game)

                new_state[gid] = self._snapshot(game, prev)
                new_state[gid]["ended"] = ended
                self._log_missing_goals(gid, game, prev, new_state[gid])
                self._retract_gone_goals(irc_bot, channel, game, new_state[gid])
                new_state[gid]["over"] = ended or self._not_played(game)
                if not new_state[gid]["over"]:
                    all_ended = False
            except Exception as e:
                # Don't let one malformed game entry take down the whole poll
                # cycle (or the ones after it) - keep the previous state for
                # this game and try again next cycle. Traceback included
                # since str(e) alone often isn't enough to pinpoint where
                # in the processing this actually broke.
                print(f"Liiga: failed to process game {gid} in {channel}: {e}")
                traceback.print_exc()
                new_state[gid] = prev_state.get(gid) or self._snapshot(game)
                all_ended = False

        self._set_state(channel, new_state)
        return all_ended

    # ---- start-time summary -------------------------------------------

    def _format_games_summary(self, games, with_scores=False) -> str:
        """Groups games by scheduled start time, e.g.
        '17:00 HIFK-Ilves, Tappara-Kärpät | 18:30 JYP-Lukko'. With
        with_scores, a game already underway shows its score ('HIFK 2-1
        Ilves') and a finished one adds '(final)'."""
        def label(game):
            home, away = self._team_name(game, "homeTeam"), self._team_name(game, "awayTeam")
            score = self._score_pair(game) if with_scores else None
            if score is None:
                return f"{home}-{away}"
            text = f"{home} {score[0]}-{score[1]} {away}"
            return f"{text} (final)" if game.get("ended") else text

        return self._format_start_time_summary(games, "start", label)

    def _score_pair(self, game):
        """(home, away) goals of a game that has started, else None -
        and None too if the goal counts aren't real numbers, so an
        unexpected shape shows no score rather than a wrong one."""
        if not (game.get("started") or game.get("ended")):
            return None
        home, away = self._team_goals(game, "homeTeam"), self._team_goals(game, "awayTeam")
        if isinstance(home, int) and isinstance(away, int):
            return home, away
        return None

    # ---- announcements --------------------------------------------------

    def _team_name(self, game, side) -> str:
        return (game.get(side) or {}).get("teamName") or "Unknown"

    def _team_goals(self, game, side):
        return (game.get(side) or {}).get("goals", "?")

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

    # ---- data fetching --------------------------------------------------

    def _current_season(self, now_helsinki) -> int:
        # Liiga seasons are labelled by the year they run into (e.g. the
        # 2024-2025 season is season 2025). The July cutoff (not
        # September, when the regular season itself starts) accounts for
        # "valmistavat_ottelut" (preseason games), which already belong
        # to the upcoming season's numbering and start earlier.
        return now_helsinki.year + 1 if now_helsinki.month >= 7 else now_helsinki.year

    def _fetch_today_games(self):
        """Returns {game_id: game_dict} for today, merged across tournaments.
        None only if every tournament request failed."""
        now = datetime.datetime.now(self.HELSINKI_TZ)
        games, _next_date = self._fetch_games_and_next_date(
            now.strftime("%Y-%m-%d"), self._current_season(now)
        )
        return games

    def _fetch_games_and_next_date(self, date_str, season):
        """(games_dict, next_game_date) for one date; see _fetch_games_with_hints."""
        games, next_date, _previous = self._fetch_games_with_hints(date_str, season)
        return games, next_date

    def _fetch_games_with_hints(self, date_str, season):
        """Fetch every tournament's games for one date, merged together.

        Each tournament is fetched and error-handled independently, so a
        single failing/slow endpoint doesn't discard data already fetched
        from the others. Returns (games_dict, next_game_date,
        previous_game_date):
          - games_dict is None only if every tournament request failed
            (i.e. we have no idea what's happening that day) - callers
            treat that as "API unreachable".
          - next_game_date is the earliest "nextGameDate" reported by any
            tournament for this date (liiga.fi returns this even when a
            date has no games, pointing at the next date that does), or
            None if none of them reported one.
          - previous_game_date is the latest "previousGameDate" earlier than
            the queried date (given on dates with games too), or None.

        Confirmed live: once a tournament's own schedule is exhausted
        (e.g. valmistavat_ottelut/preseason ends and runkosarja takes
        over), its "nextGameDate" doesn't go null - it wraps back to
        that tournament's very first date, which can be weeks in the
        past relative to what was actually queried. A hint that isn't
        later than the queried date is exactly that wraparound, not a
        real "next date", so it's discarded rather than fed into
        min(next_dates) alongside a different tournament's real one.
        """
        games = {}
        next_dates, previous_dates = [], []
        any_success = False

        for tournament in self.TOURNAMENTS:
            try:
                resp = self.session.get(
                    self.BASE_URL,
                    params={"tournament": tournament, "season": season, "date": date_str},
                    timeout=self.REQUEST_TIMEOUT_SECONDS,
                )
                resp.raise_for_status()
                data = resp.json()
                for g in (data.get("games") or []):
                    gid = g.get("id")
                    if gid is not None:
                        games[gid] = g
                next_game_date = data.get("nextGameDate")
                if next_game_date and next_game_date > date_str:
                    next_dates.append(next_game_date)
                previous_game_date = data.get("previousGameDate")
                if isinstance(previous_game_date, str) and previous_game_date < date_str:
                    previous_dates.append(previous_game_date)
                any_success = True
            except (ValueError, AttributeError, TypeError) as e:
                # Checked before RequestException below: requests'
                # JSONDecodeError (raised by resp.json() on a non-JSON
                # body) is *also* a RequestException, so it would
                # otherwise always be misreported as a request failure
                # even though the server did respond.
                print(f"Liiga API returned unexpected data for tournament={tournament}: {e}")
            except requests.exceptions.RequestException as e:
                print(f"Liiga API request failed for tournament={tournament}: {e}")

        if not any_success:
            return None, None, None
        return games, (min(next_dates) if next_dates else None), (max(previous_dates) if previous_dates else None)

    def _fetch_next_gameday(self):
        """Returns (date_str, games_dict) for the closest date (today or
        later) that has games *not all already finished*, or (None, None)
        if that can't be determined (API unreachable, or genuinely
        nothing scheduled)."""
        now = datetime.datetime.now(self.HELSINKI_TZ)
        today_str = now.strftime("%Y-%m-%d")

        games, next_date = self._fetch_games_and_next_date(today_str, self._current_season(now))
        if games is None:
            return None, None
        if games and not self._all_games_ended(games):
            return today_str, games

        # Today has no games, or only ones that have already finished
        # (e.g. checking !liiga next hours after today's games ended) -
        # look forward. Prefer the API's own "nextGameDate" hint when
        # available - it's only given when today's query had no games at
        # all, but can jump weeks ahead (e.g. across an off-season gap),
        # farther than the bounded day-by-day fallback below would reach.
        if next_date:
            try:
                next_dt = datetime.datetime.strptime(next_date, "%Y-%m-%d").replace(tzinfo=self.HELSINKI_TZ)
                hinted_games, _ = self._fetch_games_and_next_date(next_date, self._current_season(next_dt))
                if hinted_games:
                    return next_date, hinted_games
            except ValueError:
                pass

        # No hint (today did have games, just all finished already), or
        # the hinted date turned out empty - fall back to a bounded
        # day-by-day search.
        for offset in range(1, self.NEXT_SEARCH_MAX_DAYS + 1):
            date = now + datetime.timedelta(days=offset)
            date_str = date.strftime("%Y-%m-%d")
            candidate_games, _ = self._fetch_games_and_next_date(date_str, self._current_season(date))
            if candidate_games:
                return date_str, candidate_games

        return None, None

    def _all_games_ended(self, games) -> bool:
        return bool(games) and all(self._is_over(g) for g in games.values())

    NOT_PLAYED_FALLBACK_HOURS = 3  # a game's scheduled length when the feed gives no `end`

    def _now(self):
        return datetime.datetime.now(self.HELSINKI_TZ)

    def _not_played(self, game) -> bool:
        """True for a game the feed still lists as not started after its scheduled end. The feed has no
        marker for a postponed game: on 2026-10-09 a game postponed because of the ice stayed `started`
        false, `ended` false, 0-0 for good, which kept the tracker from ever finishing (issue #37). A game
        delayed by more than its whole scheduled length would be mistaken for one, which has not been seen."""
        if game.get("started") or game.get("ended"):
            return False
        end = self._parse_start_dt(game.get("end"))
        if end is None:
            start = self._parse_start_dt(game.get("start"))
            end = start + datetime.timedelta(hours=self.NOT_PLAYED_FALLBACK_HOURS) if start else None
        return end is not None and self._now() > end

    def _is_over(self, game) -> bool:
        """Ended, or never going to be played today: what the stop condition and `next` count as finished."""
        return bool(game.get("ended")) or self._not_played(game)

    def _game_day(self, game) -> str:
        start = self._parse_start_dt(game.get("start"))
        return (start or self._now()).strftime("%Y-%m-%d")

    def _game_day_is_over(self, prev_state) -> bool:
        """The tracker follows one game day. Once the Helsinki date has moved on from the day of every game it
        was tracking, it is done, whatever the feed says about those games: otherwise it carried on into the next
        day, announcing games nobody asked it to follow (#37). Returns True when it should stop."""
        today = self._now().strftime("%Y-%m-%d")
        days = {state["day"] for state in prev_state.values() if state.get("day")}
        if days and all(day < today for day in days):
            print(f"Liiga: the game day {max(days)} is over, stopping the tracker")
            return True
        return False

    def _snapshot(self, game, prev=None) -> dict:
        """The state kept per game: `announced`, one record per goal seen so far - the set of identities it has
        had (it only grows: a goal the feed leaves out for a poll is not forgotten) - `missing`, how many of
        those goals the feed does not show right now, and `ended`. Seeded from the current events when there
        is no `prev`, so goals already scored when tracking starts are never
        announced."""
        announced, missing, ledger = {}, {}, {}
        broken = self._feed_looks_broken(game, prev)
        if broken:
            print(f"Liiga: game {game.get('id')}: the feed shows no goal for the announced ones, "
                  f"not counting this poll as a miss")
        for side in self.SIDES:
            known = prev["announced"][side] if prev else []
            announced[side], _ = self._reconcile(game, side, known)
            current = [self._event_keys(side, e) for e in self._real_goal_events(game, side)]
            missing[side] = sum(1 for record in known if not any(record & keys for keys in current))
            ledger[side] = self._ledger(game, side, prev, announced[side], not broken)
        return {"announced": announced, "missing": missing, "ledger": ledger, "ended": bool(game.get("ended")),
                "over": self._is_over(game), "day": self._game_day(game)}
