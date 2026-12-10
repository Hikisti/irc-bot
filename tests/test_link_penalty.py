"""Link penalties: the length rules, the split-link rule and the cooldown, without IRC."""
import pytest

from link_penalty import (
    COOLDOWN_SECONDS, MAJOR, MAJOR_URL_CHARS, MINOR, MINOR_URL_CHARS, SPLIT_LINE_BYTES, TAIL_WITHIN_SECONDS,
    LinkPenalties, Previous, is_cut_off, is_tail, judge, level_for_length, penalty_allowed,
)


def url(chars):
    """A link exactly `chars` characters long, shaped like the signed CDN links that prompted this."""
    head = "https://scontent.xx.fbcdn.net/v/t39.30808-6/photo.jpg?_nc_cat=1&oh="
    return head + "a" * (chars - len(head))


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TestLength:
    @pytest.mark.parametrize("chars, level", [
        (MINOR_URL_CHARS - 1, None),
        (MINOR_URL_CHARS, MINOR),
        (MAJOR_URL_CHARS - 1, MINOR),
        (MAJOR_URL_CHARS, MAJOR),
    ])
    def test_thresholds(self, chars, level):
        assert level_for_length(chars) == level
        assert judge(f"katso {url(chars)}", None, 0) == level

    def test_a_message_without_a_link(self):
        assert judge("x" * 500, None, 0) is None

    def test_several_links_count_once_as_the_worst(self):
        assert judge(f"{url(260)} ja {url(450)} ja {url(300)}", None, 0) == MAJOR


class TestCutOff:
    def test_a_link_running_to_the_end_of_a_long_line(self):
        assert is_cut_off(f"katso {url(300)}", SPLIT_LINE_BYTES)

    def test_a_short_line_is_not_cut_off(self):
        assert not is_cut_off(f"katso {url(300)}", SPLIT_LINE_BYTES - 1)

    def test_text_after_the_link_means_it_ended_where_the_sender_meant(self):
        assert not is_cut_off(f"{url(300)} hieno kuva", SPLIT_LINE_BYTES + 50)

    def test_a_long_line_without_a_link(self):
        assert not is_cut_off("x" * 450, SPLIT_LINE_BYTES + 50)


class TestTail:
    @pytest.mark.parametrize("message", [
        "aaaa&_nc_ht=scontent.xx&oe=6760ABCD",
        "=6760ABCD",
        "c2f0a9b8e7d6c5b4a3f2",  # no URL character, but long and with digits
        "/photo.jpg hieno kuva",  # the rest of the message after the link
    ])
    def test_the_rest_of_a_url(self, message):
        assert is_tail(message)

    @pytest.mark.parametrize("message", [
        "lol",
        "ok?",
        "hieno kuva",
        " &oe=6760ABCD",  # starts with a space: a new message, not the rest of the link
        "https://example.com/?a=b",  # a new link
        "",
        "äöäöäöäöäöäöäöäöäöäö",  # long, but nothing a URL would carry
        "hahahahahahahahaha",  # long, but a word
    ])
    def test_not_the_rest_of_a_url(self, message):
        assert not is_tail(message)


class TestSplit:
    def cut(self, at=0.0):
        return Previous(cut_off=True, at=at)

    def test_the_tail_draws_a_major(self):
        assert judge("&oe=6760ABCD", self.cut(), TAIL_WITHIN_SECONDS) == MAJOR

    def test_too_late_to_be_the_tail(self):
        assert judge("&oe=6760ABCD", self.cut(), TAIL_WITHIN_SECONDS + 0.1) is None

    def test_after_a_message_that_was_not_cut_off(self):
        assert judge("&oe=6760ABCD", Previous(cut_off=False, at=0.0), 1) is None

    def test_a_word_after_a_cut_off_link(self):
        assert judge("lol", self.cut(), 1) is None


class TestCooldown:
    def test_no_earlier_penalty(self):
        assert penalty_allowed(MINOR, None, None, 0)

    @pytest.mark.parametrize("level, last_level, allowed", [
        (MINOR, MINOR, False),
        (MAJOR, MINOR, True),
        (MINOR, MAJOR, False),
        (MAJOR, MAJOR, False),
    ])
    def test_within_it_only_a_more_severe_one(self, level, last_level, allowed):
        assert penalty_allowed(level, last_level, 0, COOLDOWN_SECONDS - 1) is allowed

    def test_after_it_anything(self):
        assert penalty_allowed(MINOR, MAJOR, 0, COOLDOWN_SECONDS)


