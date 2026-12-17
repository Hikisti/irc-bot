from unittest.mock import MagicMock

import pytest
import requests

import beer_command
import checkins
import database
from beer_command import BOLD, MAX_LINE_BYTES, CallBudget, _RateLimited
from checkins import (CheckinsCommand, CheckinsPoster, bio_verdict, checkin_items, format_checkin, new_checkins,
                      round_fits, signup_refusal, valid_name)


@pytest.fixture(autouse=True)
def fresh_budget(monkeypatch):
    """The call budget is shared by the whole bot, so each test starts with a fresh one."""
    budget = CallBudget()
    monkeypatch.setattr(beer_command, "BUDGET", budget)
    return budget


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("UNTAPPD_CLIENT_ID", "test-id")
    monkeypatch.setenv("UNTAPPD_CLIENT_SECRET", "test-secret")


OLUTMIES, VIINIMIES = 7, 8  # account uids


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def checkin(checkin_id, name="KBS", rating=4.25, **extra):
    item = {
        "checkin_id": checkin_id,
        "created_at": "Thu, 17 Dec 2026 20:00:00 +0000",
        "rating_score": rating,
        "checkin_comment": "COMMENT-TEXT",
        "beer": {"bid": 3839, "beer_name": name, "beer_style": "Stout - Imperial / Double", "beer_abv": 12,
                 "beer_slug": "founders-brewing-co-kbs"},
        "brewery": {"brewery_name": "Founders Brewing Co.", "country_name": "United States"},
        "user": {"user_name": "olutmies", "uid": OLUTMIES, "is_private": 0},
        "venue": {"venue_name": "VENUE-NAME", "location": {"venue_city": "VENUE-CITY"}},
    }
    item.update(extra)
    return item


def checkins_reply(*items):
    return {"checkins": {"count": len(items), "items": list(items)}, "pagination": {}}


def user_reply(bio="", user_name="olutmies", is_private=0, uid=OLUTMIES):
    return {"user": {"uid": uid, "user_name": user_name, "bio": bio, "location": "", "is_private": is_private}}


class TestValidName:
    @pytest.mark.parametrize("name", ["olutmies", "Olut_Mies", "a", "x.y-z", "a" * 40])
    def test_valid(self, name):
        assert valid_name(name)

    @pytest.mark.parametrize("name", ["", "..", ".hidden", "-x", "a/b", "a?b", "a b", "ä", "a" * 41, None])
    def test_invalid(self, name):
        assert not valid_name(name)


class TestSignupRefusal:
    def test_a_free_name_is_taken(self):
        assert signup_refusal([], "#chan", "matti", "olutmies") is None

    def test_the_same_signup_again(self):
        rows = [("#chan", "Matti", "OlutMies", OLUTMIES)]
        assert "already announced here" in signup_refusal(rows, "#CHAN", "matti", "olutmies")

    def test_a_name_another_nick_has_here(self):
        rows = [("#chan", "Pekka", "olutmies")]
        assert signup_refusal(rows, "#chan", "matti", "olutmies") == "olutmies is already followed here, as Pekka."

    def test_the_same_name_in_another_channel_is_fine(self):
        assert signup_refusal([("#other", "pekka", "olutmies")], "#chan", "matti", "olutmies") is None

    def test_the_cap_counts_distinct_names(self):
        rows = [("#chan", f"n{i}", f"name{i}") for i in range(checkins.MAX_FOLLOWED)]
        assert "Already following" in signup_refusal(rows, "#chan", "matti", "olutmies")
        # A name already polled for another channel costs no call more.
        assert signup_refusal(rows, "#other", "matti", "name0") is None

    def test_at_the_cap_a_nick_may_change_its_own_name(self):
        rows = [("#chan", f"n{i}", f"name{i}") for i in range(checkins.MAX_FOLLOWED)]
        assert signup_refusal(rows, "#chan", "n0", "newname") is None


