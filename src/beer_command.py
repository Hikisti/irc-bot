import os
import re
import threading
import time
from collections import deque

from dotenv import load_dotenv

from base_command import BaseCommand
from http_session import DEFAULT_TIMEOUT_SECONDS, make_session
from irc_format import BOLD, bold
from request_errors import format_request_error

ATTRIBUTION = "(via Untappd)"
RATE_LIMITED = f"Error: the beer lookup's hourly limit is used up, try again later. {ATTRIBUTION}"
UNEXPECTED_REPLY = f"Error: Unexpected reply from Untappd. {ATTRIBUTION}"
# Well under IRC's 512-byte line limit, which the server's own framing also eats into; the same
# limit as the scoreboards'. Past it the server would cut the tail: the link and the attribution.
MAX_LINE_BYTES = 380
MAX_SLUG_CHARS = 100


class _RateLimited(Exception):
    pass


class _Redirected(Exception):
    pass


def format_abv(abv):
    """`12` or `12.0` -> "12%", `4.2` -> "4.2%"; the feed sends an int for some beers and a float for
    others. None for anything that is not a number."""
    if isinstance(abv, bool) or not isinstance(abv, (int, float)):
        return None
    return f"{abv:g}%"


def format_count(count):
    """382718 -> "382k", 1234567 -> "1.2M", 950 -> "950"."""
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if count >= 1_000:
        return f"{count // 1_000}k"
    return str(count)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def _is_rating(value):
    """Whether `value` is a rating to show: Untappd sends 0 for a beer nobody has rated yet."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _score(rating, checkins):
    """ "4.37/5 from 382k check-ins", "4.37/5" without check-ins, or "no rating yet"."""
    if not _is_rating(rating):
        return "no rating yet"
    score = f"{rating:.2f}/5"
    if _is_int(checkins) and checkins > 0:
        score += f" from {format_count(checkins)} check-ins"
    return score


def cut_to_bytes(text, max_bytes):
    """`text` as it is when it fits in `max_bytes` of UTF-8, else cut on a character boundary and
    ended with "..."."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max(max_bytes - 3, 0)].decode("utf-8", errors="ignore").rstrip() + "..."


def bold_name(text, name):
    """`text`, already cut to its length, with `name` at its start in bold; all of it in bold when the
    cut went into the name. Bold goes on after the cut, so a cut never drops the closing code and leaves
    the rest of the line bold."""
    return bold(name) + text[len(name):] if text.startswith(name) else bold(text)


def _line(label, name, rest, tail):
    """`label` + `name` + `rest` + `tail` within MAX_LINE_BYTES, with the name in bold, by cutting the
    name and `rest` (the catalogue text): the label and the tail (score, link, attribution) are always
    whole."""
    room = MAX_LINE_BYTES - len(f"{label}{tail}".encode("utf-8")) - 2 * len(BOLD)
    return label + bold_name(cut_to_bytes(name + rest, room), name) + tail


def _details(details):
    """ " (style, 5%, brewery)" from the details given, or "" when there are none."""
    details = [detail for detail in details if _text(detail)]
    return f" ({', '.join(details)})" if details else ""


def format_beer(beer):
    """The reply line for a beer-info `response.beer`, read defensively: a missing or odd field is left
    out of the line, never an error. None when there is no name or id to show. The line starts with a
    fixed label, never with the name: anyone can add a beer to Untappd's catalogue, and a name such as
    "FINAL: X 3-2 Y" first in the line would pass for a tracker line (security audit, 2026-12-09)."""
    name = _text(beer.get("beer_name"))
    bid = beer.get("bid")
    if not name or not _is_int(bid):
        return None

    brewery = beer.get("brewery")
    brewery_name = brewery.get("brewery_name") if isinstance(brewery, dict) else None
    details = _details((beer.get("beer_style"), format_abv(beer.get("beer_abv")), brewery_name))
    stats = beer.get("stats")
    score = _score(beer.get("rating_score"), stats.get("total_count") if isinstance(stats, dict) else None)

    # The site redirects /b/<anything>/<bid> to the beer's own page, so a slug that isn't plain
    # letters, digits and dashes is swapped for a placeholder rather than put in a link.
    slug = beer.get("beer_slug")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9-]+", slug) or len(slug) > MAX_SLUG_CHARS:
        slug = "beer"
    link = f"https://untappd.com/b/{slug}/{bid}"
    return _line("Beer: ", name, details, f" - {score} - {link} {ATTRIBUTION}")


