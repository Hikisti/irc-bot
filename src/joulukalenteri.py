"""io-tech's Christmas calendar (https://www.io-tech.fi/joulukalenteri/): a new door with a prize draw opens every
day from 1 to 24 December, and entries are open for 24 hours. The page is edited by hand and shows the current
door: "Luukku N", a "Palkintona <prize>" line, an "Osallistu arvontaan" link to the draw, and a line saying when
it opens ("Luukku N aukeaa 1.12. klo 10"). The time is read from that line, 10:00 Finnish time when the page
says nothing for today. `!joulukalenteri` shows today's door, and JoulukalenteriPoster announces each new one by
itself in every channel that has the command: at the front of the topic where the bot has op, as a message
where it has not."""
import datetime
import json
import os
import re
import threading
import traceback
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from base_command import BaseCommand
from http_session import DEFAULT_TIMEOUT_SECONDS, make_session
from joulukalenteri_video import FEED_URL, feed_params, parse_videos
from request_errors import format_request_error

PAGE_URL = "https://www.io-tech.fi/joulukalenteri/"
# What the poster has posted today, kept across restarts (gitignored; the deploy's reset leaves it alone).
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".joulukalenteri_state.json")
# WordPress's REST API gives the same server-rendered post body (doors still hidden by date) without the theme:
# about 2 KB instead of 140 KB, and no sidebar or menu text for the parser to mistake for a door.
API_URL = "https://www.io-tech.fi/wp-json/wp/v2/pages"
API_PARAMS = {"slug": "joulukalenteri", "_fields": "content.rendered"}
HELSINKI_TZ = ZoneInfo("Europe/Helsinki")
FIRST_DOOR, LAST_DOOR = 1, 24
DEFAULT_OPENING = datetime.time(10, 0)  # what the page has said every year; used when it says nothing for today
# The poster reads the page between these hours: before the opening to learn its time, after it to find the door,
# which can go up late because the page is edited by hand.
FIRST_READ_HOUR, LAST_READ_HOUR = 6, 20
FAST_READ = datetime.timedelta(minutes=1)  # from the opening, for FAST_READ_WINDOW
FAST_READ_WINDOW = datetime.timedelta(hours=2)
SLOW_READ = datetime.timedelta(minutes=15)  # the rest of the time
# A door still missing from the page this long after its opening: its video, if out, is posted without it.
VIDEO_ALONE_AFTER = datetime.timedelta(minutes=30)
# A door on the page waits this long for its video, so both go out in one topic change or one line instead of
# two: the video came 7 minutes after the door on 14 December, and the second line read as spam. The draw is
# open for 24 hours, so the wait costs nothing.
VIDEO_WAIT = datetime.timedelta(minutes=15)
# QuakeNet's TOPICLEN; the server cuts a longer topic itself, but from the end, where the old topic is.
TOPIC_MAX_BYTES = 250
PRIZE_MAX_CHARS = 120

DOOR_RE = re.compile(r"Luukku\s+(\d+)", re.I)
PRIZE_RE = re.compile(r"Palkintona\s+(.+)", re.I | re.S)
ENTRY_LINK_TEXT = "osallistu arvontaan"
OPENING_RE = re.compile(r"Luukku\s+(\d+)\s+aukeaa\s+(\d{1,2})\.\s*(\d{1,2})\.?\s+klo\s+(\d{1,2})(?:[.:](\d{2}))?", re.I)
# The door at the front of a topic, as door_topic() writes it (with or without its video, the last link of the
# part), and the " | " that joins it to the rest.
TOPIC_DOOR_RE = re.compile(r"^Luukku \d+: .*?https://\S+(?: \| |$)")


@dataclass(frozen=True)
class Door:
    number: int
    prize: str | None  # None when the page has no "Palkintona" line for it
    link: str


@dataclass(frozen=True)
class Page:
    doors: list
    openings: dict  # door number -> its opening time as the page announces it (Finnish time)


def parse_page(html, year):
    """The page's doors and announced opening times. `year` is the calendar's: the announcements give no year."""
    soup = BeautifulSoup(html, "html.parser")
    return Page(_doors(soup), _openings(soup, year))


def parse_doors(html):
    return _doors(BeautifulSoup(html, "html.parser"))


def _openings(soup, year):
    """{door number: opening time} from every "Luukku N aukeaa D.M. klo HH[.MM]" on the page."""
    openings = {}
    text = " ".join(soup.get_text(" ").split())
    for match in OPENING_RE.finditer(text):
        number, day, month, hour, minute = (int(g) if g else 0 for g in match.groups())
        try:
            openings[number] = datetime.datetime(year, month, day, hour, minute, tzinfo=HELSINKI_TZ)
        except ValueError:
            continue  # a date or time that does not exist: as if the page said nothing
    return openings