class TestBioVerdict:
    def test_the_code_in_the_bio_proves_it(self):
        assert bio_verdict(user_reply("hi kukisti-ab12cd")["user"], "OLUTMIES", "kukisti-ab12cd") == (True, "olutmies", OLUTMIES)

    def test_a_code_only_in_the_location_does_not_count(self):
        user = {"user_name": "olutmies", "bio": "Kokkola", "location": "kukisti-ab12cd"}
        assert not bio_verdict(user, "olutmies", "kukisti-ab12cd")[0]

    def test_the_code_is_matched_ignoring_case(self):
        assert bio_verdict(user_reply("KUKISTI-AB12CD")["user"], "olutmies", "kukisti-ab12cd")[0]

    def test_no_code_yet(self):
        proved, said, _ = bio_verdict(user_reply("")["user"], "olutmies", "kukisti-ab12cd")
        assert not proved and "kukisti-ab12cd" in said and "isn't in olutmies's Untappd profile" in said

    def test_a_private_profile(self):
        proved, said, _ = bio_verdict(user_reply("kukisti-ab12cd", is_private=1)["user"], "olutmies", "kukisti-ab12cd")
        assert not proved and "private" in said

    def test_another_profile_in_the_reply(self):
        proved, said, _ = bio_verdict(user_reply("kukisti-ab12cd", user_name="someone")["user"], "olutmies",
                                   "kukisti-ab12cd")
        assert not proved and "No Untappd profile named olutmies" in said

    @pytest.mark.parametrize("user", [None, [], {"bio": "kukisti-ab12cd"}, {"user_name": "olutmies", "bio": 5}])
    def test_odd_replies(self, user):
        assert not bio_verdict(user, "olutmies", "kukisti-ab12cd")[0]


class TestCheckinItems:
    def test_items_with_an_id(self):
        reply = checkins_reply(checkin(2), {"checkin_id": "3"}, "junk", {"checkin_id": True}, checkin(1))
        assert [item["checkin_id"] for item in checkin_items(reply)] == [2, 1]

    def test_no_checkins_is_an_empty_list(self):
        assert checkin_items(checkins_reply()) == []

    @pytest.mark.parametrize("reply", [None, [], {}, {"checkins": None}, {"checkins": {"items": "x"}}])
    def test_another_shape_is_none(self, reply):
        assert checkin_items(reply) is None


class TestNewCheckins:
    def test_newer_ones_oldest_first(self):
        posted, newest, skipped = new_checkins([checkin(12), checkin(11), checkin(10)], 10)
        assert [item["checkin_id"] for item in posted] == [11, 12]
        assert (newest, skipped) == (12, 0)

    def test_a_feed_that_ignored_min_id_posts_nothing_twice(self):
        assert new_checkins([checkin(9), checkin(8)], 10) == ([], 10, 0)

    def test_only_the_newest_few_of_a_burst(self):
        items = [checkin(i) for i in range(20, 10, -1)]
        posted, newest, skipped = new_checkins(items, 10)
        assert [item["checkin_id"] for item in posted] == [18, 19, 20]
        assert (newest, skipped) == (20, 7)


class TestFormatCheckin:
    def test_the_line(self):
        assert format_checkin(checkin(1234567890), "matti", "olutmies") == (
            f"Check-in: matti (olutmies) - {BOLD}KBS{BOLD} (Stout - Imperial / Double, 12%, Founders Brewing Co.) - rated 4.25/5 - "
            "https://untappd.com/user/olutmies/checkin/1234567890 (via Untappd)")

    def test_never_the_venue_or_the_comment(self):
        line = format_checkin(checkin(1), "matti", "olutmies")
        assert "VENUE" not in line and "COMMENT" not in line

    def test_an_unrated_checkin(self):
        line = format_checkin(checkin(1, rating=0), "matti", "olutmies")
        assert "rated" not in line and line.endswith("- https://untappd.com/user/olutmies/checkin/1 (via Untappd)")

    def test_a_whole_rating(self):
        assert " - rated 4/5 - " in format_checkin(checkin(1, rating=4), "matti", "olutmies")

    def test_no_beer_name_no_line(self):
        assert format_checkin(checkin(1, name=" "), "matti", "olutmies") is None
        assert format_checkin({"checkin_id": 1, "beer": None}, "matti", "olutmies") is None

    def test_a_long_name_is_cut_never_the_tail(self):
        line = format_checkin(checkin(1, name="Ä" * 400), "matti", "olutmies")
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.startswith("Check-in: matti (olutmies) - ") and line.endswith("/checkin/1 (via Untappd)")

    def test_a_name_that_looks_like_a_tracker_line_comes_after_the_label(self):
        assert format_checkin(checkin(1, name="FINAL: X 3-2 Y"), "matti", "olutmies").startswith("Check-in: matti (olutmies) - ")


