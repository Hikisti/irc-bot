import datetime
import json
from unittest.mock import MagicMock

import pytest
import requests
from tests.conftest import make_json_response

from channel_state import ChannelState
from joulukalenteri import (
    API_URL,
    PAGE_URL,
    HELSINKI_TZ,
    TOPIC_MAX_BYTES,
    Door,
    JoulukalenteriCommand,
    JoulukalenteriPoster,
    door_message,
    find_door,
    in_read_hours,
    new_topic,
    opening_time,
    parse_doors,
    parse_page,
    read_interval,
    state_from_json,
    state_to_json,
    todays_door_number,
    topic_needs_video,
    video_message,
)
from joulukalenteri_video import CHANNEL_ID, FEED_URL, feed_params, parse_videos

LINK = "https://gleam.io/71RKr/io-techin-tekniikkajoulukalenteri-2026-luukku-1"


def page(*doors, opening="Luukku 1 </strong>aukeaa 1.12. klo 10"):
    """The calendar page as it was on 1.12.2026, with `doors` as (number, prize line or None, link) in it, and
    `opening` as its "Luukku N aukeaa" line (None leaves it out)."""
    opening_line = f"<p><strong>{opening}</p>" if opening else ""
    sections = "".join(
        f"<p><strong>Luukku {number}</strong></p>\n"
        + (f"<p>{prize}</p>\n" if prize else "")
        + f'<ul>\n<li><a href="{link}" target="_blank" rel="noopener">Osallistu arvontaan</a></li>\n</ul>\n'
        for number, prize, link in doors
    )
    return f"""<html><body><div class="post-content style-light std-block-padding">
<h3>io-techin tekniikkajoulukalenteri 2026</h3>
<p>Uusi luukku ja tuotearvonta julkaistaan io-techin Youtube-kanavalla joka päivä 1.-24. joulukuuta klo 10.</p>
<ul><li><a href="https://www.youtube.com/io-tech?sub_confirmation=1">Tilaa io-techin Youtube-kanava</a></li></ul>
<p>24 luukkua ja 24 tuotearvontaa.</p>
<p>&nbsp;</p>
</p>
{sections}<p>

<p>&nbsp;</p>
{opening_line}
<p>Voittajiin otetaan yhteyttä henkilökohtaisesti sähköpostilla. Arvontaan osallistumisaikaa on 24 tuntia.</p>
</div></body></html>"""


DOOR_1_PAGE = page((1, "Palkintona Samsung 27&#8243; Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö", LINK))
DOOR_1 = Door(1, "Samsung 27″ Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö", LINK)


def helsinki(day, hour, minute=0, second=0, month=12):
    return datetime.datetime(2026, month, day, hour, minute, second, tzinfo=HELSINKI_TZ)


class TestParseDoors:
    def test_the_page_as_it_was_on_the_first_day(self):
        assert parse_doors(DOOR_1_PAGE) == [DOOR_1]

    def test_a_door_without_a_prize_line(self):
        assert parse_doors(page((2, None, LINK))) == [Door(2, None, LINK)]

    def test_each_link_gets_its_own_door_and_prize(self):
        html = page((1, "Palkintona Näyttö", LINK), (2, "Palkintona Hiiri", "https://gleam.io/x/luukku-2"))
        assert parse_doors(html) == [Door(1, "Näyttö", LINK), Door(2, "Hiiri", "https://gleam.io/x/luukku-2")]

    def test_no_door_before_one_is_published(self):
        assert parse_doors(page()) == []

    @pytest.mark.parametrize("link", ["javascript:alert(1)", "http://gleam.io/x", "https://gleam.io/a b"])
    def test_a_link_that_is_not_plain_https_is_left_out(self, link):
        assert parse_doors(page((1, "Palkintona X", link))) == []

    def test_an_unrelated_page_has_none(self):
        assert parse_doors("<html><body><p>Luukku 3</p><a href='https://x'>muu</a></body></html>") == []
        assert parse_doors("") == []


class TestWhichDoor:
    @pytest.mark.parametrize("now, number", [
        (helsinki(1, 0), 1),
        (helsinki(2, 9, 59), 2),
        (helsinki(24, 23, 59), 24),
        (helsinki(25, 0), None),
        (helsinki(30, 23, 59, month=11), None),
    ])
    def test_todays_door_is_the_day_of_1_to_24_december(self, now, number):
        assert todays_door_number(now) == number

    def test_the_day_is_the_finnish_one(self):
        # 30.11. 22:30 UTC is already 1.12. 00:30 in Finland, and 24.12. 22:30 UTC already the 25th.
        assert todays_door_number(datetime.datetime(2026, 11, 30, 22, 30, tzinfo=datetime.UTC)) == 1
        assert todays_door_number(datetime.datetime(2026, 12, 24, 22, 30, tzinfo=datetime.UTC)) is None

    @pytest.mark.parametrize("now, reads", [
        (helsinki(3, 5, 59), False),
        (helsinki(3, 6), True),
        (helsinki(3, 19, 59), True),
        (helsinki(3, 20), False),
        (helsinki(25, 10), False),
        (datetime.datetime(2026, 12, 3, 4, 0, tzinfo=datetime.UTC), True),  # 06:00 in Finland
    ])
    def test_the_read_hours(self, now, reads):
        assert in_read_hours(now) is reads

    def test_find_door(self):
        assert find_door([DOOR_1], 1) == DOOR_1
        assert find_door([DOOR_1], 2) is None


class TestOpeningTime:
    def test_the_page_as_it_was_on_the_first_day(self):
        assert parse_page(DOOR_1_PAGE, 2026).openings == {1: helsinki(1, 10)}

    @pytest.mark.parametrize("line, when", [
        ("Luukku 2 </strong>aukeaa 2.12. klo 12", helsinki(2, 12)),
        ("Luukku 2 </strong>aukeaa 2.12 klo 12.30", helsinki(2, 12, 30)),
        ("Luukku 2</strong> aukeaa 2. 12. klo 9:15", helsinki(2, 9, 15)),
        ("luukku 2 </strong>AUKEAA 2.12. KLO 10", helsinki(2, 10)),
    ])
    def test_the_ways_the_line_can_be_written(self, line, when):
        assert parse_page(page(opening=line), 2026).openings == {2: when}

    @pytest.mark.parametrize("line", ["Luukku 2 </strong>aukeaa 32.12. klo 10", "Luukku 2 </strong>aukeaa 2.12. klo 25",
                                      "Luukku 2 </strong>aukeaa pian", None])
    def test_no_time_or_one_that_does_not_exist(self, line):
        assert parse_page(page(opening=line), 2026).openings == {}

    def test_an_announced_time_for_today_is_used(self):
        assert opening_time({2: helsinki(2, 12)}, 2, helsinki(2, 8)) == helsinki(2, 12)

    def test_ten_when_the_page_says_nothing(self):
        assert opening_time({}, 2, helsinki(2, 8)) == helsinki(2, 10)

    def test_a_line_left_from_yesterday_does_not_count(self):
        assert opening_time({1: helsinki(1, 12)}, 2, helsinki(2, 8)) == helsinki(2, 10)

    def test_another_date_for_todays_door_does_not_count(self):
        assert opening_time({2: helsinki(3, 12)}, 2, helsinki(2, 8)) == helsinki(2, 10)

    def test_ten_is_the_finnish_ten(self):
        # 08:00 UTC is 10:00 in Finland in December (UTC+2).
        assert opening_time({}, 3, datetime.datetime(2026, 12, 3, 5, 0, tzinfo=datetime.UTC)) == (
            datetime.datetime(2026, 12, 3, 8, 0, tzinfo=datetime.UTC)
        )

    @pytest.mark.parametrize("now, interval", [
        (helsinki(2, 6), 15),
        (helsinki(2, 9, 50), 10),  # not past the opening
        (helsinki(2, 9, 59, 30), 1),  # but no faster than a minute
        (helsinki(2, 10), 1),
        (helsinki(2, 11, 59), 1),
        (helsinki(2, 12), 15),
    ])
    def test_how_often_the_page_is_read(self, now, interval):
        assert read_interval(now, helsinki(2, 10)) == datetime.timedelta(minutes=interval)

    def test_find_door(self):
        assert find_door([DOOR_1], 1) == DOOR_1
        assert find_door([DOOR_1], 2) is None


