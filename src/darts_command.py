"""!darts: the PDC World Championship's matches of the day, results and next match day, from the
public PDC feed behind pdc.tv.

The feed is results-only: a match stays `Fixture` 0-0 until it is over and then turns `Result` with
the final set score (probed 2026-12-11, issue #129). So this is a one-shot lookup, not a live
tracker, and a match being played shows as still to play. Start times move during a session and are
set to the actual start afterwards, so they are only a guide.
"""
import datetime
import time
from zoneinfo import ZoneInfo

from base_command import BaseCommand
from http_session import DEFAULT_TIMEOUT_SECONDS, make_session
from irc_format import bold
from request_errors import format_request_error

FEED_URL = "https://tournaments.darts.web.gc.pdcservices.co.uk/v2"
WORLD_CHAMPIONSHIP_TYPE_ID = "1"
RESULT_STATUS = "Result"
# The feed's dates and times are the venue's (London). The same as UTC until March, so not yet
# confirmed against a summer-time event.
FEED_TZ = ZoneInfo("Europe/London")
HELSINKI_TZ = ZoneInfo("Europe/Helsinki")
# A World Championship counts as current from this many days before its first day, so `!darts` in
# early December already points at the coming one instead of last year's.
LEAD_DAYS = 30
MAX_LINE_BYTES = 380
# Caps on feed strings, so a reply's head (title and stage names) can't crowd out the matches or
# push the line past the IRC limit.
NAME_MAX_BYTES = 100
STAGES_MAX_BYTES = 60
PLAYER_MAX_BYTES = 40


# ---- decisions (plain functions, no network) ---------------------------------------------------

def pick_tournament(tournaments, today):
    """The id of the World Championship to show on `today` (a date): the one with the latest
    startDate no more than LEAD_DAYS ahead. None when there is none."""
    limit = (today + datetime.timedelta(days=LEAD_DAYS)).isoformat()
    best = None
    for item in tournaments if isinstance(tournaments, list) else []:
        if not isinstance(item, dict):
            continue
        start = (item.get("attributes") or {}).get("startDate")
        if isinstance(start, str) and item.get("id") and start <= limit:
            if best is None or start > best[0]:
                best = (start, str(item["id"]))
    return best[1] if best else None


def fixtures_by_date(tournament_reply):
    """{"YYYY-MM-DD": [fixture, ...]} sorted by start time, each fixture with its stage name added.
    Fixtures without a date are left out; anything of the wrong shape is skipped, never raised."""
    try:
        stages = tournament_reply["data"]["attributes"]["stages"]
    except (KeyError, TypeError):
        return {}
    days = {}
    for stage in stages if isinstance(stages, list) else []:
        if not isinstance(stage, dict):
            continue
        stage_name = (stage.get("stage") or {}).get("name") if isinstance(stage.get("stage"), dict) else None
        for fixture in stage.get("fixtures") or []:
            if isinstance(fixture, dict) and isinstance(fixture.get("startDate"), str):
                days.setdefault(fixture["startDate"], []).append(dict(fixture, stage=stage_name))
    for fixtures in days.values():
        fixtures.sort(key=lambda f: str(f.get("startTime") or ""))
    return days


def is_result(fixture):
    return fixture.get("status") == RESULT_STATUS and _scores(fixture) is not None


def tournament_name(tournament_reply):
    try:
        name = tournament_reply["data"]["attributes"]["name"]
    except (KeyError, TypeError):
        return "World Championship"
    return clean_text(name, NAME_MAX_BYTES) if isinstance(name, str) and name.strip() else "World Championship"


def latest_result_day(days, today_str):
    """The latest date up to today that has at least one result, or None."""
    done = [d for d, fixtures in days.items() if d <= today_str and any(is_result(f) for f in fixtures)]
    return max(done) if done else None


def next_day(days, today_str):
    """The first date after today with fixtures, or None."""
    later = [d for d in days if d > today_str]
    return min(later) if later else None


# ---- formatting --------------------------------------------------------------------------------

def clean_text(text, max_bytes):
    """`text` safe to measure and send: a lone surrogate (JSON allows one) becomes "?", which would
    otherwise make encoding the line fail, and it is cut to `max_bytes` UTF-8 bytes at a character
    boundary."""
    data = str(text).strip().encode("utf-8", "replace")
    return data[:max_bytes].decode("utf-8", "ignore").strip()


def _scores(fixture):
    p1, p2 = fixture.get("participant1Score"), fixture.get("participant2Score")
    if isinstance(p1, int) and isinstance(p2, int) and not isinstance(p1, bool) and not isinstance(p2, bool):
        return p1, p2
    return None


def player_name(fixture, side):
    """A player's last name ("Littler", "De Graaf"), else their whole name, else "TBD"."""
    player = fixture.get(side)
    if isinstance(player, dict):
        for key in ("lastName", "firstName"):
            value = player.get(key)
            if isinstance(value, str) and value.strip():
                return clean_text(value, PLAYER_MAX_BYTES)
    return "TBD"


def local_start(fixture):
    """The start time in Helsinki as "HH:MM", or None when the feed has none."""
    date, clock = fixture.get("startDate"), fixture.get("startTime")
    if not isinstance(date, str) or not isinstance(clock, str):
        return None
    try:
        start = datetime.datetime.fromisoformat(f"{date}T{clock[:8]}").replace(tzinfo=FEED_TZ)
        return start.astimezone(HELSINKI_TZ).strftime("%H:%M")
    except (ValueError, OverflowError):  # OverflowError: a date at the very end of the calendar
        return None


