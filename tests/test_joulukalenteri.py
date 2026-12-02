import datetime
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
    todays_door_number,
)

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


def fetching(command, html=DOOR_1_PAGE, error=None):
    """A session whose every response carries `html`: as the page's text, and as the REST API's content.rendered
    (read when asked, so a test that changes `text` changes both)."""
    response = MagicMock(text=html)
    response.json.side_effect = lambda: [{"content": {"rendered": response.text}}]
    command.session = MagicMock()
    command.session.get.return_value = response
    if error:
        command.session.get.side_effect = error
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
        command.session.get.return_value.raise_for_status.side_effect = requests.exceptions.HTTPError("503")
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

    def test_posts_everywhere_and_sets_the_topic_only_with_op(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        assert bot.sent == [
            ("PRIVMSG", "#op", door_message(DOOR_1)),
            ("TOPIC", "#op", new_topic("Tervetuloa", DOOR_1)),
            ("PRIVMSG", "#plain", door_message(DOOR_1)),
        ]

    def test_once_a_day(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        clock.now = helsinki(1, 10, 1)
        poster.tick()
        assert len(bot.sent) == 3
        assert command.session.get.call_count == 1

    def test_waits_for_the_page_to_show_todays_door(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(2, 10)
        poster.tick()
        assert bot.sent == []
        command.session.get.return_value.text = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 10, 4)
        poster.tick()
        assert bot.sent[0] == ("PRIVMSG", "#op", door_message(Door(2, "Hiiri", "https://gleam.io/b/luukku-2")))

    def test_a_later_time_on_the_page_is_waited_for(self, setup, capsys):
        bot, command, clock, poster = setup
        door_2 = Door(2, "Hiiri", "https://gleam.io/b/luukku-2")
        command.session.get.return_value.text = page(
            (2, "Palkintona Hiiri", door_2.link), opening="Luukku 2 </strong>aukeaa 2.12. klo 12")
        for now in (helsinki(2, 10), helsinki(2, 11, 59)):
            clock.now = now
            poster.tick()
        assert bot.sent == []
        clock.now = helsinki(2, 12)
        poster.tick()
        assert bot.sent[0] == ("PRIVMSG", "#op", door_message(door_2))
        assert capsys.readouterr().out.count("Joulukalenteri: luukku 2 opens at 12:00") == 1

    def test_a_door_that_goes_up_late_is_still_posted(self, setup):
        bot, command, clock, poster = setup
        command.session.get.return_value.text = page()
        clock.now = helsinki(2, 10)
        poster.tick()
        command.session.get.return_value.text = page((2, None, "https://gleam.io/b/luukku-2"))
        clock.now = helsinki(2, 15)
        poster.tick()
        assert bot.sent[0] == ("PRIVMSG", "#op", door_message(Door(2, None, "https://gleam.io/b/luukku-2")))

    def test_from_the_opening_the_page_is_read_every_minute(self, setup):
        bot, command, clock, poster = setup
        command.session.get.return_value.text = page()
        for minute in range(0, 5):
            clock.now = helsinki(2, 10, minute)
            poster.tick()
        assert command.session.get.call_count == 5

    def test_the_next_day_posts_the_next_door(self, setup):
        bot, command, clock, poster = setup
        clock.now = helsinki(1, 10)
        poster.tick()
        bot.channel_state.observe(f":Bot!u@h TOPIC #op :{new_topic('Tervetuloa', DOOR_1)}", "Bot")
        command.session.get.return_value.text = page((2, "Palkintona Hiiri", "https://gleam.io/b/luukku-2"))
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
        command.session.get.return_value.text = page(opening="Luukku 2 </strong>aukeaa 2.12. klo 12")
        clock.now = helsinki(2, 11, 50)
        poster.tick()
        command.session.get.side_effect = requests.exceptions.ConnectionError("down")
        assert poster._next_read == helsinki(2, 12)
        clock.now = helsinki(2, 12)
        poster.tick()
        # Every minute from 12:00, as the page said; with 10:00 assumed it would be 15 minutes by now.
        assert poster._next_read == helsinki(2, 12, 1)

    def test_a_failed_read_is_logged_and_tried_again(self, setup, capsys):
        bot, command, clock, poster = setup
        command.session.get.side_effect = requests.exceptions.ConnectionError("down")
        clock.now = helsinki(1, 10)
        poster.tick()
        assert bot.sent == []
        assert "Joulukalenteri: page read failed" in capsys.readouterr().out
        command.session.get.side_effect = None
        clock.now = helsinki(1, 10, 1)
        poster.tick()
        assert len(bot.sent) == 3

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