class TestMessage:
    def test_the_line(self):
        assert door_message(DOOR_1) == (
            "io-techin joulukalenteri, luukku 1: Samsung 27″ Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö | "
            f"Osallistu arvontaan (aikaa 24 h): {LINK}"
        )

    def test_without_a_prize(self):
        assert door_message(Door(3, None, LINK)) == (
            f"io-techin joulukalenteri, luukku 3 | Osallistu arvontaan (aikaa 24 h): {LINK}"
        )

    def test_a_long_prize_is_shortened(self):
        message = door_message(Door(3, "x" * 500, LINK))
        assert "x" * 119 + "…" in message and message.endswith(LINK)


class TestNewTopic:
    def test_an_empty_topic(self):
        assert new_topic("", DOOR_1) == f"Luukku 1: Samsung 27″ Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö {LINK}"

    def test_the_rest_of_the_topic_is_kept(self):
        assert new_topic("Tervetuloa | säännöt", Door(1, "Hiiri", LINK)) == (
            f"Luukku 1: Hiiri {LINK} | Tervetuloa | säännöt"
        )

    def test_yesterdays_door_is_replaced(self):
        old = "Luukku 1: Hiiri https://gleam.io/a/luukku-1 | Tervetuloa | säännöt"
        assert new_topic(old, Door(2, "Näyttö", "https://gleam.io/b/luukku-2")) == (
            "Luukku 2: Näyttö https://gleam.io/b/luukku-2 | Tervetuloa | säännöt"
        )

    def test_a_topic_that_was_only_the_door(self):
        assert new_topic("Luukku 1: Hiiri https://gleam.io/a/luukku-1", Door(2, None, LINK)) == f"Luukku 2: {LINK}"

    def test_something_else_that_starts_with_luukku_is_kept(self):
        assert new_topic("Luukku auki!", Door(2, None, LINK)) == f"Luukku 2: {LINK} | Luukku auki!"

    def test_a_long_topic_loses_its_end_not_the_door(self):
        topic = new_topic("ä" * 300, DOOR_1)
        assert len(topic.encode("utf-8")) <= TOPIC_MAX_BYTES
        assert topic.startswith(f"Luukku 1: Samsung 27″ Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö {LINK} | ää")
        topic.encode("utf-8").decode("utf-8")  # not cut inside a character


VIDEO_1 = "https://youtu.be/3cIJascN-ss"


def video_feed(*videos):
    """The channel's feed as it was on 1.12.2026, with `videos` as (title, video id, published) entries in front of
    an unrelated video, newest first as YouTube lists them."""
    entries = "".join(
        f"""<entry><id>yt:video:{video_id}</id><yt:videoId>{video_id}</yt:videoId>
<yt:channelId>UCWVmpLlFWYD-ZMNdbw2hJzw</yt:channelId><title>{title}</title>
<link rel="alternate" href="https://www.youtube.com/watch?v={video_id}"/>
<published>{published}</published><updated>{published}</updated></entry>
"""
        for title, video_id, published in (*videos, ("Tekniikkapodcast (48/2026)", "m70-hCii2Tc",
                                                     "2026-11-27T15:06:33+00:00"))
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/"
 xmlns="http://www.w3.org/2005/Atom"><title>io-tech</title>
{entries}</feed>"""


DOOR_1_VIDEO = ("io-tech joulukalenteri - LUUKKU 1", "3cIJascN-ss", "2026-12-01T08:00:18+00:00")
DOOR_1_FEED = video_feed(DOOR_1_VIDEO)


class FakeSite:
    """io-tech's REST API and page, both carrying `html`, and the YouTube feed `feed` (no calendar video by
    default). `error` is raised by every read, and `status` is every answer's HTTP status."""
    def __init__(self, html=DOOR_1_PAGE, feed=None, error=None):
        self.html = html
        self.feed = feed if feed is not None else video_feed()
        self.error = error
        self.status = 200
        self.get = MagicMock(side_effect=self._get)

    def _get(self, url, params=None, timeout=None):
        if self.error:
            raise self.error
        response = MagicMock(status_code=self.status)
        if self.status >= 400:
            response.raise_for_status.side_effect = requests.exceptions.HTTPError(str(self.status))
        if url == API_URL:
            response.json.return_value = [{"content": {"rendered": self.html}}]
        elif url == PAGE_URL:
            response.text = self.html
        elif url == FEED_URL:
            response.text = self.feed
        else:
            raise AssertionError(f"unexpected URL {url}")
        return response

    def reads(self, url):
        return sum(call.args[0] == url for call in self.get.call_args_list)


def fetching(command, html=DOOR_1_PAGE, error=None, feed=None):
    command.site = FakeSite(html, feed=feed, error=error)
    command.session = MagicMock(get=command.site.get)
    return command


