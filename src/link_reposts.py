"""Repost notices ("Wanha!"): a link posted in a channel that someone else already posted there within the last day gets a notice
naming who posted it first and how long ago. The decisions (what counts as the same link, and whether a repeat
earns a notice) are plain functions; the first post of each link is kept in the database for RETENTION, then
deleted, so the bot keeps no lasting record of who linked what. A database that cannot be reached costs only the
notice; the link's title and penalty go on as before."""
import datetime
import re
import sqlite3
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import database
from url_fetcher import URLFetcher

URL_PATTERN = URLFetcher.URL_PATTERN  # what counts as a link is what gets a title
MAX_URLS_PER_MESSAGE = URLFetcher.MAX_URLS_PER_MESSAGE
RETENTION = datetime.timedelta(hours=24)
QUIET = datetime.timedelta(minutes=10)  # two people pasting the same news at once is not a repost
# Every channel and the live trackers share one paced send queue: repeating an old link in every message must
# not fill it with notices that hold up GOAL lines. Per channel, since nicks cost nothing to change.
NOTICE_COOLDOWN_SECONDS = 60
NOTICE_MAX_WAIT_SECONDS = 60  # a notice still queued after this is dropped, as a link title is

# Prose around a link often ends it: "katso https://yle.fi/uutiset." or "(https://example.com)".
TRAILING_PUNCTUATION = ".,;:!?)'\""
TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "msclkid", "yclid", "igshid", "si", "mc_cid", "mc_eid", "_ga"}
HOST_PREFIXES = ("www.", "m.")
YOUTUBE_HOSTS = {"youtube.com", "music.youtube.com", "youtu.be"}
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def _journal(action, e):
    print(f"Link reposts: failed to {action}: {type(e).__name__}: {e}")


def _youtube_id(host, path, query):
    if host == "youtu.be":
        candidate = path.strip("/").split("/")[0]
    elif path == "/watch":
        candidate = dict(query).get("v", "")
    elif path.startswith(("/shorts/", "/live/", "/embed/")):
        candidate = path.split("/")[2]
    else:
        return None
    return candidate if YOUTUBE_ID.fullmatch(candidate) else None


def normalize(url):
    """The form two links are compared in, or None for one that does not parse. Scheme, case of the host, a
    www. or m. prefix, the fragment, a trailing slash, tracking parameters and the order of the others make no
    difference, and every way of writing a YouTube video's link is the same video."""
    url = url.rstrip(TRAILING_PUNCTUATION)
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    for prefix in HOST_PREFIXES:
        if host.startswith(prefix):
            host = host[len(prefix):]
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS]
    path = parts.path.rstrip("/")
    if host in YOUTUBE_HOSTS:
        video = _youtube_id(host, path, query)
        if video:
            return f"youtube:{video}"
    if port is not None:
        host = f"{host}:{port}"
    return host + path + ("?" + urlencode(sorted(query)) if query else "")


def format_age(age):
    minutes = int(age.total_seconds() // 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h"


def notice(first_nick, first_at, nick, now):
    """The notice for `nick` posting at `now` a link `first_nick` first posted at `first_at`, or None: none for
    a nick's own link, for a repeat within QUIET, or for a first post older than RETENTION."""
    age = now - first_at
    if first_nick.lower() == nick.lower() or age < QUIET or age >= RETENTION:
        return None
    return f"Wanha! {first_nick} linkitti tämän {format_age(age)} sitten."


def links(message):
    """The distinct normalized links of `message`, in order, at most MAX_URLS_PER_MESSAGE of them."""
    keys = []
    for url in URL_PATTERN.findall(message)[:MAX_URLS_PER_MESSAGE]:
        key = normalize(url)
        if key and key not in keys:
            keys.append(key)
    return keys


def check(channel, nick, message, now=None):
    """The notice to post for `message` from `nick` in `channel`, or None; records each link not seen there
    within RETENTION as first posted by `nick`. One notice per message, for its first repeated link."""
    keys = links(message)
    if not keys:
        return None
    now = now or datetime.datetime.now(datetime.UTC)
    channel = channel.lower()
    try:
        with database.connect() as conn:
            conn.execute("DELETE FROM link_posts WHERE at <= ?",
                         ((now - RETENTION).isoformat(timespec="seconds"),))
            reply = None
            for key in keys:
                row = conn.execute("SELECT nick, at FROM link_posts WHERE channel = ? AND url_key = ?",
                                   (channel, key)).fetchone()
                if row is None:
                    conn.execute("INSERT INTO link_posts (channel, url_key, nick, at) VALUES (?, ?, ?, ?)",
                                 (channel, key, nick, now.isoformat(timespec="seconds")))
                elif reply is None:
                    reply = notice(row[0], datetime.datetime.fromisoformat(row[1]), nick, now)
        return reply
    except (sqlite3.Error, OSError, ValueError) as e:
        _journal("check a link", e)
        return None


def notice_allowed(last_notice_at, now):
    """Whether a channel whose last notice went out at `last_notice_at` (monotonic seconds, or None) may get
    another at `now`."""
    return last_notice_at is None or now - last_notice_at >= NOTICE_COOLDOWN_SECONDS


class RepostNotices:
    """check() with the cooldown on top: each channel's last notice time, in memory only (a restart just lets
    one notice through early)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._last_notice = {}  # channel (lower case) -> monotonic seconds

    def check(self, channel, nick, message):
        """The notice to post, or None. Links are recorded even while the channel's cooldown holds a notice back."""
        reply = check(channel, nick, message)
        now = self._clock()
        if reply is None or not notice_allowed(self._last_notice.get(channel.lower()), now):
            return None
        self._last_notice[channel.lower()] = now
        return reply