def format_brewery(brewery):
    """The reply line for a brewery-info `response.brewery`, read like format_beer() and labelled the same
    way. Its `beer_count` is left out: the live reply had 0 for a brewery with hundreds of beers (2026-12-09)."""
    name = _text(brewery.get("brewery_name"))
    brewery_id = brewery.get("brewery_id")
    if not name or not _is_int(brewery_id):
        return None

    location = brewery.get("location")
    city = location.get("brewery_city") if isinstance(location, dict) else None
    details = _details((brewery.get("brewery_type"), city, brewery.get("country_name")))
    rating = brewery.get("rating")
    stats = brewery.get("stats")
    score = _score(rating.get("rating_score") if isinstance(rating, dict) else None,
                   stats.get("total_count") if isinstance(stats, dict) else None)
    # The site redirects /brewery/<id> to the brewery's own page (checked 2026-12-09).
    return _line("Brewery: ", name, details, f" - {score} - https://untappd.com/brewery/{brewery_id} {ATTRIBUTION}")


TRENDING_LIMIT = 3


def trending_entries(reply):
    """The beers of a `/beer/trending` reply as (count, bid or None, name, label) tuples: both of its
    lists (`macro`, `micro`; Untappd's "macro" holds craft beers too) merged, each beer once, most
    check-ins first. An entry without a name or count is skipped; a bid that isn't a number is None."""
    entries = []
    seen = set()
    for group in ("macro", "micro"):
        listing = reply.get(group) if isinstance(reply, dict) else None
        items = listing.get("items") if isinstance(listing, dict) else None
        for item in items if isinstance(items, list) else ():
            if not isinstance(item, dict):
                continue
            beer = item.get("beer")
            brewery = item.get("brewery")
            count = item.get("total_count")
            name = beer.get("beer_name") if isinstance(beer, dict) else None
            if not isinstance(name, str) or not name.strip():
                continue
            if isinstance(count, bool) or not isinstance(count, int):
                continue
            brewery_name = brewery.get("brewery_name") if isinstance(brewery, dict) else None
            bid = beer.get("bid")
            bid = bid if _is_int(bid) else None
            identity = bid if bid is not None else name
            if identity in seen:
                continue
            seen.add(identity)
            label = f"{name} ({brewery_name})" if isinstance(brewery_name, str) and brewery_name.strip() else name
            entries.append((count, bid, name, label))
    entries.sort(key=lambda entry: entry[0], reverse=True)
    return entries


def format_trending(reply, limit=TRENDING_LIMIT, max_bytes=MAX_LINE_BYTES, ratings=None):
    """The reply line for a `/beer/trending` reply: as many of the top `limit` beers as fit in
    `max_bytes`, each with its rating when `ratings` ({bid: rating}) has a usable one, its recent
    check-ins, and its link when its id is a number; a first entry too long on its own has its name cut,
    never its rating, count or link. None when nothing is left. Three, not five: a link is about 35
    bytes, and five entries with links would pass the cap."""
    ratings = ratings if isinstance(ratings, dict) else {}
    shown = []
    for count, bid, name, label in trending_entries(reply)[:limit]:
        rating = ratings.get(bid)
        score = f"{rating:.2f}/5, " if _is_rating(rating) else ""
        # The site redirects /b/<anything>/<bid> to the beer's own page, as in format_beer().
        link = f" https://untappd.com/b/beer/{bid}" if bid is not None else ""
        after = f" {score}{count} check-ins{link}"
        candidate = shown + [f"{bold_name(label, name)}{after}"]
        if len(_trending_line(candidate).encode("utf-8")) > max_bytes:
            if not shown:
                room = max_bytes - len(_trending_line([after]).encode("utf-8")) - 2 * len(BOLD)
                shown = [f"{bold_name(cut_to_bytes(label, room), name)}{after}"]
            break
        shown = candidate
    return _trending_line(shown) if shown else None


def _trending_line(entries):
    return f"Trending: {', '.join(entries)} {ATTRIBUTION}"