class TestCommand:
    def test_the_open_door(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 13)))
        assert command.execute("") == door_message(DOOR_1)

    def test_before_ten_yesterdays_door_is_still_open(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 9, 59)))
        assert command.execute("") == (
            "io-techin joulukalenteri: luukku 2 opens today at 10:00. Luukku 1: Samsung 27″ Odyssey OLED G6 "
            f"G60SD QHD 360Hz Pelinäyttö is still open until then: {LINK}"
        )

    def test_before_ten_on_the_first_there_is_no_yesterday(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 9, 59)), html=page())
        assert command.execute("") == "io-techin joulukalenteri: luukku 1 opens today at 10:00."

    def test_the_time_the_page_announces(self):
        html = page((1, "Palkintona Hiiri", LINK), opening="Luukku 2 </strong>aukeaa 2.12. klo 12")
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 11)), html=html)
        assert command.execute("") == (
            f"io-techin joulukalenteri: luukku 2 opens today at 12:00. Luukku 1: Hiiri is still open until then: {LINK}"
        )

    def test_a_door_already_on_the_page_is_not_shown_before_its_time(self):
        html = page((2, "Palkintona Hiiri", LINK), opening="Luukku 2 </strong>aukeaa 2.12. klo 12")
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 11)), html=html)
        assert command.execute("") == "io-techin joulukalenteri: luukku 2 opens today at 12:00."
        command.clock = lambda: helsinki(2, 12)
        assert command.execute("") == door_message(Door(2, "Hiiri", LINK))

    def test_before_ten_a_page_without_yesterdays_door_gives_only_the_time(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(3, 9)))
        assert command.execute("") == "io-techin joulukalenteri: luukku 3 opens today at 10:00."

    def test_before_ten_a_failed_read_is_an_error_line(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 9)), error=requests.exceptions.Timeout())
        assert command.execute("").startswith("Error:")

    def test_before_ten_yesterdays_door_without_a_prize(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 9)), html=page((1, None, LINK)))
        assert command.execute("") == (
            f"io-techin joulukalenteri: luukku 2 opens today at 10:00. Luukku 1 is still open until then: {LINK}"
        )

    def test_yesterdays_door_still_on_the_page_is_not_todays(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 13)))
        assert "luukku 2 is not on the page yet" in command.execute("")

    def test_a_door_not_on_the_page_yet(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 10, 1)))
        assert command.execute("") == (
            "io-techin joulukalenteri: luukku 2 is not on the page yet: https://www.io-tech.fi/joulukalenteri/"
        )

    def test_outside_the_calendar_the_page_is_not_read(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(25, 12)))
        assert command.execute("") == (
            "io-techin joulukalenteri: no door today; one opens every day 1.-24.12."
        )
        command.session.get.assert_not_called()

    def test_a_failed_read_is_an_error_line(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 13)), error=requests.exceptions.Timeout())
        assert command.execute("").startswith("Error:")

    def test_an_error_status_is_an_error_line(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 13)))
        command.site.status = 503
        assert command.execute("").startswith("Error:")


def site(api, page_html=DOOR_1_PAGE):
    """A session where the REST API answers with `api` (a response, or an exception to raise) and the page with
    `page_html`."""
    def get(url, **kwargs):
        if url == API_URL:
            if isinstance(api, Exception):
                raise api
            return api
        assert url == PAGE_URL
        return MagicMock(text=page_html)
    return MagicMock(get=MagicMock(side_effect=get))


class TestFetch:
    def now(self):
        return helsinki(1, 13)

    def test_the_rest_api_is_read_for_the_post_body(self):
        command = fetching(JoulukalenteriCommand())
        assert command.fetch_page(self.now()).doors == [DOOR_1]
        command.session.get.assert_called_once()
        url = command.session.get.call_args.args[0]
        params = command.session.get.call_args.kwargs["params"]
        assert url == API_URL
        assert params == {"slug": "joulukalenteri", "_fields": "content.rendered"}

    def test_an_api_turned_off_falls_back_to_the_page(self, capsys):
        command = JoulukalenteriCommand()
        command.session = site(make_json_response({"code": "rest_disabled"}, status_code=401))
        assert command.fetch_page(self.now()).doors == [DOOR_1]
        assert [c.args[0] for c in command.session.get.call_args_list] == [API_URL, PAGE_URL]
        assert "REST API unusable" in capsys.readouterr().out

    @pytest.mark.parametrize("body", [[], {}, [{}], [{"content": {"rendered": None}}], "<html>"])
    def test_an_unexpected_answer_falls_back_to_the_page(self, body):
        command = JoulukalenteriCommand()
        command.session = site(make_json_response(body))
        assert command.fetch_page(self.now()).doors == [DOOR_1]

    def test_an_answer_that_is_not_json_falls_back_to_the_page(self):
        response = make_json_response(None)
        response.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
        command = JoulukalenteriCommand()
        command.session = site(response)
        assert command.fetch_page(self.now()).doors == [DOOR_1]

    @pytest.mark.parametrize("error", [requests.exceptions.Timeout(), requests.exceptions.ConnectionError()])
    def test_a_site_that_does_not_answer_is_not_waited_for_twice(self, error):
        command = JoulukalenteriCommand()
        command.session = site(error)
        with pytest.raises(type(error)):
            command.fetch_page(self.now())
        command.session.get.assert_called_once()


class FakeBot:
    def __init__(self):
        self.channel_state = ChannelState()
        self.sent = []

    def join(self, channel, op=False, topic=None):
        self.channel_state.observe(f":Bot!u@h JOIN {channel}", "Bot")
        if topic is not None:
            self.channel_state.observe(f":s 332 Bot {channel} :{topic}", "Bot")
        self.channel_state.observe(f":s 353 Bot = {channel} :{'@' if op else ''}Bot other", "Bot")

    def send_message(self, channel, message):
        self.sent.append(("PRIVMSG", channel, message))

    def set_topic(self, channel, topic):
        self.sent.append(("TOPIC", channel, topic))
        self.channel_state.observe(f":Bot!u@h TOPIC {channel} :{topic}", "Bot")  # the server's echo


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def setup():
    bot = FakeBot()
    bot.join("#op", op=True, topic="Tervetuloa")
    bot.join("#plain", topic="Ei oppeja")
    command = fetching(JoulukalenteriCommand())
    clock = Clock(helsinki(1, 9, 59))
    poster = JoulukalenteriPoster(bot, command, ["#op", "#plain"], clock=clock)
    poster.VIDEO_WAIT = datetime.timedelta(0)  # TestVideoWait has the wait; the rest test everything else
    return bot, command, clock, poster