class TestRoundFits:
    def test_the_reserve_stays_free(self):
        assert round_fits(beer_command.RATINGS_RESERVE + 5, 5)
        assert not round_fits(beer_command.RATINGS_RESERVE + 4, 5)


class FakeGet:
    """Stands in for UntappdClient._get: each call takes the next reply (an exception is raised); the calls
    are kept, and a call past the replies fails the test instead of looping."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, path, params):
        self.calls.append((path, params))
        assert self.replies, f"unexpected call {path}"
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} Client Error", response=response)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def command(clock):
    return CheckinsCommand(clock=clock)


def code_of(reply):
    return next(word for word in reply.split() if word.startswith("kukisti-"))


class TestCommand:
    def test_a_bare_call_lists_nobody(self, command):
        assert command.execute("", channel="#chan", nick="matti").startswith("Nobody's check-ins are announced here")

    @pytest.mark.parametrize("args", ["add", "add a b", "remove x", "list", "olutmies"])
    def test_anything_else_gets_the_usage(self, command, args):
        assert command.execute(args, channel="#chan", nick="matti").startswith("Usage: !checkins add")

    def test_an_invalid_name_makes_no_call(self, command):
        command._get = FakeGet()
        assert "isn't an Untappd name" in command.execute("add ../x", channel="#chan", nick="matti")

    def test_a_signup_with_the_code_in_the_bio(self, command):
        first = command.execute("add olutmies", channel="#chan", nick="Matti")
        code = code_of(first)
        assert "put " + code + " in About You in your Untappd Profile Settings" in first
        command._get = FakeGet(user_reply(f"Cheers! {code}", user_name="OlutMies"))
        reply = command.execute("add olutmies", channel="#chan", nick="Matti")
        assert reply.startswith("Matti: OlutMies's new check-ins will be announced here")
        assert command._get.calls == [("/user/info/olutmies", {"compact": "true"})]
        assert checkins.follows() == [("#chan", "Matti", "OlutMies", OLUTMIES)]
        assert command.execute("", channel="#CHAN", nick="x") == "Check-ins announced here: Matti (OlutMies). (via Untappd)"

    def test_the_profile_is_read_again_after_a_pause(self, command, clock):
        code = code_of(command.execute("add olutmies", channel="#chan", nick="matti"))
        command._get = FakeGet(user_reply(""), user_reply(code))
        assert "isn't in olutmies's Untappd profile yet" in command.execute("add olutmies", channel="#chan", nick="matti")
        assert "wait half a minute" in command.execute("add olutmies", channel="#chan", nick="matti")
        clock.now += checkins.CHECK_GAP_SECONDS
        assert "will be announced here" in command.execute("add olutmies", channel="#chan", nick="matti")

    def test_an_expired_code_gets_a_new_one(self, command, clock):
        old = code_of(command.execute("add olutmies", channel="#chan", nick="matti"))
        clock.now += checkins.CODE_SECONDS
        command._get = FakeGet()
        new = code_of(command.execute("add olutmies", channel="#chan", nick="matti"))
        assert new != old

    def test_another_name_gets_a_new_code(self, command):
        command.execute("add olutmies", channel="#chan", nick="matti")
        command._get = FakeGet()
        assert "put kukisti-" in command.execute("add viinimies", channel="#chan", nick="matti")

    def test_the_code_is_the_nicks_own(self, command):
        code_of(command.execute("add olutmies", channel="#chan", nick="matti"))
        command._get = FakeGet()
        assert "put kukisti-" in command.execute("add olutmies", channel="#chan", nick="pekka")
        assert "put kukisti-" in command.execute("add olutmies", channel="#other", nick="matti")

    def test_an_unknown_profile(self, command):
        command.execute("add olutmies", channel="#chan", nick="matti")
        command._get = FakeGet(http_error(404))
        assert command.execute("add olutmies", channel="#chan", nick="matti") == \
            "No Untappd profile by that name. (via Untappd)"
        assert checkins.follows() == []

    def test_a_private_profile_is_refused(self, command):
        code = code_of(command.execute("add olutmies", channel="#chan", nick="matti"))
        command._get = FakeGet(user_reply(code, is_private=1))
        assert "private" in command.execute("add olutmies", channel="#chan", nick="matti")
        assert checkins.follows() == []

    def test_the_rate_limit(self, command):
        command.execute("add olutmies", channel="#chan", nick="matti")
        command._get = FakeGet(_RateLimited())
        assert command.execute("add olutmies", channel="#chan", nick="matti") == beer_command.RATE_LIMITED

    def test_remove(self, command):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        assert command.execute("remove", channel="#chan", nick="matti") == \
            "matti, your check-ins are no longer announced here."
        assert checkins.follows() == []
        assert "weren't being announced" in command.execute("remove", channel="#chan", nick="matti")

    def test_no_key(self, command, monkeypatch):
        command.execute("add olutmies", channel="#chan", nick="matti")
        command.client_id = None
        assert "UNTAPPD_CLIENT_ID" in command.execute("add olutmies", channel="#chan", nick="matti")

    def test_a_database_that_cannot_be_read(self, command, monkeypatch):
        monkeypatch.setattr(checkins, "follows", lambda: None)
        assert command.execute("", channel="#chan", nick="matti").startswith("Error:")
        assert command.execute("add olutmies", channel="#chan", nick="matti").startswith("Error:")


@pytest.fixture
def bot():
    return MagicMock()


def poster(bot, *replies, channels=("#chan", "#Other")):
    client = beer_command.UntappdClient()
    client._get = FakeGet(*replies)
    return CheckinsPoster(bot, list(channels), client=client)


def sent(bot):
    return [(call.args[0], call.args[1]) for call in bot.send_message.call_args_list]


class TestPoster:
    def test_nobody_followed_no_call(self, bot):
        p = poster(bot)
        p.tick()
        assert p.client._get.calls == []

    def test_the_first_round_only_notes_the_newest(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(100)))
        p.tick()
        assert p.client._get.calls == [("/user/checkins/olutmies", {"limit": 1})]
        assert sent(bot) == []

    def test_later_rounds_post_what_is_new(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        checkins.add_follow("#other", "Pekka", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(100)), checkins_reply(checkin(102), checkin(101)), checkins_reply())
        p.tick()
        p.tick()
        assert p.client._get.calls[1] == ("/user/checkins/olutmies", {"limit": 10, "min_id": 100})
        lines = sent(bot)
        assert [channel for channel, _ in lines] == ["#chan", "#Other", "#chan", "#Other"]
        assert lines[0][1].startswith("Check-in: Matti (olutmies) - ") and lines[0][1].endswith("/checkin/101 (via Untappd)")
        assert lines[1][1].startswith("Check-in: Pekka (olutmies) - ")
        assert lines[2][1].endswith("/checkin/102 (via Untappd)")
        p.tick()
        assert p.client._get.calls[2] == ("/user/checkins/olutmies", {"limit": 10, "min_id": 102})
        assert len(sent(bot)) == 4

    def test_a_profile_with_no_checkins_yet_is_seeded_again(self, bot):
        # No starting point yet, so the next round seeds rather than posting older check-ins as new.
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(), checkins_reply(checkin(5)), checkins_reply(checkin(6), checkin(5)))
        p.tick()
        p.tick()
        p.tick()
        assert [params for _, params in p.client._get.calls] == [{"limit": 1}, {"limit": 1},
                                                                  {"limit": 10, "min_id": 5}]
        assert len(sent(bot)) == 1 and sent(bot)[0][1].endswith("/checkin/6 (via Untappd)")

    def test_a_channel_without_the_command_is_ignored(self, bot):
        checkins.add_follow("#elsewhere", "Matti", "olutmies", OLUTMIES)
        p = poster(bot)
        p.tick()
        assert p.client._get.calls == []

    def test_a_round_that_would_eat_into_the_reserve_is_skipped(self, bot, fresh_budget):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        for _ in range(fresh_budget.max_calls - beer_command.RATINGS_RESERVE):
            fresh_budget.take()
        p = poster(bot)
        p.tick()
        assert p.client._get.calls == []

    def test_the_rate_limit_ends_the_round(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        checkins.add_follow("#chan", "Pekka", "viinimies", VIINIMIES)
        p = poster(bot, _RateLimited())
        p.tick()
        assert len(p.client._get.calls) == 1

    def test_failures_in_a_row_drop_the_profile_until_it_signs_up_again(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, *[http_error(500)] * checkins.MAX_FAILURES, checkins_reply(checkin(5)))
        for _ in range(checkins.MAX_FAILURES + 2):
            p.tick()
        assert len(p.client._get.calls) == checkins.MAX_FAILURES
        checkins.remove_follow("#chan", "Matti")
        p.tick()
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p.tick()
        assert p.client._get.calls[-1] == ("/user/checkins/olutmies", {"limit": 1})

    def test_a_success_clears_the_failures(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        replies = [checkins_reply(checkin(1))]
        for _ in range(3):
            replies += [http_error(500)] * (checkins.MAX_FAILURES - 1) + [checkins_reply()]
        p = poster(bot, *replies)
        for _ in range(len(replies)):
            p.tick()
        assert len(p.client._get.calls) == len(replies)

    def test_a_removed_signup_starts_afresh(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(1)), checkins_reply(checkin(9)))
        p.tick()
        checkins.remove_follow("#chan", "Matti")
        p.tick()
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p.tick()
        assert p.client._get.calls[-1][1] == {"limit": 1}
        assert sent(bot) == []

    @staticmethod
    def remove_during_the_poll(p, channel, nick):
        """The poll's reply comes back after `nick` was removed in `channel`, as when a remove lands mid-round."""
        fetch = p.client._get

        def get(path, params):
            if params.get("min_id"):
                checkins.remove_follow(channel, nick)
            return fetch(path, params)
        p.client._get = get

    def test_a_signup_removed_during_the_round_is_not_announced(self, bot, capsys):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(1)), checkins_reply(checkin(2)))
        p.tick()
        self.remove_during_the_poll(p, "#chan", "matti")
        p.tick()
        assert sent(bot) == []
        assert "1 new check-ins not posted, the signup is gone" in capsys.readouterr().out

    def test_a_removal_in_one_channel_leaves_the_others(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        checkins.add_follow("#other", "Pekka", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(1)), checkins_reply(checkin(2)))
        p.tick()
        self.remove_during_the_poll(p, "#chan", "Matti")
        p.tick()
        assert [(channel, line.split(" - ")[0]) for channel, line in sent(bot)] == [
            ("#Other", "Check-in: Pekka (olutmies)")]

    def test_an_odd_reply_counts_as_a_failure_and_posts_nothing(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(1)), {"checkins": "x"})
        p.tick()
        p.tick()
        assert sent(bot) == [] and p._failures == {OLUTMIES: 1}

    def test_no_key_no_calls(self, bot, monkeypatch):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot)
        p.client.client_id = None
        p.tick()
        assert p.client._get.calls == []