class CallBudget:
    """How many Untappd calls the bot may still make: at most `max_calls` in any `window` seconds, and
    none while paused. The key's 100 calls an hour are shared by every channel and all three
    commands, and the cache is keyed by the query, so without this one channel user typing new
    queries could spend the hour for everyone (security audit, 2026-12-09). A 429 or a reply saying
    few calls remain pauses the calls for `pause` seconds instead of calling on against a spent key,
    which the terms say can get the key revoked. The reset time isn't sent, so a pause is a guess
    that the next call after it tests. The check-in poster's thread uses it too, hence the lock."""

    def __init__(self, max_calls=90, window=3600, pause=600, clock=time.monotonic):
        self.max_calls = max_calls
        self.window = window
        self.pause = pause
        self.clock = clock
        self._calls = deque()
        self._paused_until = None
        self._lock = threading.RLock()

    def take(self):
        """True, and the call is counted, when a call may be made now."""
        with self._lock:
            if not self.available():
                return False
            self._calls.append(self.clock())
            return True

    def available(self):
        """How many calls may be made now: none while paused."""
        with self._lock:
            now = self.clock()
            if self._paused_until is not None and now < self._paused_until:
                return 0
            while self._calls and now - self._calls[0] >= self.window:
                self._calls.popleft()
            return max(self.max_calls - len(self._calls), 0)

    def spent(self):
        """Untappd said the key has no calls left: stop calling for a while."""
        with self._lock:
            self._paused_until = self.clock() + self.pause


def remaining_calls(headers):
    """X-Ratelimit-Remaining as an int, or None when it is missing or not a number."""
    try:
        return int(headers.get("X-Ratelimit-Remaining"))
    except (TypeError, ValueError):
        return None


# One budget for the whole bot: the commands and the check-in poster are separate instances but share the key.
BUDGET = CallBudget()
# !trending asks for its beers' ratings (one call each) only while this many calls would still be left
# for !beer and !brewery, which have no other way to answer.
RATINGS_RESERVE = 30
# Our count starts from zero at every restart and doesn't see the key used anywhere else, so the
# pause comes as soon as Untappd's own count gets this low, not only at zero.
LOW_REMAINING = 10


class UntappdClient(BaseCommand):
    """What the Untappd commands share: the key, the calls, a short in-memory cache and the rate limit.

    The key is personal under the API terms and travels in the query string, so nothing here prints
    or returns a request URL. The key allows 100 calls an hour for the whole bot, so every call goes
    through BUDGET and replies are kept in memory for a few minutes; the terms allow no cache older
    than 24 hours and nothing on disk.
    """

    BASE_URL = "https://api.untappd.com/v4"
    # The terms require an app-specific User-Agent and forbid "Untappd" in the app's name.
    USER_AGENT = "KukistiBot-Beer/1.0"
    CACHE_SECONDS = 600
    MAX_QUERY_CHARS = 100

    def __init__(self):
        load_dotenv()
        self.client_id = os.getenv("UNTAPPD_CLIENT_ID")
        self.client_secret = os.getenv("UNTAPPD_CLIENT_SECRET")
        self.session = make_session(self.USER_AGENT)
        self._cache = {}  # key -> (stored at, value)

    def _cached(self, key):
        entry = self._cache.get(key)
        if entry and time.monotonic() - entry[0] < self.CACHE_SECONDS:
            return entry[1]
        return None

    def _store(self, key, value):
        now = time.monotonic()
        self._cache = {k: v for k, v in self._cache.items() if now - v[0] < self.CACHE_SECONDS}
        self._cache[key] = (now, value)

    def _get(self, path, params):
        if not BUDGET.take():
            raise _RateLimited
        response = self.session.get(
            f"{self.BASE_URL}{path}",
            params={**params, "client_id": self.client_id, "client_secret": self.client_secret},
            timeout=DEFAULT_TIMEOUT_SECONDS,
            # The key is in the query string, and requests re-sends it to whatever a Location
            # header names, so a redirect (to another host, or to http) is refused instead
            # (security audit, 2026-12-09). The API answers directly.
            allow_redirects=False,
        )
        remaining = remaining_calls(response.headers)
        if response.status_code == 429 or (remaining is not None and remaining <= LOW_REMAINING):
            BUDGET.spent()
        if response.status_code == 429:
            raise _RateLimited
        if 300 <= response.status_code < 400:
            raise _Redirected
        if response.status_code in (401, 403):
            # The channel only sees "Untappd returned HTTP 401"; without this a revoked or expired key
            # would go unnoticed until someone mentions it. "failed" is what journal_report flags.
            print(f"Untappd: failed with HTTP {response.status_code}: the key was refused (revoked, expired or wrong?)")
        response.raise_for_status()
        data = response.json()
        return data.get("response") if isinstance(data, dict) else None

    def _top_hit_id(self, path, query, list_key, item_key, id_key):
        """The id of the search's top hit, or None for no hit. Cached by the normalized query."""
        key = (path, query.casefold())
        cached = self._cached(key)
        if cached is not None:
            return cached or None
        reply = self._get(path, {"q": query, "limit": 1})
        found = None
        try:
            found = reply[list_key]["items"][0][item_key][id_key]
        except (KeyError, IndexError, TypeError):
            pass
        if not _is_int(found):
            found = None
        self._store(key, found or 0)
        return found

    def _info(self, path, reply_key):
        """`response.<reply_key>` of an info call, or None. Only a dict is cached."""
        cached = self._cached(path)
        if cached is not None:
            return cached
        reply = self._get(path, {"compact": "true"})
        info = reply.get(reply_key) if isinstance(reply, dict) else None
        if isinstance(info, dict):
            self._store(path, info)
        return info

    def _lookup(self, query, what, search_path, list_key, item_key, id_key, info_path, formatter):
        """A search, then the info call for its top hit, as one reply line."""
        found = self._top_hit_id(search_path, query, list_key, item_key, id_key)
        if found is None:
            return f"No {what} found for '{query}'. {ATTRIBUTION}"
        info = self._info(f"{info_path}/{found}", item_key)
        line = formatter(info) if isinstance(info, dict) else None
        return line or UNEXPECTED_REPLY

    def _answer(self, lookup):
        """`lookup()`'s reply, or the error line for a missing key, the rate limit or a failed call."""
        if not self.client_id or not self.client_secret:
            return "Error: UNTAPPD_CLIENT_ID and UNTAPPD_CLIENT_SECRET are not set in environment."
        try:
            return lookup()
        except _RateLimited:
            return RATE_LIMITED
        except _Redirected:
            return UNEXPECTED_REPLY
        except Exception as e:
            return format_request_error(e, "Untappd")