class TestPoster:
    def test_a_door_on_the_page_before_its_opening_is_not_posted(self, setup):
        bot, command, clock, poster = setup
        poster.tick()  # 9:59, door 1 already on the page
        assert bot.sent == []
        assert command.session.get.call_count == 1

    def test_nothing_is_read_at_night(self, setup):
        bot, command, clock, poster = setup
        for now in (helsinki(1, 5, 59), helsinki(1, 20), helsinki(25, 10)):
            clock.now = now
            poster.tick()
        command.session.get.assert_not_called()

    def test_before_the_opening_the_page_is_read_every_fifteen_minutes(self, setup):
        bot, command, clock, poster = setup
        for minute in range(0, 31):
            clock.now = helsinki(2, 6, minute)
            poster.tick()
        assert command.session.get.call_count == 3  # 6:00, 6:15, 6:30

    def test_the_topic_with_op_and_a_message_without_never_both(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        assert bot.sent == [
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1)),
            ("PRIVMSG", "#plain", door_message(DOOR_1)),
        ]

    def test_once_a_day(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        clock.now = helsinki(1, 10, 1)
        poster.tick()
        assert len(bot.sent) == 2
        assert command.site.reads(API_URL) == 1

    def test_waits_for_the_page_to_show_todays_door(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(2, 10)
        poster.tick()
        assert bot.sent == []
        command.site.html = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 10, 4)
        poster.tick()
        assert bot.sent[1] == ("PRIVMSG", "#plain", door_message(Door(2, "Hiiri", "https://gleam.io/b/luukku-2")))

    def test_a_later_time_on_the_page_is_waited_for(self, setup, capsys):
        bot, command, clock, poster = setup
        door_2 = Door(2, "Hiiri", "https://gleam.io/b/luukku-2")
        command.site.html = page(
            (2, "Palkintona Hiiri", door_2.link), opening="Luukku 2 </strong>aukeaa 2.12. klo 12")
        for now in (helsinki(2, 10), helsinki(2, 11, 59)):
            clock.now = now
            poster.tick()
        assert bot.sent == []
        clock.now = helsinki(2, 12)
        poster.tick()
        assert bot.sent[1] == ("PRIVMSG", "#plain", door_message(door_2))
        assert capsys.readouterr().out.count("Joulukalenteri: luukku 2 opens at 12:00") == 1

    def test_a_door_that_goes_up_late_is_still_posted(self, setup):
        bot, command, clock, poster = setup
        command.site.html = page()
        clock.now = helsinki(2, 10)
        poster.tick()
        command.site.html = page((2, None, "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 15)
        poster.tick()
        assert bot.sent[1] == ("PRIVMSG", "#plain", door_message(Door(2, None, "https://gleam.io/b/luukku-2")))

    def test_from_the_opening_the_page_is_read_every_minute(self, setup):
        bot, command, clock, poster = setup
        command.site.html = page()
        for minute in range(0, 5):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert command.session.get.call_count == 5

    def test_the_next_day_posts_the_next_door(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        bot.channel_state.observe(f":Bot!u@h TOPIC #op :{new_topic('Tervetuloa', DOOR_1)}", "Bot")
        command.site.html = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 10)
        poster.tick()
        assert bot.sent[-2] == ("TOPIC", "#op", "Luukku 2: Hiiri https://gleam.io/b/luukku-2 | Tervetuloa")

    def test_after_a_restart_a_topic_with_todays_door_is_not_posted_again(self, setup):
        bot, command, clock, poster = setup
        bot.join("#op", op=True, topic=new_topic("Tervetuloa", DOOR_1))
        clock.now = helsinki(1, 10, 30)
        poster.tick()
        assert bot.sent == [("PRIVMSG", "#plain", door_message(DOOR_1))]

    def test_after_a_failed_read_the_known_opening_time_still_counts(self, setup):
        bot, command, clock, poster = setup
        command.site.html = page(opening="Luukku 2 </strong>aukeaa 2.12. klo 12")
        clock.now = helsinki(2, 11, 50)
        poster.tick()
        command.site.error = requests.exceptions.ConnectionError("down")
        assert poster._next_read == helsinki(2, 12)
        clock.now = helsinki(2, 12)
        poster.tick()
        # Every minute from 12:00, as the page said; with 10:00 assumed it would be 15 minutes by now.
        assert poster._next_read == helsinki(2, 12, 1)

    def test_a_failed_read_is_logged_and_tried_again(self, setup, capsys):
        bot, command, clock, poster = setup
        command.site.error = requests.exceptions.ConnectionError("down")
        clock.now = helsinki(1, 10)
        poster.tick()
        assert bot.sent == []
        assert "Joulukalenteri: page read failed" in capsys.readouterr().out
        command.site.error = None
        clock.now = helsinki(1, 10, 1)
        poster.tick()
        assert len(bot.sent) == 2

    def test_an_unexpected_error_does_not_end_the_poster(self, setup, capsys):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        bot.send_message = MagicMock(side_effect=RuntimeError("boom"))
        poster.tick()
        assert "Joulukalenteri: check failed: boom" in capsys.readouterr().out

    def test_run_stops_when_asked(self, setup):
        bot, command, clock, poster = setup
        stop = MagicMock()
        stop.is_set.side_effect = [False, True]
        poster.run(stop)
        stop.wait.assert_called_once_with(poster.CHECK_SECONDS)


class TestVideos:
    def test_the_feed_as_it_was_on_the_first_day(self):
        assert parse_videos(DOOR_1_FEED, 2026, HELSINKI_TZ) == {1: VIDEO_1}

    def test_no_calendar_video_yet(self):
        assert parse_videos(video_feed(), 2026, HELSINKI_TZ) == {}

    @pytest.mark.parametrize("title", [
        "io-tech joulukalenteri - LUUKKU 12", "io-techin joulukalenteri: luukku 12", "Joulukalenteri – Luukku 12 (arvonta!)",
    ])
    def test_the_ways_the_title_can_be_written(self, title):
        feed = video_feed((title, "abcdefghijk", "2026-12-12T08:00:00+00:00"))
        assert parse_videos(feed, 2026, HELSINKI_TZ) == {12: "https://youtu.be/abcdefghijk"}

    @pytest.mark.parametrize("title", ["Luukku 1 ilman kalenteria", "io-tech joulukalenteri 2026 traileri"])
    def test_other_videos_are_not_doors(self, title):
        feed = video_feed((title, "abcdefghijk", "2026-12-01T08:00:00+00:00"))
        assert parse_videos(feed, 2026, HELSINKI_TZ) == {}

    def test_last_years_video_is_not_this_years(self):
        feed = video_feed(("io-tech joulukalenteri - LUUKKU 1", "abcdefghijk", "2025-12-01T08:00:00+00:00"))
        assert parse_videos(feed, 2026, HELSINKI_TZ) == {}

    def test_december_is_the_finnish_one(self):
        feed = video_feed(("io-tech joulukalenteri - LUUKKU 1", "abcdefghijk", "2026-11-30T22:30:00+00:00"))
        assert parse_videos(feed, 2026, HELSINKI_TZ) == {1: "https://youtu.be/abcdefghijk"}

    def test_the_newest_of_two_wins(self):
        feed = video_feed(("io-tech joulukalenteri - LUUKKU 1", "newnewnew11", "2026-12-01T09:00:00+00:00"),
                          DOOR_1_VIDEO)
        assert parse_videos(feed, 2026, HELSINKI_TZ) == {1: "https://youtu.be/newnewnew11"}
        feed = video_feed(DOOR_1_VIDEO,
                          ("io-tech joulukalenteri - LUUKKU 1", "oldoldold11", "2026-12-01T07:00:00+00:00"))
        assert parse_videos(feed, 2026, HELSINKI_TZ) == {1: VIDEO_1}

    @pytest.mark.parametrize("video_id, published", [
        ("bad id here", "2026-12-01T08:00:00+00:00"), ("short", "2026-12-01T08:00:00+00:00"),
        ("abcdefghijk", "eilen"), ("abcdefghijk", ""),
    ])
    def test_an_entry_with_a_bad_field_is_skipped(self, video_id, published):
        feed = video_feed(("io-tech joulukalenteri - LUUKKU 2", video_id, published), DOOR_1_VIDEO)
        assert parse_videos(feed, 2026, HELSINKI_TZ) == {1: VIDEO_1}

    @pytest.mark.parametrize("text", ["", "<html><body>Error 404</body></html>", "not xml at all", "<feed>"])
    def test_something_that_is_not_the_feed_has_none(self, text):
        assert parse_videos(text, 2026, HELSINKI_TZ) == {}

    def test_the_messages(self):
        assert door_message(DOOR_1, VIDEO_1) == f"{door_message(DOOR_1)} | Video: {VIDEO_1}"
        assert video_message(1, VIDEO_1) == f"io-techin joulukalenteri, luukku 1 video: {VIDEO_1}"


class TestCommandVideo:
    def test_the_open_door_with_its_video(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 13)), feed=DOOR_1_FEED)
        assert command.execute("") == door_message(DOOR_1, VIDEO_1)

    def test_the_open_door_before_its_video(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 10)))
        assert command.execute("") == door_message(DOOR_1)

    def test_a_feed_that_cannot_be_read_leaves_the_video_out(self, capsys):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 13)), feed=DOOR_1_FEED)
        get = command.site.get.side_effect

        def feed_down(url, **kwargs):
            if url == FEED_URL:
                raise requests.exceptions.Timeout()
            return get(url, **kwargs)
        command.site.get.side_effect = feed_down
        assert command.execute("") == door_message(DOOR_1)
        assert "video feed read failed" in capsys.readouterr().out

    def test_the_feed_is_read_with_a_short_timeout(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 13)), feed=DOOR_1_FEED)
        command.execute("")
        feed_call = next(c for c in command.site.get.call_args_list if c.args[0] == FEED_URL)
        assert feed_call.kwargs["timeout"] == JoulukalenteriCommand.FEED_TIMEOUT_SECONDS < \
            JoulukalenteriCommand.REQUEST_TIMEOUT_SECONDS

    def test_each_read_of_the_feed_asks_past_the_cache(self):
        # the plain URL is served from caches up to 15 min old (#103)
        reads = []
        for hour in (12, 13):
            command = fetching(JoulukalenteriCommand(clock=lambda hour=hour: helsinki(1, hour)), feed=DOOR_1_FEED)
            command.execute("")
            reads += [c.kwargs["params"] for c in command.site.get.call_args_list if c.args[0] == FEED_URL]
        assert [params["channel_id"] for params in reads] == [CHANNEL_ID, CHANNEL_ID]
        assert reads[0]["_"] != reads[1]["_"]

    def test_before_the_opening_yesterdays_door_with_its_video(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 9)), feed=DOOR_1_FEED)
        assert command.execute("") == (
            "io-techin joulukalenteri: luukku 2 opens today at 10:00. Luukku 1: Samsung 27″ Odyssey OLED G6 "
            f"G60SD QHD 360Hz Pelinäyttö is still open until then: {LINK} | Video: {VIDEO_1}"
        )

    def test_a_door_not_on_the_page_yet_with_its_video(self):
        feed = video_feed(("io-tech joulukalenteri - LUUKKU 2", "abcdefghijk", "2026-12-02T08:00:00+00:00"))
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(2, 10, 1)), feed=feed)
        assert command.execute("") == (
            "io-techin joulukalenteri: luukku 2 is not on the page yet: https://www.io-tech.fi/joulukalenteri/"
            " | Video: https://youtu.be/abcdefghijk"
        )

    def test_the_feed_is_not_read_before_the_opening_without_yesterdays_door(self):
        command = fetching(JoulukalenteriCommand(clock=lambda: helsinki(1, 9)), html=page(), feed=DOOR_1_FEED)
        command.execute("")
        assert command.site.reads(FEED_URL) == 0


