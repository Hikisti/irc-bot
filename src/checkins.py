"""!checkins: a channel's own Untappd check-ins, announced as they are made, for the people who signed up for it.

Off at two levels: the command is channel-only, and only people who sign up themselves are followed. A signup
is proved with a one-time code the person puts in their Untappd profile's About You text, so nobody can sign up a stranger's public
profile. Only the signups are stored (the channel, the nick and the Untappd name, a person's own choice); nothing
from Untappd is, which keeps within the API terms' 24-hour cache rule. The venue and the check-in comment are
never posted: one would tell the channel where someone is right now, the other is someone else's free text.
"""
import datetime
import re
import secrets
import sqlite3
import sys
import threading
import time
import traceback

import beer_command
import database
from beer_command import (ATTRIBUTION, RATE_LIMITED, RATINGS_RESERVE, UNEXPECTED_REPLY, UntappdClient, _details,
                          _is_int, _is_rating, _line, _RateLimited, _Redirected, _text, format_abv)
from request_errors import format_request_error

# Untappd names are letters, digits, "_", "-" and "."; one that starts with a letter or digit can't be a path
# segment such as "..", since it goes into the call's path and the check-in link.
NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
# 5 people polled every 10 minutes is 30 of the key's 100 calls an hour, shared with !beer, !brewery, !trending.
MAX_FOLLOWED = 5
POLL_SECONDS = 600
CODE_SECONDS = 1800      # how long a signup code stays valid
CHECK_GAP_SECONDS = 30   # the least time between two profile checks for one pending signup
# More new check-ins than this in one round (a backlog, or a feed that ignored min_id) are not all posted.
MAX_PER_ROUND = 3
# Above any real id, and keeps a broken reply's huge id from pushing a line past IRC's limit or `last_seen` past
# every later check-in.
MAX_CHECKIN_ID = 10**12
MAX_FAILURES = 3         # failed polls in a row before a profile is no longer polled until it signs up again
USAGE = ("Usage: !checkins add <untappd-name> to have your check-ins announced here, !checkins remove, "
         "or !checkins to list who is followed (e.g., !checkins add olutmies)")


# QuakeNet folds nicks the RFC 1459 way (its welcome says CASEMAPPING=rfc1459): besides A-Z, the characters
# [ ] \ ~ are the capitals of { } | ^, so "Matti[" and "matti{" are one nick there and must be one here.
_RFC1459_LOWER = str.maketrans("[]\\~", "{}|^")


def nick_key(nick):
    """`nick` folded the way the IRC server compares nicks."""
    return nick.lower().translate(_RFC1459_LOWER)


def _journal(action, e):
    print(f"Check-ins: failed to {action}: {type(e).__name__}: {e}")


# --- The signups, in the database ---

def follows():
    """Every signup as (channel, nick, untappd name, untappd uid), or None if the database cannot be read."""
    try:
        with database.connect() as conn:
            return conn.execute(
                "SELECT channel, nick, untappd_name, untappd_uid FROM checkin_follows ORDER BY at").fetchall()
    except (sqlite3.Error, OSError) as e:
        _journal("read the signups", e)
        return None


def add_follow(channel, nick, name, uid, now=None):
    """Stores `nick`'s signup as `name` (account `uid`) in `channel`, replacing an earlier one of that nick. True
    if stored."""
    at = (now or datetime.datetime.now(datetime.UTC)).isoformat(timespec="seconds")
    try:
        with database.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO checkin_follows (channel, nick_key, nick, untappd_name, untappd_uid, at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (channel.lower(), nick_key(nick), nick, name, uid, at),
            )
        return True
    except (sqlite3.Error, OSError) as e:
        _journal("save a signup", e)
        return False


def remove_follow(channel, nick):
    """Deletes `nick`'s signup in `channel`: True if there was one, False if not, None if the database cannot
    be reached."""
    try:
        with database.connect() as conn:
            deleted = conn.execute("DELETE FROM checkin_follows WHERE channel = ? AND nick_key = ?",
                                   (channel.lower(), nick_key(nick))).rowcount
        return deleted > 0
    except (sqlite3.Error, OSError) as e:
        _journal("delete a signup", e)
        return None