def _doors(soup):
    """Every door the page shows with an entry link, in page order. Each "Osallistu arvontaan" link belongs to
    the nearest "Luukku N" heading before it, and the "Palkintona" line between the two names its prize."""
    doors = []
    for link in soup.find_all("a", href=True):
        if not link.get_text(" ", strip=True).lower().startswith(ENTRY_LINK_TEXT):
            continue
        href = link["href"].strip()
        if not href.startswith("https://") or any(c.isspace() for c in href):
            continue
        prize = None
        for element in link.find_all_previous(["p", "strong", "b", "h2", "h3", "h4"]):
            text = " ".join(element.get_text(" ", strip=True).split())
            heading = DOOR_RE.fullmatch(text)
            if heading:
                doors.append(Door(int(heading.group(1)), prize, href))
                break
            found = PRIZE_RE.match(text)
            if found and prize is None:
                prize = found.group(1).strip()
    return doors


def todays_door_number(now):
    """Today's door by the Finnish date, whatever zone `now` is given in: the day of the month on 1-24
    December, None on any other day."""
    now = now.astimezone(HELSINKI_TZ)
    return now.day if now.month == 12 and FIRST_DOOR <= now.day <= LAST_DOOR else None


def opening_time(openings, number, now):
    """When door `number`, today's, opens: the page's announced time when it is for that door and today's date
    (a line left over from an earlier day does not count), otherwise DEFAULT_OPENING today."""
    today = now.astimezone(HELSINKI_TZ).date()
    announced = openings.get(number)
    if announced is not None and announced.date() == today:
        return announced
    return datetime.datetime.combine(today, DEFAULT_OPENING, tzinfo=HELSINKI_TZ)


def in_read_hours(now):
    """Whether the poster reads the page at `now`: on 1-24 December, FIRST_READ_HOUR-LAST_READ_HOUR."""
    return todays_door_number(now) is not None and FIRST_READ_HOUR <= now.astimezone(HELSINKI_TZ).hour < LAST_READ_HOUR


def read_interval(now, opening):
    """How long until the poster reads the page again: every minute for FAST_READ_WINDOW from the opening, and
    every SLOW_READ otherwise, but never past the opening itself."""
    if now < opening:
        return max(FAST_READ, min(SLOW_READ, opening - now))
    if now < opening + FAST_READ_WINDOW:
        return FAST_READ
    return SLOW_READ


def clock_time(moment):
    return f"{moment.astimezone(HELSINKI_TZ):%H:%M}"


def find_door(doors, number):
    return next((door for door in doors if door.number == number), None)


def _short_prize(prize):
    if len(prize) <= PRIZE_MAX_CHARS:
        return prize
    return prize[: PRIZE_MAX_CHARS - 1].rstrip() + "…"


def _video_part(video):
    return f" | Video: {video}" if video else ""


def door_message(door, video=None):
    prize = f": {_short_prize(door.prize)}" if door.prize else ""
    return (f"io-techin joulukalenteri, luukku {door.number}{prize} | "
            f"Osallistu arvontaan (aikaa 24 h): {door.link}{_video_part(video)}")


def video_message(number, video, door_missing=False):
    """The door's video, when it is posted by itself: after the door, or ahead of a door late on the page."""
    note = f" (the door is not on the page yet: {PAGE_URL})" if door_missing else ""
    return f"io-techin joulukalenteri, luukku {number} video: {video}{note}"


def opening_message(number, opening, previous_door, previous_video=None):
    """Before the opening: when today's door opens, and yesterday's door, whose draw is open until then, if known."""
    message = f"io-techin joulukalenteri: luukku {number} opens today at {clock_time(opening)}."
    if previous_door is None:
        return message
    prize = f": {_short_prize(previous_door.prize)}" if previous_door.prize else ""
    return (f"{message} Luukku {previous_door.number}{prize} is still open until then: {previous_door.link}"
            f"{_video_part(previous_video)}")


def door_topic(door, video=None):
    prize = f"{_short_prize(door.prize)} " if door.prize else ""
    # No " | " inside the door's part: TOPIC_DOOR_RE finds its end by the first one after a link.
    video_part = f" Video: {video}" if video else ""
    return f"Luukku {door.number}: {prize}{door.link}{video_part}"