class TestPosterVideo:
    def test_a_video_that_is_out_goes_in_the_same_line(self, setup):
        bot, command, clock, poster = setup
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10)
        poster.tick()
        assert bot.sent == [
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1, VIDEO_1)),
            ("PRIVMSG", "#plain", door_message(DOOR_1, VIDEO_1)),
        ]
        for minute in range(1, 30):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert len(bot.sent) == 2
        assert command.site.reads(FEED_URL) == 1

    def test_a_later_video_goes_in_the_topic_with_op_and_by_itself_without_once(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        assert len(bot.sent) == 2
        clock.now = helsinki(1, 10, 1)
        poster.tick()
        assert len(bot.sent) == 2
        command.site.feed = DOOR_1_FEED
        for minute in range(2, 10):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert bot.sent[2:] == [
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1, VIDEO_1)),
            ("PRIVMSG", "#plain", video_message(1, VIDEO_1)),
        ]
        assert command.site.reads(API_URL) == 1  # the page is not read again for the video

    def test_the_feed_is_read_every_minute_then_every_fifteen(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        for minute in range(1, 5):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert command.site.reads(FEED_URL) == 5
        for minute in range(0, 31):
            clock.now = helsinki(1, 13, minute)
            poster.tick()
        assert command.site.reads(FEED_URL) == 5 + 3  # 13:00, 13:15, 13:30

    def test_no_video_is_looked_for_after_the_read_hours(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 20)
        poster.tick()
        assert len(bot.sent) == 2

    def test_a_video_before_its_door_waits_for_the_door_for_half_an_hour(self, setup):
        bot, command, clock, poster = setup
        command.site.html = page()
        command.site.feed = video_feed(("io-tech joulukalenteri - LUUKKU 2", "abcdefghijk", "2026-12-02T08:00:00+00:00"))
        for minute in range(0, 29):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert bot.sent == []
        assert command.site.reads(FEED_URL) == 0
        command.site.html = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 10, 29)
        poster.tick()
        door_2 = Door(2, "Hiiri", "https://gleam.io/b/luukku-2")
        assert bot.sent == [
            ("TOPIC", "#op", new_topic("Tervetuloa", door_2, "https://youtu.be/abcdefghijk")),
            ("PRIVMSG", "#plain", door_message(door_2, "https://youtu.be/abcdefghijk")),
        ]

    def test_a_door_late_by_half_an_hour_does_not_hold_up_its_video(self, setup):
        bot, command, clock, poster = setup
        video_2 = "https://youtu.be/abcdefghijk"
        command.site.html = page()
        command.site.feed = video_feed(("io-tech joulukalenteri - LUUKKU 2", "abcdefghijk", "2026-12-02T08:00:00+00:00"))
        for minute in range(0, 35):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert bot.sent == [
            ("PRIVMSG", "#op", video_message(2, video_2, door_missing=True)),
            ("PRIVMSG", "#plain", video_message(2, video_2, door_missing=True)),
        ]
        assert video_message(2, video_2, door_missing=True) == (
            f"io-techin joulukalenteri, luukku 2 video: {video_2} "
            "(the door is not on the page yet: https://www.io-tech.fi/joulukalenteri/)"
        )
        door_2 = Door(2, "Hiiri", "https://gleam.io/b/luukku-2")
        command.site.html = page((2, "Palkintona Hiiri", door_2.link))
        for minute in range(35, 50):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert bot.sent[2:] == [
            ("TOPIC", "#op", new_topic("Tervetuloa", door_2, video_2)),
            ("PRIVMSG", "#plain", door_message(door_2)),
        ]

    def test_a_late_door_without_a_video_posts_nothing(self, setup):
        bot, command, clock, poster = setup
        command.site.html = page()
        for minute in range(0, 59):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert bot.sent == []

    def test_a_late_door_counts_from_the_announced_opening(self, setup):
        bot, command, clock, poster = setup
        command.site.html = page(opening="Luukku 2 </strong>aukeaa 2.12. klo 12")
        command.site.feed = video_feed(("io-tech joulukalenteri - LUUKKU 2", "abcdefghijk", "2026-12-02T08:00:00+00:00"))
        for now in (helsinki(2, 10, 30), helsinki(2, 12), helsinki(2, 12, 29)):
            clock.now = now
            poster.tick()
        assert bot.sent == []
        clock.now = helsinki(2, 12, 30)
        poster.tick()
        assert len(bot.sent) == 2

    def test_a_feed_that_cannot_be_read_does_not_hold_up_the_door(self, setup):
        bot, command, clock, poster = setup
        command.site.feed = "<html>Error 500</html>"
        clock.now = helsinki(1, 10)
        poster.tick()
        assert bot.sent[1] == ("PRIVMSG", "#plain", door_message(DOOR_1))

    def test_after_a_restart_with_the_door_in_the_topic_no_video_is_posted(self, setup):
        bot, command, clock, poster = setup
        bot.join("#op", op=True, topic=new_topic("Tervetuloa", DOOR_1))
        bot.join("#plain", topic=new_topic("Ei oppeja", DOOR_1))
        command.site.feed = DOOR_1_FEED
        for minute in range(0, 30):
            clock.now = helsinki(1, 11, minute)
            poster.tick()
        assert bot.sent == []
        assert command.site.get.call_count == 0

    def test_the_next_day_waits_for_the_next_video(self, setup):
        bot, command, clock, poster = setup
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10)
        poster.tick()
        command.site.html = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 10)
        poster.tick()
        assert bot.sent[3] == ("PRIVMSG", "#plain", door_message(Door(2, "Hiiri", "https://gleam.io/b/luukku-2")))