def drop_signups_outside(channels):
    """Deletes the signups of every channel not in `channels` (the channels channels.toml gives !checkins), and
    returns how many went, or None if the database cannot be reached. A person signed up for one channel; a
    channel that drops the command shouldn't bring their announcements back if it is ever added again."""
    keep = sorted({channel.lower() for channel in channels})
    try:
        with database.connect() as conn:
            return conn.execute(
                f"DELETE FROM checkin_follows WHERE channel NOT IN ({', '.join('?' * len(keep))})", keep).rowcount
    except (sqlite3.Error, OSError) as e:
        _journal("drop the signups of channels without !checkins", e)
        return None


# --- Decisions, without a network ---

def valid_name(name):
    return isinstance(name, str) and NAME_PATTERN.fullmatch(name) is not None


def signup_refusal(rows, channel, nick, name):
    """Why `nick` can't sign up as `name` in `channel` given the stored `rows`, or None if they can. A nick
    that is already signed up there may change its name; the cap counts distinct Untappd names, since one
    name followed in two channels is polled once."""
    channel, own_key, name_key = channel.lower(), nick_key(nick), name.casefold()
    for row_channel, row_nick, row_name, *_ in rows:
        if row_channel == channel and row_name.casefold() == name_key:
            if nick_key(row_nick) == own_key:
                return f"{name}'s check-ins are already announced here."
            return f"{name} is already followed here, as {row_nick}."
    names = {row[2].casefold() for row in rows}
    names -= {row[2].casefold() for row in rows if row[0] == channel and nick_key(row[1]) == own_key}
    if name_key not in names and len(names) >= MAX_FOLLOWED:
        return f"Already following {MAX_FOLLOWED} people, the most the hourly call limit allows."
    return None


def bio_verdict(user, name, code):
    """Whether `response.user` of a user-info reply proves that `name` is the profile whose bio has `code`:
    (True, the name as Untappd writes it, the account's uid) or (False, the reason to give, None). The uid is
    what the signup is bound to, because the name is only what the account is called today. The bio is what Untappd's profile
    settings call "About You", so that is what the replies name (a code saved there came back at once,
    2026-12-17)."""
    if not isinstance(user, dict) or not _is_int(user.get("uid")):
        return False, UNEXPECTED_REPLY, None
    user_name = user.get("user_name")
    if not isinstance(user_name, str) or user_name.casefold() != name.casefold() or not valid_name(user_name):
        return False, f"No Untappd profile named {name}. {ATTRIBUTION}", None
    # An int (0/1) in the reply, not a bool (probed 2026-12-13).
    if user.get("is_private"):
        return False, f"{user_name}'s profile is private, so its check-ins can't be read. {ATTRIBUTION}", None
    bio = user.get("bio")
    if not isinstance(bio, str) or code.casefold() not in bio.casefold():
        return False, (f"The code isn't in {user_name}'s Untappd profile yet: put {code} in About You "
                       f"(Profile Settings) and try again "
                       f"(it can take a minute to show)."), None
    return True, user_name, user["uid"]


def checkin_items(reply):
    """The check-ins of a `/user/checkins` reply as dicts with an int `checkin_id` between 1 and MAX_CHECKIN_ID,
    or None when the reply has no check-in list at all (another shape, which is not the same as no check-ins)."""
    checkins = reply.get("checkins") if isinstance(reply, dict) else None
    items = checkins.get("items") if isinstance(checkins, dict) else None
    if not isinstance(items, list):
        return None
    return [item for item in items if isinstance(item, dict) and _is_int(item.get("checkin_id"))
            and 0 < item["checkin_id"] < MAX_CHECKIN_ID]


def checkin_uid(item):
    """The uid of the account that made a check-in, or None when the item doesn't say."""
    user = item.get("user")
    uid = user.get("uid") if isinstance(user, dict) else None
    return uid if _is_int(uid) else None


def own_checkins(items, uid):
    """The check-ins of `items` made by account `uid`, and how many were not. A check-in that doesn't say whose
    it is counts as not: posting another person's activity is the worse mistake."""
    own = [item for item in items if checkin_uid(item) == uid]
    return own, len(items) - len(own)