def result_label(fixture):
    p1, p2 = _scores(fixture)
    return bold(f"{player_name(fixture, 'participant1')} {p1}-{p2} {player_name(fixture, 'participant2')}")


def pending_label(fixture):
    pairing = bold(f"{player_name(fixture, 'participant1')}-{player_name(fixture, 'participant2')}")
    start = local_start(fixture)
    return f"{start} {pairing}" if start else pairing


def date_label(date_str, today):
    try:
        target = datetime.date.fromisoformat(date_str)
    except (ValueError, TypeError):
        return clean_text(date_str, 20)
    if target == today:
        return "today"
    if target == today + datetime.timedelta(days=1):
        return "tomorrow"
    return target.strftime("%a %d/%m")


def stage_names(fixtures):
    names = []
    for fixture in fixtures:
        name = fixture.get("stage")
        if isinstance(name, str) and name and name not in names:
            names.append(name)
    return clean_text(", ".join(names), STAGES_MAX_BYTES)


def day_line(title, fixtures):
    """'<title> (<stages>): A 3-1 B, C 3-0 D | Still to play: 23:20 E-F, 00:05 G-H', cut to
    MAX_LINE_BYTES between matches with "(+N more)"."""
    stages = stage_names(fixtures)
    head = f"{title} ({stages}): " if stages else f"{title}: "
    done = [result_label(f) for f in fixtures if is_result(f)]
    pending = [pending_label(f) for f in fixtures if not is_result(f)]
    items = done + ([f"Still to play: {pending[0]}"] + pending[1:] if pending and done else pending)
    line = head
    for i, item in enumerate(items):
        sep = "" if i == 0 else (" | " if item.startswith("Still to play") else ", ")
        candidate = line + sep + item
        if len(candidate.encode("utf-8")) > MAX_LINE_BYTES - 12:
            return f"{line} (+{len(items) - i} more)"
        line = candidate
    return line


def reply_for(arg, tournament_reply, now):
    """The reply to `!darts [arg]` at `now` (an aware datetime). Pure."""
    days = fixtures_by_date(tournament_reply)
    name = tournament_name(tournament_reply)
    if not days:
        return f"No {name} matches found."
    today = now.astimezone(FEED_TZ).date()
    today_str = today.isoformat()

    if arg == "results":
        day = latest_result_day(days, today_str)
        if day is None:
            return f"No {name} results yet."
        return day_line(f"{name} results {date_label(day, today)}", [f for f in days[day] if is_result(f)])

    if arg == "next":
        day = next_day(days, today_str)
        if day is None:
            return f"No more {name} matches after today."
        return day_line(f"{name} next ({date_label(day, today)})", days[day])

    if today_str in days:
        return day_line(f"{name} today", days[today_str])
    day = next_day(days, today_str)
    if day is None:
        last = latest_result_day(days, today_str)
        tail = f" Last results: {date_label(last, today)} (!darts results)" if last else ""
        return f"No {name} matches today, and none to come.{tail}"
    return day_line(f"No {name} matches today. Next ({date_label(day, today)})", days[day])


# ---- the command -------------------------------------------------------------------------------

class DartsCommand(BaseCommand):
    """!darts            -> today's World Championship matches: results, then those still to play
    !darts results    -> the latest day with results
    !darts next       -> the next match day"""

    ALIASES = ("!darts",)
    HELP = "!darts [results|next]"
    USAGE = "Usage: !darts [results|next] (e.g., !darts results)"
    SUBCOMMANDS = ("results", "next")
    # Anyone can repeat the command; the tournament reply is about 100 kB, so it is reused briefly.
    CACHE_SECONDS = 30

    def __init__(self):
        self.session = make_session("KukistiBot-Darts/1.0")
        self._tournament_id = None  # (feed date, id): looked up once a day
        self._reply_cache = None    # (monotonic time, reply)

    def execute(self, args=None, irc_bot=None, channel=None):
        arg = (args or "").strip().lower()
        if arg and arg not in self.SUBCOMMANDS:
            return self.USAGE
        now = datetime.datetime.now(datetime.timezone.utc)
        try:
            reply = self._tournament_reply(now)
        except Exception as e:
            return format_request_error(e, "PDC")
        if reply is None:
            return "No PDC World Championship found."
        try:
            return reply_for(arg, reply, now)
        except Exception as e:
            print(f"Darts: failed to format the reply: {type(e).__name__}: {e}")
            return "Error: Unexpected PDC response format."

    def _tournament_reply(self, now):
        cached = self._reply_cache
        if cached and time.monotonic() - cached[0] < self.CACHE_SECONDS:
            return cached[1]
        tournament_id = self._current_tournament_id(now.astimezone(FEED_TZ).date())
        if tournament_id is None:
            return None
        reply = self._get(f"{FEED_URL}/{tournament_id}")
        self._reply_cache = (time.monotonic(), reply)
        return reply

    def _current_tournament_id(self, today):
        if self._tournament_id and self._tournament_id[0] == today:
            return self._tournament_id[1]
        listing = self._get(FEED_URL, params={"filter": f"tournamentTypeID:eq:{WORLD_CHAMPIONSHIP_TYPE_ID}",
                                              "page.size": 100})
        tournament_id = pick_tournament(listing.get("data") if isinstance(listing, dict) else None, today)
        if tournament_id:
            self._tournament_id = (today, tournament_id)
        return tournament_id

    def _get(self, url, params=None):
        response = self.session.get(url, params=params, timeout=DEFAULT_TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.json()