def give_op(bot, channel, op=True):
    bot.channel_state.observe(f":Q!TheQBot@CServe.quakenet.org MODE {channel} {'+' if op else '-'}o Bot", "Bot")


def set_topic_by_someone(bot, channel, topic):
    bot.channel_state.observe(f":someone!u@h TOPIC {channel} :{topic}", "Bot")


class TestVideoWait:
    """The door waits up to VIDEO_WAIT from when it is first seen on the page for its video, so both go out in one
    topic change or one line."""
    @pytest.fixture
    def waiting(self, setup):
        bot, command, clock, poster = setup
        poster.VIDEO_WAIT = JoulukalenteriPoster.VIDEO_WAIT
        return bot, command, clock, poster

    def test_the_wait_is_fifteen_minutes(self):
        assert JoulukalenteriPoster.VIDEO_WAIT == datetime.timedelta(minutes=15)

    def test_a_video_within_the_wait_goes_out_with_the_door_once(self, waiting, capsys):
        bot, command, clock, poster = waiting
        for minute in range(0, 7):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert bot.sent == []
        assert capsys.readouterr().out.count("waiting up to 15 min for its video") == 1
        command.site.feed = DOOR_1_FEED
        for minute in range(7, 40):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert bot.sent == [
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1, VIDEO_1)),
            ("PRIVMSG", "#plain", door_message(DOOR_1, VIDEO_1)),
        ]

    def test_without_a_video_the_door_goes_out_alone_after_the_wait(self, waiting):
        bot, command, clock, poster = waiting
        for minute in range(0, 15):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert bot.sent == []
        clock.now = helsinki(1, 10, 15)
        poster.tick()
        assert bot.sent == [
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1)),
            ("PRIVMSG", "#plain", door_message(DOOR_1)),
        ]
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10, 16)
        poster.tick()
        assert bot.sent[2:] == [
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1, VIDEO_1)),
            ("PRIVMSG", "#plain", video_message(1, VIDEO_1)),
        ]

    def test_the_wait_counts_from_a_late_door_not_from_the_opening(self, waiting):
        bot, command, clock, poster = waiting
        command.site.html = page()
        clock.now = helsinki(2, 10)
        poster.tick()
        door_2 = Door(2, "Hiiri", "https://gleam.io/b/luukku-2")
        command.site.html = page((2, "Palkintona Hiiri", door_2.link))
        for minute in range(20, 35):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert bot.sent == []
        clock.now = helsinki(2, 10, 35)
        poster.tick()
        assert bot.sent[1] == ("PRIVMSG", "#plain", door_message(door_2))

    def test_a_feed_that_cannot_be_read_holds_the_door_no_longer_than_the_wait(self, waiting):
        bot, command, clock, poster = waiting
        command.site.feed = "<html>Error 500</html>"
        for minute in range(0, 16):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert bot.sent[1] == ("PRIVMSG", "#plain", door_message(DOOR_1))

    def test_a_video_posted_ahead_of_a_late_door_does_not_hold_the_door(self, waiting):
        bot, command, clock, poster = waiting
        command.site.html = page()
        command.site.feed = video_feed(("io-tech joulukalenteri - LUUKKU 2", "abcdefghijk", "2026-12-02T08:00:00+00:00"))
        for minute in range(0, 31):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert len(bot.sent) == 2  # the video by itself, ahead of its door
        door_2 = Door(2, "Hiiri", "https://gleam.io/b/luukku-2")
        command.site.html = page((2, "Palkintona Hiiri", door_2.link))
        clock.now = helsinki(2, 10, 31)
        poster.tick()
        assert bot.sent[3] == ("PRIVMSG", "#plain", door_message(door_2))

    def test_the_next_day_waits_again(self, waiting):
        bot, command, clock, poster = waiting
        clock.now = helsinki(1, 10)
        poster.tick()
        clock.now = helsinki(1, 10, 15)
        poster.tick()
        assert len(bot.sent) == 2
        command.site.html = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 10)
        poster.tick()
        assert len(bot.sent) == 2