class TestLinkPenalties:
    @pytest.fixture
    def clock(self):
        return FakeClock()

    @pytest.fixture
    def penalties(self, clock):
        return LinkPenalties(clock=clock)

    def post(self, penalties, message, nick="matti", channel="#c", line_bytes=100):
        return penalties.check(channel, nick, message, line_bytes)

    def test_the_replies(self, penalties):
        assert self.post(penalties, url(300)) == "matti: 2+2 Syy: vitun ruma URL"
        assert self.post(penalties, url(300), nick="liisa") == "liisa: 2+2 Syy: vitun ruma URL"
        assert self.post(penalties, url(450), nick="pekka") == "pekka: 5+20 Syy: vitun ruma URL"

    def test_a_short_link_draws_nothing(self, penalties):
        assert self.post(penalties, "https://example.com/") is None

    def test_the_cooldown_timeline(self, penalties, clock):
        assert self.post(penalties, url(300)).endswith("2+2 Syy: vitun ruma URL")
        clock.now += 180
        assert self.post(penalties, url(300)) is None
        clock.now += 120  # 5 minutes after the 2+2
        assert self.post(penalties, url(450)).endswith("5+20 Syy: vitun ruma URL")
        clock.now += 180
        assert self.post(penalties, url(500)) is None
        clock.now += 180
        assert self.post(penalties, url(300)) is None  # 6 minutes after the 5+20: the upgrade restarted it
        clock.now += 240
        assert self.post(penalties, url(300)).endswith("2+2 Syy: vitun ruma URL")

    def test_a_dropped_penalty_does_not_extend_the_cooldown(self, penalties, clock):
        self.post(penalties, url(300))
        clock.now += COOLDOWN_SECONDS - 1
        assert self.post(penalties, url(300)) is None
        clock.now += 1
        assert self.post(penalties, url(300)) is not None

    def test_each_nick_and_channel_has_its_own_cooldown(self, penalties):
        assert self.post(penalties, url(300))
        assert self.post(penalties, url(300), nick="liisa")
        assert self.post(penalties, url(300), channel="#d")
        assert self.post(penalties, url(300)) is None

    def test_nick_and_channel_ignore_case(self, penalties):
        assert self.post(penalties, url(300), nick="Matti", channel="#C")
        assert self.post(penalties, url(300), nick="matti", channel="#c") is None

    def test_a_split_link_with_text_before_it_is_upgraded(self, penalties, clock):
        first = f"{'katsokaa tätä ' * 8}{url(300)}"
        assert self.post(penalties, first, line_bytes=500).endswith("2+2 Syy: vitun ruma URL")
        clock.now += 1
        assert self.post(penalties, "&oe=6760ABCD").endswith("5+20 Syy: vitun ruma URL")

    def test_a_split_link_already_major_draws_one_penalty(self, penalties, clock):
        assert self.post(penalties, url(450), line_bytes=500).endswith("5+20 Syy: vitun ruma URL")
        clock.now += 1
        assert self.post(penalties, "&oe=6760ABCD") is None

    def test_the_tail_must_come_from_the_same_nick(self, penalties, clock):
        self.post(penalties, url(300), line_bytes=500)
        clock.now += 1
        assert self.post(penalties, "&oe=6760ABCD", nick="liisa") is None

    def test_a_message_in_between_breaks_the_split(self, penalties, clock):
        self.post(penalties, url(300), line_bytes=500)
        clock.now += 1
        self.post(penalties, "lol")
        clock.now += 1
        assert self.post(penalties, "&oe=6760ABCD") is None

    def test_a_cut_off_link_inside_the_cooldown_still_upgrades(self, penalties, clock):
        """Split detection keeps running through a cooldown."""
        self.post(penalties, url(300))
        clock.now += 60
        assert self.post(penalties, url(300), line_bytes=500) is None
        clock.now += 1
        assert self.post(penalties, "&oe=6760ABCD").endswith("5+20 Syy: vitun ruma URL")

    def test_old_entries_are_forgotten(self, penalties, clock):
        self.post(penalties, url(300))
        self.post(penalties, "hei", nick="liisa")
        clock.now += COOLDOWN_SECONDS - 1
        self.post(penalties, "moi", nick="pekka")
        assert len(penalties._nicks) == 3
        clock.now += 1
        self.post(penalties, "moi", nick="pekka")
        assert set(penalties._nicks) == {("#c", "pekka")}