class TestTheDatabase:
    @pytest.fixture
    def unreachable(self, monkeypatch, tmp_path):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))

    def test_an_unreachable_database_is_reported_not_raised(self, unreachable, capsys):
        assert checkins.follows() is None
        assert checkins.add_follow("#chan", "matti", "olutmies", OLUTMIES) is False
        assert checkins.remove_follow("#chan", "matti") is None
        assert capsys.readouterr().out.count("Check-ins: failed to") == 3

    def test_the_command_says_so(self, unreachable, command):
        assert command.execute("remove", channel="#chan", nick="matti").startswith("Error:")
        assert command.execute("", channel="#chan", nick="matti").startswith("Error:")

    def test_a_confirmed_signup_that_cannot_be_saved(self, command, monkeypatch):
        code = code_of(command.execute("add olutmies", channel="#chan", nick="matti"))
        command._get = FakeGet(user_reply(code))
        monkeypatch.setattr(checkins, "add_follow", lambda *args: False)
        assert command.execute("add olutmies", channel="#chan", nick="matti").startswith("Error:")

    def test_the_poster_skips_the_round(self, unreachable, bot):
        p = poster(bot)
        p.tick()
        assert p.client._get.calls == []


class TestPosterLoop:
    def test_a_failing_round_does_not_end_the_loop(self, bot, monkeypatch, capsys):
        p = poster(bot)
        monkeypatch.setattr(p, "_round", MagicMock(side_effect=RuntimeError("boom")))
        p.tick()
        assert "Check-ins: round failed: boom" in capsys.readouterr().out

    def test_run_rounds_until_stopped(self, bot, monkeypatch):
        p = poster(bot)
        stop = MagicMock()
        stop.is_set.side_effect = [False, False, True]
        monkeypatch.setattr(p, "tick", MagicMock())
        p.run(stop)
        assert p.tick.call_count == 2
        stop.wait.assert_called_with(checkins.POLL_SECONDS)

    def test_start_runs_in_a_daemon_thread(self, bot, monkeypatch):
        thread = MagicMock()
        monkeypatch.setattr(checkins.threading, "Thread", thread)
        poster(bot).start()
        assert thread.call_args.kwargs["daemon"] is True
        thread.return_value.start.assert_called_once()

    def test_a_failed_poll_is_journaled_without_the_name(self, bot, capsys):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, http_error(500))
        p.tick()
        out = capsys.readouterr().out
        assert "Check-ins: a poll failed (HTTPError)" in out and "olutmies" not in out