class TestTopicOnOp:
    def posted_without_op(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        assert ("PRIVMSG", "#plain", door_message(DOOR_1)) in bot.sent
        assert not any(kind == "TOPIC" and channel == "#plain" for kind, channel, _ in bot.sent)
        return bot, command, clock, poster

    def topics(self, bot, channel):
        return [text for kind, target, text in bot.sent if kind == "TOPIC" and target == channel]

    def test_op_later_puts_the_door_in_front_of_the_topic(self, setup):
        bot, command, clock, poster = self.posted_without_op(setup)
        give_op(bot, "#plain")
        clock.now = helsinki(1, 13)
        poster.tick()
        assert self.topics(bot, "#plain") == [new_topic("Ei oppeja", DOOR_1)]
        assert self.topics(bot, "#plain")[0] == f"Luukku 1: Samsung 27″ Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö {LINK} | Ei oppeja"

    def test_op_after_the_read_hours_still_counts(self, setup):
        bot, command, clock, poster = self.posted_without_op(setup)
        give_op(bot, "#plain")
        clock.now = helsinki(1, 23, 30)
        poster.tick()
        assert self.topics(bot, "#plain") == [new_topic("Ei oppeja", DOOR_1)]

    def test_a_topic_with_the_door_already_is_left_alone(self, setup):
        bot, command, clock, poster = self.posted_without_op(setup)
        set_topic_by_someone(bot, "#plain", new_topic("Ei oppeja", DOOR_1))
        give_op(bot, "#plain")
        clock.now = helsinki(1, 13)
        poster.tick()
        assert self.topics(bot, "#plain") == []

    def test_an_edit_that_drops_the_door_is_not_undone(self, setup):
        bot, command, clock, poster = self.posted_without_op(setup)
        give_op(bot, "#plain")
        clock.now = helsinki(1, 13)
        poster.tick()
        set_topic_by_someone(bot, "#plain", "Ei luukkuja kiitos")
        for minute in range(1, 30):
            clock.now = helsinki(1, 13, minute)
            poster.tick()
        assert len(self.topics(bot, "#plain")) == 1

    def test_op_lost_and_got_again_puts_it_back(self, setup):
        bot, command, clock, poster = self.posted_without_op(setup)
        give_op(bot, "#plain")
        clock.now = helsinki(1, 13)
        poster.tick()
        set_topic_by_someone(bot, "#plain", "Ei luukkuja kiitos")
        give_op(bot, "#plain", op=False)
        clock.now = helsinki(1, 14)
        poster.tick()
        give_op(bot, "#plain")
        clock.now = helsinki(1, 15)
        poster.tick()
        assert self.topics(bot, "#plain")[-1] == new_topic("Ei luukkuja kiitos", DOOR_1)

    def test_the_channel_where_the_door_was_set_at_posting_is_not_set_again(self, setup):
        bot, command, clock, poster = self.posted_without_op(setup)
        for minute in range(1, 10):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert len(self.topics(bot, "#op")) == 1

    def test_op_before_the_door_is_posted_waits_for_the_post(self, setup):
        bot, command, clock, poster = setup
        give_op(bot, "#plain")
        clock.now = helsinki(1, 9, 30)
        poster.tick()
        assert bot.sent == []
        clock.now = helsinki(1, 10)
        poster.tick()
        assert self.topics(bot, "#plain") == [new_topic("Ei oppeja", DOOR_1)]

    def test_yesterdays_door_is_not_put_in_the_topic_the_next_morning(self, setup):
        bot, command, clock, poster = self.posted_without_op(setup)
        give_op(bot, "#plain")
        clock.now = helsinki(2, 8)
        poster.tick()
        assert self.topics(bot, "#plain") == []


class TestTopicVideo:
    def test_the_door_with_its_video(self):
        assert new_topic("Tervetuloa", DOOR_1, VIDEO_1) == (
            f"Luukku 1: Samsung 27″ Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö {LINK} Video: {VIDEO_1} | Tervetuloa"
        )

    def test_the_next_day_replaces_a_door_with_its_video_and_keeps_the_rest(self):
        door_2 = Door(2, "Hiiri", "https://gleam.io/b/luukku-2")
        old = new_topic("Tervetuloa | https://example.com/säännöt | muuta", DOOR_1, VIDEO_1)
        assert new_topic(old, door_2) == (
            "Luukku 2: Hiiri https://gleam.io/b/luukku-2 | Tervetuloa | https://example.com/säännöt | muuta"
        )

    def test_adding_the_video_later_keeps_the_rest(self):
        old = new_topic("Tervetuloa | muuta", DOOR_1)
        assert new_topic(old, DOOR_1, VIDEO_1) == new_topic("Tervetuloa | muuta", DOOR_1, VIDEO_1)

    def test_a_door_too_long_with_its_video_goes_in_without_it(self):
        door = Door(1, "x" * 120, "https://gleam.io/" + "y" * 80)  # fits alone, not with the video
        topic = new_topic("Tervetuloa", door, VIDEO_1)
        assert VIDEO_1 not in topic
        assert topic == f"Luukku 1: {'x' * 120} {door.link} | Tervetuloa"

    @pytest.mark.parametrize("topic, needs", [
        (f"Luukku 1: Hiiri {LINK} | Tervetuloa", True),
        (f"Luukku 1: Hiiri {LINK} Video: {VIDEO_1} | Tervetuloa", False),
        (f"Tervetuloa | Luukku 1: Hiiri {LINK}", False),  # not the bot's door at the front
        ("Luukku 1: ei linkkiä", False),
        (None, False),
    ])
    def test_whether_a_topic_needs_the_video(self, topic, needs):
        assert topic_needs_video(topic, 1, VIDEO_1) is needs

    def test_no_video_known_needs_nothing(self):
        assert topic_needs_video(f"Luukku 1: Hiiri {LINK}", 1, None) is False


class TestPosterTopicVideo:
    def test_a_later_video_is_not_added_to_a_topic_edited_since(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        set_topic_by_someone(bot, "#op", "Ei luukkuja kiitos")
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10, 5)
        poster.tick()
        assert [t for k, c, t in bot.sent if k == "TOPIC"] == [new_topic("Tervetuloa", DOOR_1)]
        assert ("PRIVMSG", "#op", video_message(1, VIDEO_1)) in bot.sent  # not lost: a message instead

    def test_a_later_video_is_not_put_in_without_op(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        give_op(bot, "#op", op=False)
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10, 5)
        poster.tick()
        assert len([1 for k, c, t in bot.sent if k == "TOPIC"]) == 1

    def test_op_later_gets_the_door_with_its_video(self, setup):
        bot, command, clock, poster = setup
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10)
        poster.tick()
        give_op(bot, "#plain")
        clock.now = helsinki(1, 13)
        poster.tick()
        assert bot.sent[-1] == ("TOPIC", "#plain", new_topic("Ei oppeja", DOOR_1, VIDEO_1))

    def test_op_later_adds_the_video_to_a_door_already_in_the_topic(self, setup):
        bot, command, clock, poster = setup
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10)
        poster.tick()
        set_topic_by_someone(bot, "#plain", new_topic("Ei oppeja", DOOR_1))
        give_op(bot, "#plain")
        clock.now = helsinki(1, 13)
        poster.tick()
        assert bot.sent[-1] == ("TOPIC", "#plain", new_topic("Ei oppeja", DOOR_1, VIDEO_1))

    def test_op_later_with_the_video_already_there_sets_nothing(self, setup):
        bot, command, clock, poster = setup
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10)
        poster.tick()
        set_topic_by_someone(bot, "#plain", new_topic("Ei oppeja", DOOR_1, VIDEO_1))
        sent = len(bot.sent)
        give_op(bot, "#plain")
        clock.now = helsinki(1, 13)
        poster.tick()
        assert len(bot.sent) == sent


class TestState:
    def test_a_record_reads_back_as_it_was_saved(self):
        day = datetime.date(2026, 12, 1)
        data = json.loads(json.dumps(state_to_json(day, {"#op": 1}, {"#op": 1}, DOOR_1, (1, VIDEO_1))))
        assert state_from_json(data, day) == ({"#op": 1}, {"#op": 1}, DOOR_1, (1, VIDEO_1))

    def test_a_record_without_door_or_video(self):
        day = datetime.date(2026, 12, 1)
        assert state_from_json(state_to_json(day, {}, {}, None, None), day) == ({}, {}, None, None)

    def test_yesterdays_record_is_ignored(self):
        data = state_to_json(datetime.date(2026, 12, 1), {"#op": 1}, {}, DOOR_1, None)
        assert state_from_json(data, datetime.date(2026, 12, 2)) is None

    @pytest.mark.parametrize("data", [
        [], "x", {}, {"date": "2026-12-01", "posted": {"#op": "yksi"}},
        {"date": "2026-12-01", "door": {"prize": "x"}}, {"date": "2026-12-01", "video": [1]},
    ])
    def test_something_that_is_not_a_record_is_ignored(self, data):
        assert state_from_json(data, datetime.date(2026, 12, 1)) is None


