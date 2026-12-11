"""Repost notices (link_reposts.py). Each test has its own empty database (tests/conftest.py)."""
import datetime

import pytest

import database
import link_reposts
from link_reposts import check, format_age, links, normalize, notice

T0 = datetime.datetime(2026, 12, 11, 12, 0, tzinfo=datetime.UTC)


def after(**delta):
    return T0 + datetime.timedelta(**delta)


class TestNormalize:
    @pytest.mark.parametrize("a, b", [
        ("https://yle.fi/a/74-2001234", "http://yle.fi/a/74-2001234"),
        ("https://yle.fi/a/74-2001234", "https://YLE.fi/a/74-2001234/"),
        ("https://yle.fi/a/74-2001234", "https://www.yle.fi/a/74-2001234#comments"),
        ("https://yle.fi/a/74-2001234", "https://yle.fi/a/74-2001234?utm_source=x&utm_medium=y"),
        ("https://yle.fi/a/74-2001234", "https://yle.fi/a/74-2001234?fbclid=IwAR0abc"),
        ("https://yle.fi/a/74-2001234", "https://yle.fi/a/74-2001234."),
        ("https://facebook.com/events/123", "https://m.facebook.com/events/123"),
        ("https://example.com/p?a=1&b=2", "https://example.com/p?b=2&a=1"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ?si=abcdef"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=42"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://youtube.com/shorts/dQw4w9WgXcQ"),
    ])
    def test_the_same_link_written_differently(self, a, b):
        assert normalize(a) == normalize(b) is not None

    @pytest.mark.parametrize("a, b", [
        ("https://yle.fi/a/74-2001234", "https://yle.fi/a/74-2001235"),
        ("https://example.com/Page", "https://example.com/page"),  # paths are case-sensitive
        ("https://example.com/p?id=1", "https://example.com/p?id=2"),
        ("https://example.com/", "https://example.com:8080/"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/watch?v=aaaaaaaaaaa"),
    ])
    def test_different_links(self, a, b):
        assert normalize(a) != normalize(b)

    @pytest.mark.parametrize("url", ["https://", "http://[::1", "https://example.com:notaport/"])
    def test_a_link_that_does_not_parse(self, url):
        assert normalize(url) is None

    def test_a_youtube_page_that_is_not_a_video_is_an_ordinary_link(self):
        assert normalize("https://www.youtube.com/@channel") == "youtube.com/@channel"


class TestLinks:
    def test_distinct_links_in_order_and_at_most_three(self):
        message = ("https://a.fi/1 https://A.fi/1/ https://b.fi/2 https://c.fi/3 https://d.fi/4")
        assert links(message) == ["a.fi/1", "b.fi/2"]  # the first three URLs, one of them a repeat

    def test_no_links(self):
        assert links("ei linkkejä tässä") == []


class TestNotice:
    def test_someone_elses_link_names_them_and_the_age(self):
        assert notice("Maija", T0, "matti", after(hours=3, minutes=5)) == "Wanha! Maija linkitti tämän 3 h sitten."

    def test_minutes_under_an_hour(self):
        assert notice("Maija", T0, "matti", after(minutes=42)) == "Wanha! Maija linkitti tämän 42 min sitten."

    def test_own_link_in_any_case(self):
        assert notice("Matti", T0, "matti", after(hours=1)) is None

    def test_within_the_quiet_minutes(self):
        assert notice("maija", T0, "matti", after(minutes=9, seconds=59)) is None
        assert notice("maija", T0, "matti", after(minutes=10)) is not None

    def test_older_than_the_retention(self):
        assert notice("maija", T0, "matti", after(hours=23, minutes=59)) is not None
        assert notice("maija", T0, "matti", after(hours=24)) is None

    def test_format_age(self):
        assert [format_age(datetime.timedelta(minutes=m)) for m in (10, 59, 60, 119, 120)] == [
            "10 min", "59 min", "1 h", "1 h", "2 h"]


class TestCheck:
    def test_a_new_link_is_recorded_and_gets_no_notice(self):
        assert check("#Chan", "Maija", "katso https://yle.fi/a/1", now=T0) is None
        with database.connect() as conn:
            rows = conn.execute("SELECT channel, url_key, nick, at FROM link_posts").fetchall()
        assert rows == [("#chan", "yle.fi/a/1", "Maija", "2026-12-11T12:00:00+00:00")]

    def test_someone_else_reposting_gets_the_notice(self):
        check("#c", "Maija", "https://yle.fi/a/1", now=T0)
        assert check("#C", "matti", "http://www.yle.fi/a/1/", now=after(hours=2)) == (
            "Wanha! Maija linkitti tämän 2 h sitten.")

    def test_the_first_poster_stays_first(self):
        check("#c", "maija", "https://yle.fi/a/1", now=T0)
        check("#c", "matti", "https://yle.fi/a/1", now=after(minutes=5))   # quiet: no notice, not recorded
        check("#c", "liisa", "https://yle.fi/a/1", now=after(hours=1))
        assert check("#c", "pekka", "https://yle.fi/a/1", now=after(hours=2)) == (
            "Wanha! maija linkitti tämän 2 h sitten.")

    def test_another_channel_is_kept_apart(self):
        check("#a", "maija", "https://yle.fi/a/1", now=T0)
        assert check("#b", "matti", "https://yle.fi/a/1", now=after(hours=1)) is None

    def test_after_the_retention_the_link_is_new_again(self):
        check("#c", "maija", "https://yle.fi/a/1", now=T0)
        assert check("#c", "matti", "https://yle.fi/a/1", now=after(hours=25)) is None
        assert check("#c", "liisa", "https://yle.fi/a/1", now=after(hours=26)) == (
            "Wanha! matti linkitti tämän 1 h sitten.")

    def test_old_rows_are_deleted(self):
        check("#c", "maija", "https://yle.fi/a/1", now=T0)
        check("#c", "matti", "https://yle.fi/a/2", now=after(hours=24))
        with database.connect() as conn:
            assert conn.execute("SELECT url_key FROM link_posts").fetchall() == [("yle.fi/a/2",)]

    def test_one_notice_per_message_and_new_links_in_it_are_recorded(self):
        check("#c", "maija", "https://a.fi/1 https://b.fi/2", now=T0)
        reply = check("#c", "matti", "https://b.fi/2 https://a.fi/1 https://c.fi/3", now=after(hours=1))
        assert reply == "Wanha! maija linkitti tämän 1 h sitten."
        assert check("#c", "liisa", "https://c.fi/3", now=after(hours=2)) == "Wanha! matti linkitti tämän 1 h sitten."

    def test_a_message_without_links_does_not_touch_the_database(self, monkeypatch):
        monkeypatch.setattr(database, "connect", None)  # calling it would raise
        assert check("#c", "matti", "ei linkkiä", now=T0) is None

    def test_an_unreachable_database_costs_only_the_notice(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))
        assert check("#c", "matti", "https://yle.fi/a/1", now=T0) is None
        assert "Link reposts: failed to check a link: OperationalError" in capsys.readouterr().out

    def test_the_real_clock_is_used_without_now(self):
        assert check("#c", "maija", "https://yle.fi/a/1") is None
        with database.connect() as conn:
            (at,) = conn.execute("SELECT at FROM link_posts").fetchone()
        assert datetime.datetime.fromisoformat(at).tzinfo is not None
        assert link_reposts.RETENTION == datetime.timedelta(hours=24)


class TestCooldown:
    def test_notice_allowed(self):
        assert link_reposts.notice_allowed(None, 0)
        assert not link_reposts.notice_allowed(100, 159.9)
        assert link_reposts.notice_allowed(100, 160)

    def test_one_notice_per_channel_per_minute_and_links_still_recorded(self, monkeypatch):
        clock = [1000.0]
        notices = link_reposts.RepostNotices(clock=lambda: clock[0])
        times = iter([T0, after(hours=1), after(hours=1, seconds=10), after(hours=1, seconds=20),
                      after(hours=1, seconds=30), after(hours=2)])
        real_check = link_reposts.check
        monkeypatch.setattr(link_reposts, "check", lambda c, n, m: real_check(c, n, m, now=next(times)))

        assert notices.check("#c", "maija", "https://a.fi/1 https://b.fi/2") is None
        assert notices.check("#c", "matti", "https://a.fi/1") == "Wanha! maija linkitti tämän 1 h sitten."
        clock[0] += 10
        assert notices.check("#C", "liisa", "https://b.fi/2 https://c.fi/3") is None  # cooldown
        clock[0] += 10
        assert notices.check("#other", "liisa", "https://x.fi/9") is None  # new there: nothing to say
        clock[0] += 50
        assert notices.check("#c", "pekka", "https://b.fi/2") == "Wanha! maija linkitti tämän 1 h sitten."
        # c.fi/3 was recorded during the cooldown, under liisa
        assert notices.check("#c", "pekka", "https://c.fi/3") is None  # cooldown again (clock unchanged)
        assert real_check("#c", "maija", "https://c.fi/3", now=after(hours=3, minutes=1)) == (
            "Wanha! liisa linkitti tämän 2 h sitten.")  # recorded at 1 h 10 s