def new_checkins(items, last_seen):
    """The check-ins of `items` newer than `last_seen`, oldest first, the newest MAX_PER_ROUND of them; the
    newest id among all of them (or `last_seen`); and how many newer ones were left out. Newer is checked here even though the call asks only for
    newer ones, so a feed that ignored min_id posts nothing twice."""
    unique = {item["checkin_id"]: item for item in items}  # an id listed twice is posted once
    newer = sorted((item for item in unique.values() if item["checkin_id"] > last_seen),
                   key=lambda item: item["checkin_id"])
    newest = max((item["checkin_id"] for item in items), default=last_seen)
    return newer[-MAX_PER_ROUND:], max(newest, last_seen), max(len(newer) - MAX_PER_ROUND, 0)


def format_checkin(item, nick, user_name):
    """The channel line for one check-in of `user_name`, signed up as `nick`, read like format_beer(): an
    odd field is left out, never an error. None when there is no beer name. The venue and the comment are
    never read. The Untappd name goes next to the nick because nicks are not owned: a line under a nick
    someone else usually uses still says whose check-in it is (security audit, 2026-12-17)."""
    beer = item.get("beer")
    name = _text(beer.get("beer_name")) if isinstance(beer, dict) else None
    if not name:
        return None
    brewery = item.get("brewery")
    brewery_name = brewery.get("brewery_name") if isinstance(brewery, dict) else None
    details = _details((beer.get("beer_style"), format_abv(beer.get("beer_abv")), brewery_name))
    rating = item.get("rating_score")
    rated = f" - rated {rating:g}/5" if _is_rating(rating) and rating <= 5 else ""
    link = f"https://untappd.com/user/{user_name}/checkin/{item['checkin_id']}"
    return _line(f"Check-in: {nick} ({user_name}) - ", name, details, f"{rated} - {link} {ATTRIBUTION}")


def round_fits(available, calls):
    """Whether a round of `calls` calls may run with `available` left: a round is skipped, never cut short,
    unless RATINGS_RESERVE calls stay free for the lookups people ask for."""
    return available >= RATINGS_RESERVE + calls


# --- The command ---