class TestTheRest:
    def test_a_refused_signup_makes_no_call_and_gives_no_code(self, command):
        checkins.add_follow("#chan", "Pekka", "olutmies", OLUTMIES)
        command._get = FakeGet()
        assert command.execute("add olutmies", channel="#chan", nick="matti") == \
            "olutmies is already followed here, as Pekka."

    @pytest.mark.parametrize("error, expected", [(beer_command._Redirected(), beer_command.UNEXPECTED_REPLY),
                                                 (http_error(500), "Error: Untappd returned HTTP 500")])
    def test_other_failures_of_the_profile_check(self, command, error, expected):
        command.execute("add olutmies", channel="#chan", nick="matti")
        command._get = FakeGet(error)
        assert command.execute("add olutmies", channel="#chan", nick="matti").startswith(expected)

    def test_a_burst_posts_the_newest_few_and_says_so(self, bot, capsys):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(10)), checkins_reply(*[checkin(i) for i in range(20, 10, -1)]))
        p.tick()
        p.tick()
        assert len(sent(bot)) == checkins.MAX_PER_ROUND
        assert "7 older new check-ins of one profile left out" in capsys.readouterr().out


class TestBoundToTheAccount:
    """A signup is bound to the account's uid, because a name can change hands (security audit, 2026-12-17)."""

    @pytest.mark.parametrize("uid", [None, "7", True, 7.0])
    def test_a_profile_without_a_usable_uid_proves_nothing(self, uid):
        user = user_reply("kukisti-ab12cd")["user"]
        user["uid"] = uid
        assert bio_verdict(user, "olutmies", "kukisti-ab12cd") == (False, beer_command.UNEXPECTED_REPLY, None)

    def test_the_confirmed_signup_stores_the_uid(self, command):
        code = code_of(command.execute("add olutmies", channel="#chan", nick="matti"))
        command._get = FakeGet(user_reply(code, uid=4242))
        command.execute("add olutmies", channel="#chan", nick="matti")
        assert checkins.follows() == [("#chan", "matti", "olutmies", 4242)]

    def test_another_accounts_checkins_under_the_name_are_never_posted(self, bot, capsys):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        stranger = {"user_name": "olutmies", "uid": 99}
        p = poster(bot, checkins_reply(checkin(10)), *[checkins_reply(checkin(20 + i, user=stranger))
                                                         for i in range(checkins.MAX_FAILURES)])
        for _ in range(checkins.MAX_FAILURES + 2):
            p.tick()
        assert sent(bot) == []
        assert len(p.client._get.calls) == 1 + checkins.MAX_FAILURES  # then dropped
        out = capsys.readouterr().out
        assert "belong to another account (renamed?), not posted" in out and "olutmies" not in out

    def test_the_seed_ignores_another_accounts_checkins(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(50, user={"uid": 99})), checkins_reply(checkin(40)),
                   checkins_reply(checkin(41)))
        for _ in range(3):
            p.tick()
        assert [params for _, params in p.client._get.calls] == [{"limit": 1}, {"limit": 1},
                                                                  {"limit": 10, "min_id": 40}]
        assert [line for _, line in sent(bot)][0].endswith("/checkin/41 (via Untappd)")

    def test_a_mixed_reply_posts_only_the_own_ones(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(1)),
                   checkins_reply(checkin(3, user={"uid": 99}), checkin(2), checkin(4, user=None)))
        p.tick()
        p.tick()
        lines = [line for _, line in sent(bot)]
        assert len(lines) == 1 and lines[0].endswith("/checkin/2 (via Untappd)")