def new_topic(old_topic, door, video=None):
    """The topic with `door` (and its video, if known) at the front: the previous door, if the bot put one
    there, is replaced, and the rest of the topic is kept as it was (its end is cut if the whole would be too
    long for the server). A door too long for the topic with its video goes in without it."""
    rest = TOPIC_DOOR_RE.sub("", old_topic or "", count=1).strip()
    front = door_topic(door, video)
    if len(front.encode("utf-8")) > TOPIC_MAX_BYTES:
        front = door_topic(door)
    topic = f"{front} | {rest}" if rest else front
    encoded = topic.encode("utf-8")
    if len(encoded) > TOPIC_MAX_BYTES:
        topic = encoded[:TOPIC_MAX_BYTES].decode("utf-8", "ignore").rstrip()
    return topic


def topic_has_door(topic, number):
    """Whether the topic already starts with door `number`: after a restart, a sign it was posted already."""
    return (topic or "").startswith(f"Luukku {number}: ")


def topic_needs_video(topic, number, video):
    """Whether a topic that starts with door `number` still lacks its video."""
    if not video or not topic_has_door(topic, number):
        return False
    front = TOPIC_DOOR_RE.match(topic)
    return front is not None and video not in front.group(0)


def state_to_json(day, posted, video_posted, door, video):
    """The poster's record of `day` (a date), as saved."""
    return {
        "date": day.isoformat(),
        "posted": dict(posted),
        "video_posted": dict(video_posted),
        "door": {"number": door.number, "prize": door.prize, "link": door.link} if door else None,
        "video": list(video) if video else None,
    }


def state_from_json(data, day):
    """(posted, video_posted, door, video) from a saved record, or None when it is from another day than `day`
    or not one: a restart then starts the day with nothing posted, as before the record existed."""
    try:
        if data.get("date") != day.isoformat():
            return None
        posted = {str(c): int(n) for c, n in (data.get("posted") or {}).items()}
        video_posted = {str(c): int(n) for c, n in (data.get("video_posted") or {}).items()}
        door = data.get("door")
        door = Door(int(door["number"]), door.get("prize"), str(door["link"])) if door else None
        video = data.get("video")
        video = (int(video[0]), str(video[1])) if video else None
        return posted, video_posted, door, video
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        return None


