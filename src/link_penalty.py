"""Hockey penalties for ugly links: a 2+2 for a very long URL, a 5+20 for an even longer one or for a link so
long that the sender's client split it over two lines, which leaves neither half openable. The decisions are
plain functions; LinkPenalties keeps the little each channel's nicks need between messages, in memory only."""
import re
import time
from dataclasses import dataclass

from url_fetcher import URLFetcher

MINOR = "minor"
MAJOR = "major"
_RANK = {None: 0, MINOR: 1, MAJOR: 2}
LABELS = {MINOR: "2+2", MAJOR: "5+20"}

MINOR_URL_CHARS = 250
MAJOR_URL_CHARS = 400
COOLDOWN_SECONDS = 600

URL_PATTERN = URLFetcher.URL_PATTERN  # what counts as a link is what gets a title
# A client splits a message that would pass the 512-byte line limit. What reaches the bot is the whole line,
# prefix included; a client that keeps room for the longest possible prefix splits well short of 512, so this
# is set low enough for those, and the URL running to the very end is what makes it a split.
SPLIT_LINE_BYTES = 400
TAIL_WITHIN_SECONDS = 5
_URL_CHARS = re.compile(r"[\w\-.~:/?#\[\]@!$&'()*+,;=%]+", re.ASCII)
# A tail is the rest of a URL, usually its query string. A short word sent right after a long link ("lol",
# "ok?", "hahahahahahahahaha") must not pass for one, so a tail needs a character only a URL is likely to have,
# or some length with a digit in it (the hex and base64 of signed links).
_URL_ONLY_CHARS = set("/&=%")
TAIL_MIN_CHARS = 16


def reply(nick, level):
    return f"{nick}: {LABELS[level]} Syy: vitun ruma URL"


def level_for_length(url_chars):
    if url_chars >= MAJOR_URL_CHARS:
        return MAJOR
    if url_chars >= MINOR_URL_CHARS:
        return MINOR
    return None


def is_cut_off(message, line_bytes):
    """True if `message` looks like the first half of a split link: it ends in a URL, on a line near the limit."""
    if line_bytes < SPLIT_LINE_BYTES:
        return False
    urls = URL_PATTERN.findall(message)
    return bool(urls) and message.endswith(urls[-1])


def is_tail(message):
    """True if `message` starts with what looks like the rest of a URL, not with a word or a new link."""
    if not message or message[0].isspace():
        return False
    first = message.split(maxsplit=1)[0]
    if "://" in first or not _URL_CHARS.fullmatch(first):
        return False
    if _URL_ONLY_CHARS & set(first):
        return True
    return len(first) >= TAIL_MIN_CHARS and any(c.isdigit() for c in first)


@dataclass(frozen=True)
class Previous:
    """What is kept of a nick's last message in a channel: whether it ended in a cut-off link, and when."""
    cut_off: bool
    at: float


def judge(message, previous, now):
    """None, MINOR or MAJOR for `message`: the worst of its links by length, and MAJOR if it is the tail of a
    link the same nick's previous message (`previous`, or None) cut off a moment ago."""
    level = None
    for url in URL_PATTERN.findall(message):
        if _RANK[level_for_length(len(url))] > _RANK[level]:
            level = level_for_length(len(url))
    if previous and previous.cut_off and now - previous.at <= TAIL_WITHIN_SECONDS and is_tail(message):
        level = MAJOR
    return level


def penalty_allowed(level, last_level, last_penalty_at, now):
    """A penalty is posted unless one was posted less than COOLDOWN_SECONDS ago; within that, only a more severe
    one is (a 5+20 for the tail of a split link whose first half drew a 2+2)."""
    if last_penalty_at is None or now - last_penalty_at >= COOLDOWN_SECONDS:
        return True
    return _RANK[level] > _RANK[last_level]


@dataclass
class _Nick:
    previous: Previous
    last_level: str | None = None
    last_penalty_at: float | None = None


class LinkPenalties:
    """The state behind the decisions, per (channel, nick). An entry is dropped once both its last message and
    its last penalty are older than any rule looks back, so this stays the size of the recently active nicks."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._nicks = {}

    def check(self, channel, nick, message, line_bytes):
        """The penalty to post for `message` (MINOR or MAJOR), or None. Every message goes through here, with
        or without a link, so that the one after a cut-off link can be recognised as its tail."""
        now = self._clock()
        self._forget_old(now)
        key = (channel.lower(), nick.lower())
        entry = self._nicks.get(key)
        level = judge(message, entry.previous if entry else None, now)
        current = Previous(cut_off=is_cut_off(message, line_bytes), at=now)
        if entry is None:
            entry = self._nicks[key] = _Nick(previous=current)
        else:
            entry.previous = current
        if level is None or not penalty_allowed(level, entry.last_level, entry.last_penalty_at, now):
            return None
        entry.last_level, entry.last_penalty_at = level, now
        return level

    def _forget_old(self, now):
        keep = max(COOLDOWN_SECONDS, TAIL_WITHIN_SECONDS)
        self._nicks = {
            key: entry for key, entry in self._nicks.items()
            if now - entry.previous.at < keep
            or (entry.last_penalty_at is not None and now - entry.last_penalty_at < keep)
        }