class BeerCommand(UntappdClient):
    """Looks up a beer's rating, style, ABV and brewery on Untappd: a search, then beer info for the
    top hit, because a search hit carries no rating (probed 2026-12-08)."""

    ALIASES = ("!beer",)
    HELP = "!beer <name>"

    def execute(self, args):
        query = " ".join((args or "").split())
        if not query:
            return "Usage: !beer <name>, best as brewery and beer (e.g., !beer founders kbs)"
        query = query[:self.MAX_QUERY_CHARS]
        return self._answer(lambda: self._lookup(query, "beer", "/search/beer", "beers", "beer", "bid",
                                                 "/beer/info", format_beer))


class BreweryCommand(UntappdClient):
    """Looks up a brewery's type, place, rating and check-ins on Untappd: a search, then brewery info
    for the top hit, because a search hit carries no rating (probed 2026-12-09)."""

    ALIASES = ("!brewery",)
    HELP = "!brewery <name>"

    def execute(self, args):
        query = " ".join((args or "").split())
        if not query:
            return "Usage: !brewery <name> (e.g., !brewery sori brewing)"
        query = query[:self.MAX_QUERY_CHARS]
        return self._answer(lambda: self._lookup(query, "brewery", "/search/brewery", "brewery", "brewery",
                                                 "brewery_id", "/brewery/info", format_brewery))


class TrendingCommand(UntappdClient):
    """The beers with the most recent check-ins on Untappd, each with its rating: the trending call,
    then a beer-info call for each beer shown, because the trending reply carries no rating (checked
    live 2026-12-13). No input."""

    ALIASES = ("!trending",)
    ALLOW_ARGS = False
    HELP = "!trending"

    def _trending(self):
        line = self._cached("trending")
        if line is None:
            reply = self._get("/beer/trending", {})
            bids = [bid for _, bid, _, _ in trending_entries(reply)[:TRENDING_LIMIT] if bid is not None]
            line = format_trending(reply, ratings=self._ratings(bids))
            if line is None:
                return UNEXPECTED_REPLY
            self._store("trending", line)
        return line

    def _ratings(self, bids):
        """{bid: rating} for as many of `bids` as can be had. None are asked for when fewer than
        RATINGS_RESERVE calls would be left, and none after the first lookup that fails: a missing
        rating only leaves it out of the line, never the line itself. One after another, not
        concurrently: three calls at most once per CACHE_SECONDS, and the call budget and the cache
        aren't made for threads."""
        ratings = {}
        if BUDGET.available() < RATINGS_RESERVE + len(bids):
            return ratings
        for bid in bids:
            try:
                info = self._info(f"/beer/info/{bid}", "beer")
            except Exception as e:
                print(f"Untappd: a trending beer's rating lookup failed ({type(e).__name__}), "
                      f"showing the rest without one")
                break
            rating = info.get("rating_score") if isinstance(info, dict) else None
            if _is_rating(rating):
                ratings[bid] = rating
        return ratings

    def execute(self, args=None):
        return self._answer(self._trending)
