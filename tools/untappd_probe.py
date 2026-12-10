"""A one-off look at the Untappd API's real replies, before any !beer code is written. Read-only.

The API documentation leaves the reply fields out (its examples load in an interactive explorer), so
this makes the few calls a !beer command would make and prints the shape of each reply: every field's
path, type and a short sample value, plus the HTTP status and the rate-limit headers. It answers what
the design needs: does a search hit already carry the rating (one call per lookup instead of two),
what beer info returns with compact=true, and whether X-Ratelimit-Limit/-Remaining are sent.

    .venv/bin/python tools/untappd_probe.py ["brewery + beer"] [--user USERNAME]

The key comes from UNTAPPD_CLIENT_ID and UNTAPPD_CLIENT_SECRET (.env or the environment). It is
personal under the API terms, and it travels in the query string, so no URL is ever printed and both
values are scrubbed from everything that is. --user adds one call to that user's check-in feed (for the
check-in announcer idea); its reply is printed as types only, never values, as it is someone's own data.
Four calls at most, out of the key's 100 an hour. Nothing is written to disk.
"""
import argparse
import os
import sys

import requests
from dotenv import load_dotenv

BASE_URL = "https://api.untappd.com/v4"
# The API terms require an app-specific User-Agent and forbid "Untappd" in the app's name.
USER_AGENT = "KukistiBot-Beer/0.1 (probe)"
TIMEOUT_SECONDS = 15
SAMPLE_CHARS = 60
MAX_LINES = 200  # beer info carries long nested lists even with compact=true
RATE_HEADERS = ("X-Ratelimit-Limit", "X-Ratelimit-Remaining")


def scrub(text, secrets):
    """`text` with every non-empty secret replaced, so a key never reaches the output."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text


def shape(value, path="", with_values=True):
    """One line per field: `path: type = sample`. A list shows its length and walks only its
    first item (as `path[]`), which is enough to see the fields. Without values only types."""
    if isinstance(value, dict):
        lines = [] if not path else [f"{path}: dict ({len(value)} keys)"]
        for key, item in value.items():
            lines += shape(item, f"{path}.{key}" if path else str(key), with_values)
        return lines
    if isinstance(value, list):
        lines = [f"{path}: list ({len(value)} items)"]
        if value:
            lines += shape(value[0], f"{path}[]", with_values)
        return lines
    line = f"{path}: {type(value).__name__}"
    if with_values and value is not None:
        sample = str(value).replace("\n", " ")
        if len(sample) > SAMPLE_CHARS:
            sample = sample[:SAMPLE_CHARS] + "..."
        line += f" = {sample}"
    return [line]


def first_beer_id(search_reply):
    """The bid of the search's top hit, or None when the reply has no hit (or another shape)."""
    try:
        return search_reply["response"]["beers"]["items"][0]["beer"]["bid"]
    except (KeyError, IndexError, TypeError):
        return None


def call(session, credentials, secrets, label, path, params=None, with_values=True):
    """Make one GET and print its status, rate-limit headers and reply shape. Returns the JSON or None."""
    print(f"\n=== {label}")
    try:
        # No redirects: requests would re-send the query string, key included, to whatever a Location
        # header names. The bot's own calls refuse them for the same reason.
        response = session.get(f"{BASE_URL}{path}", params={**credentials, **(params or {})},
                               timeout=TIMEOUT_SECONDS, allow_redirects=False)
    except requests.RequestException as e:
        # The exception text can hold the URL, and with it the key.
        print(scrub(f"request failed: {type(e).__name__}: {e}", secrets))
        return None
    print(f"HTTP {response.status_code}")
    for header in RATE_HEADERS:
        print(f"{header}: {response.headers.get(header, '(not sent)')}")
    try:
        reply = response.json()
    except ValueError:
        print(scrub(f"not JSON: {response.text[:200]!r}", secrets))
        return None
    lines = shape(reply, with_values=with_values)
    for line in lines[:MAX_LINES]:
        print(scrub(line, secrets))
    if len(lines) > MAX_LINES:
        print(f"... {len(lines) - MAX_LINES} more lines")
    return reply


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("query", nargs="?", default="Founders KBS", help="beer search, best as 'brewery beer'")
    parser.add_argument("--user", help="also read this user's check-in feed (types only)")
    args = parser.parse_args(argv)

    load_dotenv()
    client_id = os.getenv("UNTAPPD_CLIENT_ID")
    client_secret = os.getenv("UNTAPPD_CLIENT_SECRET")
    if not client_id or not client_secret:
        print("UNTAPPD_CLIENT_ID and UNTAPPD_CLIENT_SECRET must be set (.env or the environment).")
        return 2
    credentials = {"client_id": client_id, "client_secret": client_secret}
    secrets = (client_id, client_secret, args.user)  # a failed request's text can hold the username too

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    search = call(session, credentials, secrets, f"beer search: {args.query!r}", "/search/beer",
                  {"q": args.query, "limit": 3})
    bid = first_beer_id(search)
    if bid is None:
        print("\n(no top hit, so no beer info call)")
    else:
        call(session, credentials, secrets, f"beer info, compact: bid {bid}", f"/beer/info/{bid}",
             {"compact": "true"})
    call(session, credentials, secrets, "trending", "/beer/trending")
    if args.user:
        call(session, credentials, secrets, "a user's check-in feed (types only)",
             f"/user/checkins/{args.user}", {"limit": 2}, with_values=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
