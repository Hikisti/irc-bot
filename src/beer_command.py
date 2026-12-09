import os
import re
import time

from dotenv import load_dotenv

from base_command import BaseCommand
from http_session import DEFAULT_TIMEOUT_SECONDS, make_session
from request_errors import format_request_error

ATTRIBUTION = "(via Untappd)"
RATE_LIMITED = f"Error: the beer lookup's hourly limit is used up, try again later. {ATTRIBUTION}"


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


class BeerCommand(BaseCommand):
    """Looks up a beer's rating, style, ABV and brewery on Untappd: a search, then beer info for the
    top hit, because a search hit carries no rating (probed 2026-12-08).

    The key is personal under the API terms and travels in the query string, so nothing here prints
    or returns a request URL. The key allows 100 calls an hour for the whole bot, so replies are kept
    in memory for a few minutes; the terms allow no cache older than 24 hours and nothing on disk.
    """

    ALIASES = ("!beer",)
    HELP = "!beer <name>"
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

    def execute(self, args):
        query = " ".join((args or "").split())
        if not query:
            return "Usage: !beer <name>, best as brewery and beer (e.g., !beer founders kbs)"
        if not self.client_id or not self.client_secret:
            return "Error: UNTAPPD_CLIENT_ID and UNTAPPD_CLIENT_SECRET are not set in environment."
        query = query[:self.MAX_QUERY_CHARS]

        try:
            bid = self._search(query)
            if bid is None:
                return f"No beer found for '{query}'. {ATTRIBUTION}"
            beer = self._beer_info(bid)
            line = format_beer(beer) if isinstance(beer, dict) else None
            return line or f"Error: Unexpected reply from Untappd. {ATTRIBUTION}"
        except _RateLimited:
            return RATE_LIMITED
        except Exception as e:
            return format_request_error(e, "Untappd")