class TestHardening:
    def test_ids_outside_the_range_are_ignored(self):
        reply = checkins_reply(checkin(0), checkin(-5), checkin(10**12), checkin(10**4000), checkin(3))
        assert [item["checkin_id"] for item in checkin_items(reply)] == [3]

    def test_an_id_listed_twice_is_posted_once(self):
        posted, newest, skipped = new_checkins([checkin(12), checkin(12), checkin(11)], 10)
        assert [item["checkin_id"] for item in posted] == [11, 12] and (newest, skipped) == (12, 0)

    @pytest.mark.parametrize("rating", [6, 10**400, 5.01])
    def test_a_rating_outside_0_to_5_is_left_out_without_an_error(self, rating):
        line = format_checkin(checkin(1, rating=rating), "matti", "olutmies")
        assert "rated" not in line

    def test_the_pause_between_checks_holds_across_names(self, command, clock):
        command.execute("add olutmies", channel="#chan", nick="matti")
        command._get = FakeGet(user_reply(""))
        assert "isn't in olutmies's" in command.execute("add olutmies", channel="#chan", nick="matti")
        command.execute("add viinimies", channel="#chan", nick="matti")
        assert "wait half a minute" in command.execute("add viinimies", channel="#chan", nick="matti")
        clock.now += checkins.CHECK_GAP_SECONDS
        command._get = FakeGet(user_reply("", user_name="viinimies", uid=VIINIMIES))
        assert "isn't in viinimies's" in command.execute("add viinimies", channel="#chan", nick="matti")


