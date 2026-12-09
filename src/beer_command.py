import os
import re
import time

from dotenv import load_dotenv

from base_command import BaseCommand
from http_session import DEFAULT_TIMEOUT_SECONDS, make_session
from request_errors import format_request_error

ATTRIBUTION = "(via Untappd)"
RATE_LIMITED = f"Error: the beer lookup's hourly limit is used up, try again later. {ATTRIBUTION}"
UNEXPECTED_REPLY = f"Error: Unexpected reply from Untappd. {ATTRIBUTION}"


class _RateLimited(Exception):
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


def format_beer(beer):
    """The reply line for a beer-info `response.beer`, read defensively: a missing or odd field is left
    out of the line, never an error. None when there is no name or id to show."""
    name = beer.get("beer_name")
    bid = beer.get("bid")
    if not isinstance(name, str) or not name.strip() or isinstance(bid, bool) or not isinstance(bid, int):
        return None

    brewery = beer.get("brewery")
    brewery_name = brewery.get("brewery_name") if isinstance(brewery, dict) else None
    details = [value for value in (beer.get("beer_style"), format_abv(beer.get("beer_abv")), brewery_name)
               if isinstance(value, str) and value.strip()]
    title = f"{name} ({', '.join(details)})" if details else name

    rating = beer.get("rating_score")
    stats = beer.get("stats")
    checkins = stats.get("total_count") if isinstance(stats, dict) else None
    has_checkins = isinstance(checkins, int) and not isinstance(checkins, bool) and checkins > 0
    if isinstance(rating, (int, float)) and not isinstance(rating, bool) and rating > 0:
        score = f"{rating:.2f}/5"
        if has_checkins:
            score += f" from {format_count(checkins)} check-ins"
    else:
        score = "no rating yet"

    # The site redirects /b/<anything>/<bid> to the beer's own page, so a slug that isn't plain
    # letters, digits and dashes is swapped for a placeholder rather than put in a link.
    slug = beer.get("beer_slug")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9-]+", slug):
        slug = "beer"
    link = f"https://untappd.com/b/{slug}/{bid}"
    return f"{title} - {score} - {link} {ATTRIBUTION}"


def format_trending(reply, limit=5, max_chars=400):
    """The reply line for a `/beer/trending` reply: both of its lists (`macro`, `micro`; Untappd's
    "macro" holds craft beers too) merged, most check-ins first, as many of the top `limit` as fit in
    `max_chars`. An entry without a name or count is skipped. None when nothing is left."""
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
            identity = bid if isinstance(bid, int) and not isinstance(bid, bool) else name
            if identity in seen:
                continue
            seen.add(identity)
            label = f"{name} ({brewery_name})" if isinstance(brewery_name, str) and brewery_name.strip() else name
            entries.append((count, f"{label} {count}"))
    entries.sort(key=lambda entry: entry[0], reverse=True)

    shown = []
    for _, text in entries[:limit]:
        candidate = shown + [text]
        if shown and len(_trending_line(candidate)) > max_chars:
            break
        shown = candidate
    return _trending_line(shown) if shown else None


def _trending_line(entries):
    return f"Trending: {', '.join(entries)} check-ins lately {ATTRIBUTION}"


class UntappdClient(BaseCommand):
    """What the Untappd commands share: the key, the calls, a short in-memory cache and the rate limit.

    The key is personal under the API terms and travels in the query string, so nothing here prints
    or returns a request URL. The key allows 100 calls an hour for the whole bot, so replies are kept
    in memory for a few minutes; the terms allow no cache older than 24 hours and nothing on disk.
    """

    BASE_URL = "https://api.untappd.com/v4"
    # The terms require an app-specific User-Agent and forbid "Untappd" in the app's name.
    USER_AGENT = "KukistiBot-Beer/1.0"
    CACHE_SECONDS = 600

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
        response = self.session.get(
            f"{self.BASE_URL}{path}",
            params={**params, "client_id": self.client_id, "client_secret": self.client_secret},
            timeout=DEFAULT_TIMEOUT_SECONDS,
        )
        if response.status_code == 429:
            raise _RateLimited
        response.raise_for_status()
        data = response.json()
        return data.get("response") if isinstance(data, dict) else None

    def _answer(self, lookup):
        """`lookup()`'s reply, or the error line for a missing key, the rate limit or a failed call."""
        if not self.client_id or not self.client_secret:
            return "Error: UNTAPPD_CLIENT_ID and UNTAPPD_CLIENT_SECRET are not set in environment."
        try:
            return lookup()
        except _RateLimited:
            return RATE_LIMITED
        except Exception as e:
            return format_request_error(e, "Untappd")


class BeerCommand(UntappdClient):
    """Looks up a beer's rating, style, ABV and brewery on Untappd: a search, then beer info for the
    top hit, because a search hit carries no rating (probed 2026-12-08)."""

    ALIASES = ("!beer",)
    HELP = "!beer <name>"
    MAX_QUERY_CHARS = 100

    def _search(self, query):
        """The top hit's bid, or None for no hit. Cached by the normalized query."""
        key = ("search", query.casefold())
        cached = self._cached(key)
        if cached is not None:
            return cached or None
        reply = self._get("/search/beer", {"q": query, "limit": 1})
        bid = None
        try:
            bid = reply["beers"]["items"][0]["beer"]["bid"]
        except (KeyError, IndexError, TypeError):
            pass
        if isinstance(bid, bool) or not isinstance(bid, int):
            bid = None
        self._store(key, bid or 0)
        return bid

    def _beer_info(self, bid):
        key = ("info", bid)
        cached = self._cached(key)
        if cached is not None:
            return cached
        reply = self._get(f"/beer/info/{bid}", {"compact": "true"})
        beer = reply.get("beer") if isinstance(reply, dict) else None
        if isinstance(beer, dict):
            self._store(key, beer)
        return beer

    def _lookup(self, query):
        bid = self._search(query)
        if bid is None:
            return f"No beer found for '{query}'. {ATTRIBUTION}"
        beer = self._beer_info(bid)
        line = format_beer(beer) if isinstance(beer, dict) else None
        return line or UNEXPECTED_REPLY

    def execute(self, args):
        query = " ".join((args or "").split())
        if not query:
            return "Usage: !beer <name>, best as brewery and beer (e.g., !beer founders kbs)"
        query = query[:self.MAX_QUERY_CHARS]
        return self._answer(lambda: self._lookup(query))


class TrendingCommand(UntappdClient):
    """The beers with the most recent check-ins on Untappd: one call, no input."""

    ALIASES = ("!trending",)
    ALLOW_ARGS = False
    HELP = "!trending"

    def _trending(self):
        line = self._cached("trending")
        if line is None:
            line = format_trending(self._get("/beer/trending", {}))
            if line is None:
                return UNEXPECTED_REPLY
            self._store("trending", line)
        return line

    def execute(self, args=None):
        return self._answer(self._trending)