class CheckinsCommand(UntappdClient):
    """Signs people up, takes them off and lists them; CheckinsPoster does the announcing."""

    ALIASES = ("!checkins",)
    CHANNEL_ONLY = True
    needs_nick = True
    HELP = "!checkins [add <name>|remove]"

    def __init__(self, clock=time.monotonic):
        super().__init__()
        self.clock = clock
        # (channel, nick_key) -> (name, code, created). In memory only: a restart just means asking
        # for a new code.
        self._pending = {}
        # (channel, nick_key) -> when its profile was last checked, whichever name it asked for, so
        # switching names can't make a check every message.
        self._last_check = {}

    def execute(self, args, channel=None, nick=None):
        words = (args or "").split()
        if not words:
            return self._list(channel)
        if words[0].lower() == "add" and len(words) == 2:
            return self._add(channel, nick, words[1])
        if words[0].lower() == "remove" and len(words) == 1:
            return self._remove(channel, nick)
        return USAGE

    def _list(self, channel):
        rows = follows()
        if rows is None:
            return "Error: could not read who is followed, try again later."
        here = [f"{nick} ({name})" for row_channel, nick, name, *_ in rows if row_channel == channel.lower()]
        if not here:
            return "Nobody's check-ins are announced here yet. !checkins add <untappd-name> to sign up."
        return f"Check-ins announced here: {', '.join(here)}. {ATTRIBUTION}"

    def _remove(self, channel, nick):
        self._pending.pop((channel.lower(), nick_key(nick)), None)
        removed = remove_follow(channel, nick)
        if removed is None:
            return "Error: could not remove the signup, try again later."
        if not removed:
            return f"{nick}, your check-ins weren't being announced here."
        return f"{nick}, your check-ins are no longer announced here."

    def _add(self, channel, nick, name):
        if not valid_name(name):
            return "That isn't an Untappd name: letters, digits, _, - and . only."
        rows = follows()
        if rows is None:
            return "Error: could not read who is followed, try again later."
        refusal = signup_refusal(rows, channel, nick, name)
        if refusal:
            return refusal

        key = (channel.lower(), nick_key(nick))
        now = self.clock()
        pending = self._pending.get(key)
        if pending and (pending[0].casefold() != name.casefold() or now - pending[2] >= CODE_SECONDS):
            pending = None
        if pending is None:
            code = f"kukisti-{secrets.token_hex(3)}"
            self._pending = {k: v for k, v in self._pending.items() if now - v[2] < CODE_SECONDS}
            self._pending[key] = (name, code, now)
            return (f"{nick}: to show {name} is yours, put {code} in About You in your Untappd "
                    f"Profile Settings, then type !checkins add {name} again within {CODE_SECONDS // 60} "
                    f"minutes. The code can come out afterwards.")

        checked = self._last_check.get(key)
        if checked is not None and now - checked < CHECK_GAP_SECONDS:
            return f"{nick}: wait half a minute before checking the profile again."
        self._last_check = {k: v for k, v in self._last_check.items() if now - v < CHECK_GAP_SECONDS}
        self._last_check[key] = now
        code = pending[1]
        return self._answer(lambda: self._confirm(channel, nick, name, code))

    def _confirm(self, channel, nick, name, code):
        # Never from the cache: the code was only just put in the bio.
        reply = self._get(f"/user/info/{name}", {"compact": "true"})
        proved, said, uid = bio_verdict(reply.get("user") if isinstance(reply, dict) else None, name, code)
        if not proved:
            return said
        if not add_follow(channel, nick, said, uid):
            return "Error: could not save the signup, try again later."
        self._pending.pop((channel.lower(), nick_key(nick)), None)
        print("Check-ins: a signup was confirmed")
        return (f"{nick}: {said}'s new check-ins will be announced here from the next round, within "
                f"{POLL_SECONDS // 60} minutes. The code can come out of About You now.")

    def _answer(self, lookup):
        """UntappdClient's, except that an unknown name answers 404 here rather than an error line."""
        if not self.client_id or not self.client_secret:
            return "Error: UNTAPPD_CLIENT_ID and UNTAPPD_CLIENT_SECRET are not set in environment."
        try:
            return lookup()
        except _RateLimited:
            return RATE_LIMITED
        except _Redirected:
            return UNEXPECTED_REPLY
        except Exception as e:
            response = getattr(e, "response", None)
            if getattr(response, "status_code", None) == 404:
                return f"No Untappd profile by that name. {ATTRIBUTION}"
            return format_request_error(e, "Untappd")


# --- The poster ---