class TestOwnerCommand:
    def run(self, *argv):
        lines = []
        status = checkins.owner_command(list(argv), out=lines.append)
        return status, lines

    def test_list(self):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        assert self.run("list") == (0, [f"#chan  Matti  (olutmies, uid {OLUTMIES})"])

    def test_list_with_no_signups(self):
        assert self.run("list") == (0, ["no signups"])

    def test_remove_someone_elses_signup(self):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        checkins.add_follow("#chan", "Pekka", "viinimies", VIINIMIES)
        status, lines = self.run("remove", "#CHAN", "matti")
        assert (status, lines) == (0, ["removed matti in #CHAN; nothing more is posted for it"])
        assert checkins.follows() == [("#chan", "Pekka", "viinimies", VIINIMIES)]

    def test_nothing_to_remove(self):
        assert self.run("remove", "#chan", "matti") == (1, ["no signup for matti in #chan"])

    @pytest.mark.parametrize("argv", [[], ["remove"], ["remove", "#chan"], ["list", "x"], ["drop", "#chan", "matti"]])
    def test_usage(self, argv):
        status, lines = self.run(*argv)
        assert status == 2 and lines == [checkins.OWNER_USAGE]

    def test_an_unreachable_database(self, monkeypatch, tmp_path):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))
        assert self.run("list")[0] == 2
        assert self.run("remove", "#chan", "matti")[0] == 2

    def test_the_poster_stops_at_its_next_round(self, bot):
        checkins.add_follow("#chan", "Matti", "olutmies", OLUTMIES)
        p = poster(bot, checkins_reply(checkin(1)))
        p.tick()
        self.run("remove", "#chan", "Matti")
        p.tick()
        assert len(p.client._get.calls) == 1 and p._last_seen == {}