@pytest.fixture
def restartable(tmp_path):
    """A poster that keeps its record in a file, and a way to restart it: a new bot that has joined both
    channels again (as after the server's reconnect) and a new poster reading the same file."""
    state_file = str(tmp_path / "state.json")
    command = fetching(JoulukalenteriCommand())
    clock = Clock(helsinki(1, 10))

    topics = {"#op": "Tervetuloa", "#plain": "Ei oppeja"}

    def start(joined=True, op=True):
        bot = FakeBot()
        bot.set_topic = lambda channel, topic: (bot.sent.append(("TOPIC", channel, topic)),
                                                topics.__setitem__(channel, topic),
                                                bot.channel_state.observe(f":Bot!u@h TOPIC {channel} :{topic}", "Bot"))
        if joined:
            bot.join("#op", op=op, topic=topics["#op"])  # the topic stays on the server across the restart
            bot.join("#plain", topic=topics["#plain"])
        poster = JoulukalenteriPoster(bot, command, ["#op", "#plain"], clock=clock, state_file=state_file)
        poster.VIDEO_WAIT = datetime.timedelta(0)
        return bot, poster
    return command, clock, start, state_file


class TestRestart:
    def test_a_restart_after_the_post_posts_nothing_again(self, restartable):
        command, clock, start, state_file = restartable
        command.site.feed = DOOR_1_FEED
        bot, poster = start()
        poster.tick()
        assert len(bot.sent) == 2
        bot, poster = start()  # #plain has no door in its topic (no op): only the record knows
        for minute in range(1, 120, 7):
            clock.now = helsinki(1, 10, 0) + datetime.timedelta(minutes=minute)
            poster.tick()
        assert bot.sent == []

    def test_a_restart_before_the_video_still_posts_the_video_once(self, restartable):
        command, clock, start, state_file = restartable
        bot, poster = start()
        poster.tick()
        assert ("PRIVMSG", "#plain", door_message(DOOR_1)) in bot.sent
        bot, poster = start()
        command.site.feed = DOOR_1_FEED
        for minute in range(1, 10):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert bot.sent == [
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1, VIDEO_1)),
            ("PRIVMSG", "#plain", video_message(1, VIDEO_1)),
        ]

    def test_after_a_restart_op_still_gets_the_door_and_video_in_the_topic(self, restartable):
        command, clock, start, state_file = restartable
        command.site.feed = DOOR_1_FEED
        bot, poster = start()
        poster.tick()
        bot, poster = start(op=False)
        clock.now = helsinki(1, 15)
        poster.tick()
        give_op(bot, "#plain")
        clock.now = helsinki(1, 15, 1)
        poster.tick()
        assert bot.sent == [("TOPIC", "#plain", new_topic("Ei oppeja", DOOR_1, VIDEO_1))]

    def test_a_restart_with_op_puts_back_a_door_edited_out_as_regaining_op_does(self, restartable):
        command, clock, start, state_file = restartable
        command.site.feed = DOOR_1_FEED
        bot, poster = start()
        poster.tick()
        set_topic_by_someone(bot, "#op", "Ei luukkuja")
        expected = new_topic("Ei luukkuja", DOOR_1, VIDEO_1)
        bot.channel_state.observe(":someone!u@h TOPIC #op :Ei luukkuja", "Bot")
        bot2, poster = start(op=False)
        bot2.channel_state.observe(":s 332 Bot #op :Ei luukkuja", "Bot")
        give_op(bot2, "#op")
        clock.now = helsinki(1, 15)
        poster.tick()
        assert bot2.sent == [("TOPIC", "#op", expected)]

    def test_yesterdays_record_does_not_stop_todays_door(self, restartable):
        command, clock, start, state_file = restartable
        bot, poster = start()
        poster.tick()
        command.site.html = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 10)
        bot, poster = start()
        poster.tick()
        assert bot.sent[1] == ("PRIVMSG", "#plain", door_message(Door(2, "Hiiri", "https://gleam.io/b/luukku-2")))

    def test_before_the_join_nothing_is_decided_or_read(self, restartable):
        command, clock, start, state_file = restartable
        bot, poster = start(joined=False)
        poster.tick()
        assert bot.sent == []
        assert command.site.get.call_count == 0
        bot.join("#op", op=True, topic="Tervetuloa")
        bot.join("#plain", topic="Ei oppeja")
        clock.now = helsinki(1, 10, 1)
        poster.tick()
        assert bot.sent == [("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1)), ("PRIVMSG", "#plain", door_message(DOOR_1))]

    def test_an_unreadable_record_is_logged_and_the_day_starts_over(self, restartable, capsys):
        command, clock, start, state_file = restartable
        with open(state_file, "w") as f:
            f.write("{not json")
        bot, poster = start()
        poster.tick()
        assert bot.sent == [("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1)), ("PRIVMSG", "#plain", door_message(DOOR_1))]
        assert "could not read state.json" in capsys.readouterr().out
        with open(state_file) as f:
            assert json.load(f)["posted"] == {"#op": 1, "#plain": 1}

    def test_a_record_that_cannot_be_written_does_not_stop_the_post(self, tmp_path, capsys):
        bot = FakeBot()
        bot.join("#op", op=True, topic="Tervetuloa")
        command = fetching(JoulukalenteriCommand())
        poster = JoulukalenteriPoster(bot, command, ["#op"], clock=Clock(helsinki(1, 10)),
                                      state_file=str(tmp_path / "missing" / "state.json"))
        poster.VIDEO_WAIT = datetime.timedelta(0)
        poster.tick()
        assert bot.sent == [("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1))]
        assert "could not write state.json" in capsys.readouterr().out

    def test_no_temporary_file_is_left_behind(self, restartable, tmp_path):
        command, clock, start, state_file = restartable
        bot, poster = start()
        poster.tick()
        assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]

    def test_a_restart_after_a_later_video_posts_it_nothing_again(self, restartable):
        command, clock, start, state_file = restartable
        bot, poster = start()
        poster.tick()
        command.site.feed = DOOR_1_FEED
        clock.now = helsinki(1, 10, 1)
        poster.tick()
        assert ("PRIVMSG", "#plain", video_message(1, VIDEO_1)) in bot.sent
        bot, poster = start()
        for minute in range(2, 30):
            clock.now = helsinki(1, 10, minute)
            poster.tick()
        assert bot.sent == []


class TestFeedParams:
    def test_the_channel_and_a_value_that_changes_from_read_to_read(self):
        first, later = feed_params(helsinki(3, 10, 0, 0)), feed_params(helsinki(3, 10, 1, 0))
        assert first["channel_id"] == later["channel_id"] == CHANNEL_ID
        assert first["_"] != later["_"]

    def test_the_value_is_the_same_in_any_time_zone(self):
        moment = helsinki(3, 10)
        assert feed_params(moment) == feed_params(moment.astimezone(datetime.timezone.utc))