class CheckinsPoster:
    """Every POLL_SECONDS, one call per followed Untappd account, and each new check-in posted to every channel
    (among `channels`) that follows it, with the nick that signed up there. The account is polled by its name
    but known by its uid: a check-in by any other account (the name renamed away and taken by someone else) is
    never posted, and polls that bring only such check-ins count as failed. The first round for an account
    (after its signup, or a restart) only notes its newest check-in, so nothing older is ever posted, and
    check-ins made while the bot was down are skipped by design. What was seen is kept in memory only."""

    def __init__(self, irc_bot, channels, client=None):
        self.irc_bot = irc_bot
        self.channels = {channel.lower(): channel for channel in channels}
        # Its own client, so its own session: the command's is used by the listener thread.
        self.client = client or UntappdClient()
        self._last_seen = {}   # uid -> the newest checkin_id seen
        self._failures = {}    # uid -> failed polls in a row
        self._dropped = set()  # uids no longer polled until they sign up again

    def start(self):
        threading.Thread(target=self.run, args=(threading.Event(),), daemon=True).start()

    def run(self, stop_event):
        while not stop_event.is_set():
            self.tick()
            stop_event.wait(POLL_SECONDS)

    def tick(self):
        try:
            self._round()
        except Exception as e:
            print(f"Check-ins: round failed: {e}")
            traceback.print_exc()

    def _targets(self):
        """{uid: (the name as stored, [(channel, nick), ...])} for the signups in our channels."""
        rows = follows() or []
        targets = {}
        for row_channel, nick, name, uid in rows:
            if row_channel in self.channels and valid_name(name) and _is_int(uid):
                entry = targets.setdefault(uid, (name, []))
                entry[1].append((self.channels[row_channel], nick))
        return targets

    def _round(self):
        if not self.client.client_id or not self.client.client_secret:
            return
        targets = self._targets()
        # An account no longer followed is forgotten, so signing up again starts afresh.
        for state in (self._last_seen, self._failures):
            for key in [key for key in state if key not in targets]:
                del state[key]
        self._dropped &= set(targets)
        due = [key for key in targets if key not in self._dropped]
        if not due:
            return
        if not round_fits(beer_command.BUDGET.available(), len(due)):
            print(f"Check-ins: round skipped, fewer than {RATINGS_RESERVE + len(due)} Untappd calls left")
            return
        for key in due:
            name, readers = targets[key]
            try:
                self._poll(key, name, readers)
            except _RateLimited:
                print("Check-ins: Untappd's call limit reached, the rest of the round skipped")
                return

    def _poll(self, key, name, readers):
        last_seen = self._last_seen.get(key)
        params = {"limit": 1} if last_seen is None else {"limit": 10, "min_id": last_seen}
        try:
            items = checkin_items(self.client._get(f"/user/checkins/{name}", params))
        except _RateLimited:
            raise
        except Exception as e:
            items = None
            print(f"Check-ins: a poll failed ({type(e).__name__})")
        if items is None:
            self._failed(key)
            return
        items, others = own_checkins(items, key)
        if others:
            print(f"Check-ins: {others} check-ins under a followed name belong to another account "
                  f"(renamed?), not posted")
            self._failed(key)
        else:
            self._failures.pop(key, None)
        if last_seen is None:
            # No check-in of its own yet: no starting point, so the next round seeds again rather than treating
            # every older check-in as new.
            if items:
                self._last_seen[key] = max(item["checkin_id"] for item in items)
            return
        posted, self._last_seen[key], skipped = new_checkins(items, last_seen)
        if skipped:
            print(f"Check-ins: {skipped} older new check-ins of one profile left out, more than {MAX_PER_ROUND} in a round")
        if not posted:
            return
        # Read again just before posting: a round's polls take seconds, and someone removed meanwhile (by
        # !checkins remove or the owner's command) must not be announced once more.
        current = self._targets().get(key)
        if current is None:
            print(f"Check-ins: {len(posted)} new check-ins not posted, the signup is gone (removed during the round?)")
            return
        name, readers = current
        for item in posted:
            for channel, nick in readers:
                line = format_checkin(item, nick, name)
                if line:
                    self.irc_bot.send_message(channel, line)
        print(f"Check-ins: {len(posted)} posted")

    def _failed(self, key):
        self._failures[key] = self._failures.get(key, 0) + 1
        if self._failures[key] >= MAX_FAILURES:
            self._dropped.add(key)
            print(f"Check-ins: a followed profile failed {MAX_FAILURES} polls in a row (private now, renamed or gone?), "
                  f"no longer polled until it is removed and signed up again")


# --- The owner's command line, run on the server ---

OWNER_USAGE = ("usage: python3 src/checkins.py list\n"
               "       python3 src/checkins.py remove <channel> <nick>")


def owner_command(argv, out=print):
    """The owner's way to see every signup and to remove one, from a shell on the server: nicks aren't owned
    on IRC, so the bot has no way to tell the owner's `!checkins remove <nick>` from anyone else's. The
    poster reads the signups again before it posts, so nothing more is posted for a removed one. The exit status: 0
    done, 1 nothing to remove, 2 a usage or database error."""
    if argv == ["list"]:
        rows = follows()
        if rows is None:
            out("error: could not read the signups")
            return 2
        for channel, nick, name, uid in rows:
            out(f"{channel}  {nick}  ({name}, uid {uid})")
        if not rows:
            out("no signups")
        return 0
    if len(argv) == 3 and argv[0] == "remove":
        channel, nick = argv[1], argv[2]
        removed = remove_follow(channel, nick)
        if removed is None:
            out("error: could not reach the database")
            return 2
        if not removed:
            out(f"no signup for {nick} in {channel}")
            return 1
        out(f"removed {nick} in {channel}; nothing more is posted for it")
        return 0
    out(OWNER_USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(owner_command(sys.argv[1:]))