class TestNicksFoldLikeTheServer:
    """QuakeNet's CASEMAPPING=rfc1459: [ ] \\ ~ are the capitals of { } | ^."""

    def test_the_fold(self):
        assert checkins.nick_key("Matti[]\\~") == checkins.nick_key("matti{}|^") == "matti{}|^"

    def test_remove_finds_the_signup_under_the_other_spelling(self, command):
        checkins.add_follow("#chan", "Matti[a]", "olutmies", OLUTMIES)
        assert "no longer announced" in command.execute("remove", channel="#chan", nick="matti{A}")
        assert checkins.follows() == []

    def test_the_owner_command_too(self):
        checkins.add_follow("#chan", "pekka^", "olutmies", OLUTMIES)
        assert checkins.owner_command(["remove", "#chan", "PEKKA~"], out=lambda line: None) == 0

    def test_a_second_signup_under_the_other_spelling_replaces_the_first(self):
        checkins.add_follow("#chan", "Matti|", "olutmies", OLUTMIES)
        checkins.add_follow("#chan", "matti\\", "viinimies", VIINIMIES)
        assert checkins.follows() == [("#chan", "matti\\", "viinimies", VIINIMIES)]

    def test_the_same_name_check_and_the_pending_code(self, command):
        checkins.add_follow("#chan", "Matti[", "olutmies", OLUTMIES)
        assert "already announced here" in command.execute("add olutmies", channel="#chan", nick="matti{")
        code = code_of(command.execute("add viinimies", channel="#chan", nick="Pekka["))
        command._get = FakeGet(user_reply(code, user_name="viinimies", uid=VIINIMIES))
        assert "will be announced" in command.execute("add viinimies", channel="#chan", nick="pekka{")


class TestDropSignupsOutside:
    def test_keeps_the_given_channels_and_drops_the_rest(self):
        checkins.add_follow("#chan", "matti", "olutmies", OLUTMIES)
        checkins.add_follow("#other", "pekka", "olutmies", OLUTMIES)
        checkins.add_follow("#gone", "liisa", "viinimies", VIINIMIES)
        assert checkins.drop_signups_outside(["#CHAN", "#other"]) == 1
        assert [row[0] for row in checkins.follows()] == ["#chan", "#other"]

    def test_no_channel_with_the_command_drops_them_all(self):
        checkins.add_follow("#chan", "matti", "olutmies", OLUTMIES)
        assert checkins.drop_signups_outside([]) == 1 and checkins.follows() == []

    def test_nothing_to_drop(self):
        assert checkins.drop_signups_outside(["#chan"]) == 0

    def test_an_unreachable_database(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))
        assert checkins.drop_signups_outside(["#chan"]) is None
        assert "Check-ins: failed to drop the signups of channels without !checkins" in capsys.readouterr().out