class JoulukalenteriCommand(BaseCommand):
    ALIASES = ("!joulukalenteri", "!luukku")
    ALLOW_ARGS = False
    CHANNEL_ONLY = True
    HELP = "!joulukalenteri (io-tech's open door)"
    REQUEST_TIMEOUT_SECONDS = 10
    # The video is extra: a slow feed should not hold up the door.
    FEED_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS

    def __init__(self, clock=None):
        self.session = make_session("KukistiBot-Joulukalenteri/1.0", accept_json=False)
        self.clock = clock or (lambda: datetime.datetime.now(HELSINKI_TZ))

    def fetch_page(self, now):
        """The page as read now, from the REST API or, when the API answers with anything unusable, from the
        page itself; raises when it cannot be read. A timeout or a connection error is raised at once: the site
        is down, and trying the page as well would only double the wait."""
        try:
            html = self._fetch_api_html()
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            raise
        except Exception as e:
            print(f"Joulukalenteri: REST API unusable ({e}), reading the page")
            html = self._fetch_page_html()
        return parse_page(html, now.astimezone(HELSINKI_TZ).year)

    def _fetch_api_html(self):
        response = self.session.get(API_URL, params=API_PARAMS, timeout=self.REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
        pages = response.json()
        html = pages[0]["content"]["rendered"] if isinstance(pages, list) and pages else None
        if not isinstance(html, str):
            raise ValueError("no content.rendered in the response")
        return html

    def _fetch_page_html(self):
        response = self.session.get(PAGE_URL, timeout=self.REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.text

    def fetch_videos(self, now):
        """{door number: video link} from the YouTube feed; raises when it cannot be read."""
        response = self.session.get(FEED_URL, params=feed_params(now), timeout=self.FEED_TIMEOUT_SECONDS)
        response.raise_for_status()
        return parse_videos(response.text, now.astimezone(HELSINKI_TZ).year, HELSINKI_TZ)

    def video_for(self, number, now):
        """Door `number`'s video, or None when it is not out yet or the feed cannot be read."""
        try:
            return self.fetch_videos(now).get(number)
        except Exception as e:
            print(f"Joulukalenteri: video feed read failed: {e}")
            return None

    def execute(self, args=None) -> str:
        now = self.clock()
        number = todays_door_number(now)
        if number is None:
            return f"io-techin joulukalenteri: no door today; one opens every day {FIRST_DOOR}.-{LAST_DOOR}.12."
        try:
            page = self.fetch_page(now)
        except Exception as e:
            return format_request_error(e, "io-tech")
        opening = opening_time(page.openings, number, now)
        if now < opening:
            previous = find_door(page.doors, number - 1)
            video = self.video_for(previous.number, now) if previous else None
            return opening_message(number, opening, previous, video)
        door = find_door(page.doors, number)
        if door is None:
            return (f"io-techin joulukalenteri: luukku {number} is not on the page yet: {PAGE_URL}"
                    f"{_video_part(self.video_for(number, now))}")
        return door_message(door, self.video_for(number, now))


class JoulukalenteriPoster:
    """On 1-24 December, reads the page (as often as read_interval() says) until it shows today's door and its
    opening time has come, then announces it in each of its channels: where the bot has op, only in the topic,
    and elsewhere only as a message, because both at once read as spam. The door's YouTube video goes in the same
    topic or line when it is out, and the door waits up to VIDEO_WAIT from when it is first seen on the page for
    it; past that the feed is read on the same schedule and the video, when it comes, is
    added to the topic where the bot has op and the topic still starts with the door, and is otherwise posted by
    itself. A door still missing VIDEO_ALONE_AFTER past its
    opening does not hold up its video, which is then posted first. Once a day per channel; a channel whose topic
    already starts with today's door (a restart after the post) is skipped, video included, since whether it was
    posted cannot be told and posting it twice is the worse mistake. What was posted is kept in `state_file`
    (when given), so a restart posts nothing again; a channel whose topic the server has not yet sent after a
    join waits. When the bot gains op in a channel after the
    door was posted, the door goes in the topic then, unless it is there already. An edit that takes it out
    later is left alone, so the bot never fights over the topic."""
    CHECK_SECONDS = 60
    VIDEO_WAIT = VIDEO_WAIT

    def __init__(self, irc_bot, command, channels, clock=None, state_file=None):
        self.irc_bot = irc_bot
        self.command = command
        self.channels = channels
        self.clock = clock or (lambda: datetime.datetime.now(HELSINKI_TZ))
        self._posted = {}  # channel -> the door number last posted there
        self._video_posted = {}  # channel -> the door number whose video was last posted there
        self._next_read = None  # no page or feed read before this
        self._opening = None  # today's opening time as last read, so a changed one is logged once
        self._door = None  # the door this poster last posted, for the topic when op comes later
        self._video = None  # (door number, video link) last found, for the topic
        self._door_seen = None  # (door number, when it was first seen on the page), for VIDEO_WAIT
        self._was_op = {}  # channel -> whether the bot had op at the last check
        self.state_file = state_file
        self._load()

    def _load(self):
        if not self.state_file:
            return
        try:
            with open(self.state_file, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            print(f"Joulukalenteri: could not read {os.path.basename(self.state_file)}: {e}")
            return
        state = state_from_json(data, self.clock().astimezone(HELSINKI_TZ).date())
        if state is not None:
            self._posted, self._video_posted, self._door, self._video = state
            print(f"Joulukalenteri: already posted today: {self._posted or 'nothing'}, videos: "
                  f"{self._video_posted or 'none'}")

    def _save(self):
        if not self.state_file:
            return
        data = state_to_json(self.clock().astimezone(HELSINKI_TZ).date(), self._posted, self._video_posted,
                             self._door, self._video)
        try:
            temporary = f"{self.state_file}.tmp"
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(temporary, self.state_file)  # never a half-written record, even if the bot dies here
        except OSError as e:
            # Not fatal: today's record stays in memory, and only a restart could post again.
            print(f"Joulukalenteri: could not write {os.path.basename(self.state_file)}: {e}")

    def start(self):
        threading.Thread(target=self.run, args=(threading.Event(),), daemon=True).start()

    def run(self, stop_event):
        while not stop_event.is_set():
            self.tick()
            stop_event.wait(self.CHECK_SECONDS)

    def tick(self):
        try:
            self._check()
        except Exception as e:
            print(f"Joulukalenteri: check failed: {e}")
            traceback.print_exc()

    def _check(self):
        now = self.clock().astimezone(HELSINKI_TZ)
        self._topic_on_op(todays_door_number(now))
        if not in_read_hours(now):
            return
        number = todays_door_number(now)
        state = self.irc_bot.channel_state
        waiting_door, waiting_video = [], []
        for channel in self.channels:
            if self._posted.get(channel) == number:
                if self._video_posted.get(channel) != number:
                    waiting_video.append(channel)
                continue
            topic = state.topic(channel)
            if topic is None:
                continue  # not joined yet (just after a restart): nothing is known, and a post would be lost
            if topic_has_door(topic, number):
                self._posted[channel] = number
                self._video_posted[channel] = number
                self._save()
                print(f"Joulukalenteri: {channel}: the topic already has luukku {number}, not posting it again")
                continue
            waiting_door.append(channel)
        if not (waiting_door or waiting_video) or (self._next_read is not None and now < self._next_read):
            return
        if waiting_door:
            self._post_door(now, number, waiting_door)
        else:
            self._next_read = now + read_interval(now, self._known_opening(now, number))
            self._post_video(now, number, waiting_video)

    def _known_video(self, number):
        return self._video[1] if self._video is not None and self._video[0] == number else None

    def _topic_on_op(self, number):
        """Puts today's posted door, with its video if known, in the topic of each channel where the bot has
        just gained op, unless it is there already. Only on the change to op: an edit that later takes the door
        out is left alone."""
        state = self.irc_bot.channel_state
        for channel in self.channels:
            op = state.is_op(channel)
            gained = op and not self._was_op.get(channel, False)
            self._was_op[channel] = op
            door = self._door
            if not gained or number is None or door is None or door.number != number:
                continue
            topic, video = state.topic(channel), self._known_video(number)
            if topic_has_door(topic, number) and not topic_needs_video(topic, number, video):
                continue
            print(f"Joulukalenteri: {channel}: got op, putting luukku {number} in the topic")
            self.irc_bot.set_topic(channel, new_topic(topic, door, video))

    def _known_opening(self, now, number):
        """Today's opening time as last read, or the default when none has been read today."""
        if self._opening is not None and self._opening.date() == now.date():
            return self._opening
        return opening_time({}, number, now)

    def _post_door(self, now, number, channels):
        state = self.irc_bot.channel_state
        try:
            page = self.command.fetch_page(now)
        except Exception as e:
            print(f"Joulukalenteri: page read failed: {e}")
            self._next_read = now + read_interval(now, self._known_opening(now, number))
            return
        opening = opening_time(page.openings, number, now)
        if opening != self._opening:
            print(f"Joulukalenteri: luukku {number} opens at {clock_time(opening)}")
            self._opening = opening
        self._next_read = now + read_interval(now, opening)
        if now < opening:
            return
        needs_video = [channel for channel in channels if self._video_posted.get(channel) != number]
        door = find_door(page.doors, number)
        if door is None:  # not on the page yet; a later read looks again
            if needs_video and now >= opening + VIDEO_ALONE_AFTER:
                self._post_video(now, number, needs_video, door_missing=True)
            return
        video = self.command.video_for(number, now) if needs_video else None
        if self._door_seen is None or self._door_seen[0] != number:
            self._door_seen = (number, now)
        if needs_video and video is None and now < self._door_seen[1] + self.VIDEO_WAIT:
            if self._door_seen[1] == now:
                print(f"Joulukalenteri: luukku {number} is on the page, waiting up to "
                      f"{int(self.VIDEO_WAIT.total_seconds() // 60)} min for its video")
            return
        self._door = door
        if video:
            self._video = (number, video)
        topic_video = video or self._known_video(number)  # a video posted ahead of a late door goes in too
        for channel in channels:
            self._posted[channel] = number
            with_video = video if channel in needs_video else None
            if with_video:
                self._video_posted[channel] = number
            self._save()  # before the send: a crash between the two loses a line rather than doubling it
            if state.is_op(channel):
                print(f"Joulukalenteri: {channel}: putting luukku {number} in the topic, no message")
                self.irc_bot.set_topic(channel, new_topic(state.topic(channel), door, topic_video))
            else:
                print(f"Joulukalenteri: {channel}: no op, posting luukku {number}"
                      f"{' with its video' if with_video else ''}")
                self.irc_bot.send_message(channel, door_message(door, with_video))

    def _post_video(self, now, number, channels, door_missing=False):
        video = self.command.video_for(number, now)
        if video is None:
            return  # not out yet; a later read looks again
        self._video = (number, video)
        state = self.irc_bot.channel_state
        for channel in channels:
            self._video_posted[channel] = number
            self._save()
            topic = state.topic(channel)
            door = self._door
            # The door in the topic gets its video there instead of a message, where the topic still starts with it.
            if (not door_missing and door is not None and door.number == number and state.is_op(channel)
                    and topic_needs_video(topic, number, video)):
                print(f"Joulukalenteri: {channel}: adding luukku {number}'s video to the topic, no message")
                self.irc_bot.set_topic(channel, new_topic(topic, door, video))
                continue
            ahead = " ahead of its door" if door_missing else ""
            print(f"Joulukalenteri: {channel}: posting luukku {number}'s video{ahead}")
            self.irc_bot.send_message(channel, video_message(number, video, door_missing))
