import datetime
import os
import socket
import sys
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from channel_config import parse as parse_channels
from irc_bot import IrcBot


@pytest.fixture
def bot():
    b = IrcBot()
    b.sock = MagicMock()
    return b


class TestPong:
    def test_responds_with_pong_to_the_same_server(self, bot):
        # Note: the server token is echoed back exactly as split() gives
        # it, leading ":" included (real PING lines are "PING
        # :servername") - this is the bot's existing, working-in-
        # production behavior, not a new design choice.
        bot.pong("PING :irc.example.net")
        bot.sock.sendall.assert_called_once_with(b"PONG :irc.example.net\r\n")

    def test_prints_which_server_it_responded_to(self, bot, capsys):
        bot.pong("PING :irc.example.net")
        captured = capsys.readouterr()
        assert "Responding to PING from :irc.example.net" in captured.out


    def test_a_bare_ping_is_answered_instead_of_ending_the_listener(self, bot):
        # "PING" with no token once raised IndexError, which the listen loop's catch-all turns into a disconnect.
        bot.pong("PING")
        bot.sock.sendall.assert_called_once_with(b"PONG\r\n")

    def test_a_ping_with_a_token_without_colon(self, bot):
        bot.pong("PING irc.example.net")
        bot.sock.sendall.assert_called_once_with(b"PONG irc.example.net\r\n")


class TestNickInUse:
    def test_a_taken_nick_tries_one_with_an_underscore(self, bot, capsys):
        bot._try_another_nick()
        bot.sock.sendall.assert_called_once_with(b"NICK KukistiBot_\r\n")
        assert bot.nickname == "KukistiBot_"
        assert "NICK IN USE: KukistiBot, trying KukistiBot_" in capsys.readouterr().out

    def test_each_refusal_adds_one_more_until_the_limit(self, bot, capsys):
        for _ in range(bot.MAX_NICK_SUFFIX + 2):
            bot._try_another_nick()
        sent = [c.args[0] for c in bot.sock.sendall.call_args_list]
        assert sent == [b"NICK KukistiBot_\r\n", b"NICK KukistiBot__\r\n", b"NICK KukistiBot___\r\n"]
        assert "no more nicks to try" in capsys.readouterr().out

    def test_433_before_the_welcome_tries_another_nick(self, bot):
        TestListenDispatch()._stop_after_one_line(bot, b":irc.example.net 433 * KukistiBot :Nickname is already in use.\r\n")
        with patch.object(bot, "_try_another_nick") as retry:
            bot.listen()
        retry.assert_called_once()

    def test_433_after_the_welcome_is_ignored(self, bot):
        bot.registered = True
        TestListenDispatch()._stop_after_one_line(bot, b":irc.example.net 433 KukistiBot x :Nickname is already in use.\r\n")
        with patch.object(bot, "_try_another_nick") as retry:
            bot.listen()
        retry.assert_not_called()

    def test_the_welcome_marks_the_bot_registered(self, bot):
        TestListenDispatch()._stop_after_one_line(bot, b":irc.example.net 001 KukistiBot :Welcome\r\n")
        with patch.object(bot, "join_channels"):
            bot.listen()
        assert bot.registered


class TestExitStatus:
    """The bot exits 1 when the connection ended by itself and 0 only after stop()."""

    def _run_main(self, stop_requested, argv=("irc_bot.py",)):
        import irc_bot
        joined = []

        def fake_connect(self):
            joined.extend(self.channels)
            self.stop_requested = stop_requested

        with patch.object(irc_bot.IrcBot, "connect", fake_connect):
            self.joined = joined
            return irc_bot.main(list(argv))

    def test_debug_mode_joins_only_the_debug_channel(self):
        assert self._run_main(True, ("irc_bot.py", "--debug")) == 0
        assert self.joined == [IrcBot().command_handler.channel_config.debug_channel]

    def test_production_joins_every_configured_channel(self):
        self._run_main(True)
        assert self.joined == list(IrcBot().command_handler.channel_config.channels)

    def test_a_connection_that_ended_is_a_failure(self):
        assert self._run_main(False) == 1

    def test_a_requested_stop_is_not(self):
        assert self._run_main(True) == 0

    def test_stop_marks_the_stop_as_requested(self, bot):
        bot.stop()
        assert bot.stop_requested and not bot.running


class TestProcessMessage:
    """process_message() has no direct tests until now - only exercised
    indirectly through listen()'s dispatch tests, which don't cover its
    own parsing/routing (channel membership, command vs URL, malformed
    lines)."""

    def test_command_message_dispatches_to_command_handler(self, bot):
        bot.command_handler = MagicMock()
        bot.url_fetcher = MagicMock()

        bot.process_message(":alice!a@host PRIVMSG #bottest123 :!weather austin")

        bot.command_handler.handle_command.assert_called_once_with(
            bot, "alice", "#bottest123", "!weather austin"
        )
        bot.url_fetcher.submit.assert_not_called()

    def test_non_command_message_dispatches_to_url_fetcher(self, bot):
        bot.command_handler = MagicMock()
        bot.url_fetcher = MagicMock()

        bot.process_message(":alice!a@host PRIVMSG #bottest123 :check this out")

        bot.url_fetcher.submit.assert_called_once_with(
            "alice", "#bottest123", "check this out"
        )
        bot.command_handler.handle_command.assert_not_called()

    def test_message_in_an_unjoined_channel_is_ignored(self, bot):
        bot.command_handler = MagicMock()
        bot.url_fetcher = MagicMock()

        bot.process_message(":alice!a@host PRIVMSG #some-other-channel :!weather austin")

        bot.command_handler.handle_command.assert_not_called()
        bot.url_fetcher.submit.assert_not_called()

    def test_malformed_line_is_silently_ignored(self, bot):
        bot.command_handler = MagicMock()
        bot.url_fetcher = MagicMock()

        bot.process_message(":alice!a@host PRIVMSG")  # missing the trailing message part

        bot.command_handler.handle_command.assert_not_called()
        bot.url_fetcher.submit.assert_not_called()

class TestUrlTitlesInExclusiveChannel:
    """A channel with link titles off in channels.toml gets no title reply for a posted link, while
    every other channel still does. None is set in production, so a stand-in channel is used."""

    @pytest.fixture(autouse=True)
    def exclusive_channel(self, bot):
        bot.channels = ["#exclusive", "#nakkimuusi"]
        bot.command_handler.channel_config = parse_channels({
            "debug": {"channel": "#bottest123"},
            "channels": {"#exclusive": {"only": ["!stock"], "link_titles": False}, "#nakkimuusi": {}},
        }, bot.command_handler._commands)
        bot.url_fetcher = MagicMock()

    def test_link_in_an_exclusive_channel_gets_no_title_reply(self, bot):
        bot.process_message(":alice!a@host PRIVMSG #exclusive :look http://example.com/x")
        bot.url_fetcher.submit.assert_not_called()

    def test_channel_match_ignores_case(self, bot):
        bot.process_message(":alice!a@host PRIVMSG #EXCLUSIVE :http://example.com/x")
        bot.url_fetcher.submit.assert_not_called()

    def test_link_in_a_normal_channel_still_gets_its_title(self, bot):
        bot.process_message(":alice!a@host PRIVMSG #nakkimuusi :look http://example.com/x")
        bot.url_fetcher.submit.assert_called_once_with(
            "alice", "#nakkimuusi", "look http://example.com/x"
        )

    def test_a_command_still_reaches_the_handler_in_an_exclusive_channel(self, bot):
        bot.command_handler = MagicMock()
        bot.process_message(":alice!a@host PRIVMSG #exclusive :!stock aapl")
        bot.command_handler.handle_command.assert_called_once()

class TestLinkPenaltiesRouting:
    """process_message() hands every channel message that is not a command to the link penalties, before the
    link goes to the title fetcher, so the penalty goes out first."""

    LONG_URL = "https://scontent.xx.fbcdn.net/v/photo.jpg?oh=" + "a" * 300

    @pytest.fixture(autouse=True)
    def channels(self, bot):
        bot.channels = ["#quiet", "#nakkimuusi"]
        bot.command_handler.channel_config = parse_channels({
            "debug": {"channel": "#bottest123"},
            "channels": {"#quiet": {"link_penalties": False}, "#nakkimuusi": {}},
        }, bot.command_handler._commands)
        bot._sender = MagicMock()
        bot.url_fetcher = MagicMock()

    def sent(self, bot):
        return [c.args[0] for c in bot._sender.send.call_args_list]

    def test_a_long_link_gets_the_penalty_before_its_title(self, bot):
        order = MagicMock()
        bot._sender.send.side_effect = lambda *a, **k: order("penalty")
        bot.url_fetcher.submit.side_effect = lambda *a: order("title")
        bot.process_message(f":alice!a@host PRIVMSG #nakkimuusi :katso {self.LONG_URL}")
        assert self.sent(bot) == ["PRIVMSG #nakkimuusi :alice: 2+2 Syy: vitun ruma URL"]
        assert [c.args[0] for c in order.call_args_list] == ["penalty", "title"]

    def test_a_posted_penalty_is_counted_and_a_dropped_one_is_not(self, bot):
        import penalty_stats
        bot.process_message(f":alice!a@host PRIVMSG #nakkimuusi :katso {self.LONG_URL}")
        bot.process_message(f":alice!a@host PRIVMSG #nakkimuusi :taas {self.LONG_URL}")  # cooldown
        assert [row[1:4] for row in penalty_stats.totals("#nakkimuusi")] == [("alice", 1, 0)]

    def test_the_tail_of_a_split_link_reaches_the_penalties(self, bot):
        first = f":alice!a@host PRIVMSG #nakkimuusi :{'katsokaa tätä ' * 10}{self.LONG_URL}"
        bot.process_message(first)
        bot.process_message(":alice!a@host PRIVMSG #nakkimuusi :&oe=6760ABCD")
        assert self.sent(bot)[-1] == "PRIVMSG #nakkimuusi :alice: 5+20 Syy: vitun ruma URL"

    def test_no_penalty_where_the_channel_turned_them_off(self, bot):
        bot.process_message(f":alice!a@host PRIVMSG #quiet :katso {self.LONG_URL}")
        assert self.sent(bot) == []
        bot.url_fetcher.submit.assert_called_once()

    def test_a_command_with_a_long_link_draws_no_penalty(self, bot):
        bot.command_handler.handle_command = MagicMock()
        bot.process_message(f":alice!a@host PRIVMSG #nakkimuusi :!imdb {self.LONG_URL}")
        assert self.sent(bot) == []


class TestLinkRepostsRouting:
    """process_message() hands a channel message that is not a command to the repost notices, after the
    penalty and before the title fetcher, where the channel has them on."""

    @pytest.fixture(autouse=True)
    def channels(self, bot):
        bot.channels = ["#quiet", "#nakkimuusi"]
        bot.command_handler.channel_config = parse_channels({
            "debug": {"channel": "#bottest123"},
            "channels": {"#quiet": {"link_reposts": False}, "#nakkimuusi": {}},
        }, bot.command_handler._commands)
        bot._sender = MagicMock()
        bot.url_fetcher = MagicMock()

    def sent(self, bot):
        return [c.args[0] for c in bot._sender.send.call_args_list]

    def post(self, bot, nick, channel, text, minutes_later):
        import link_reposts
        when = datetime.datetime(2026, 12, 11, 12, 0, tzinfo=datetime.UTC) + datetime.timedelta(minutes=minutes_later)
        real_check = link_reposts.check
        with patch.object(link_reposts, "check", lambda c, n, m: real_check(c, n, m, now=when)):
            bot.process_message(f":{nick}!a@host PRIVMSG {channel} :{text}")

    def test_someone_elses_repost_gets_the_notice_before_its_title(self, bot):
        self.post(bot, "maija", "#nakkimuusi", "katso https://yle.fi/a/1", 0)
        order = MagicMock()
        bot._sender.send.side_effect = lambda *a, **k: order("notice")
        bot.url_fetcher.submit.side_effect = lambda *a: order("title")
        self.post(bot, "matti", "#nakkimuusi", "https://yle.fi/a/1/", 90)
        assert self.sent(bot) == ["PRIVMSG #nakkimuusi :Wanha! maija linkitti tämän 1 h sitten."]
        assert [c.args[0] for c in order.call_args_list] == ["notice", "title"]
        # a stale notice is dropped from the shared send queue, as a link title is
        assert bot._sender.send.call_args.kwargs["max_wait"] == 60

    def test_no_notice_where_the_channel_turned_them_off(self, bot):
        self.post(bot, "maija", "#quiet", "https://yle.fi/a/1", 0)
        self.post(bot, "matti", "#quiet", "https://yle.fi/a/1", 90)
        assert self.sent(bot) == []
        assert bot.url_fetcher.submit.call_count == 2

    def test_a_command_with_a_link_is_not_recorded(self, bot):
        bot.command_handler.handle_command = MagicMock()
        self.post(bot, "maija", "#nakkimuusi", "!imdb https://www.imdb.com/title/tt0111161/", 0)
        self.post(bot, "matti", "#nakkimuusi", "https://www.imdb.com/title/tt0111161/", 90)
        assert self.sent(bot) == []

class TestSendRaw:
    def test_sends_the_message_with_crlf(self, bot):
        # sendall() (not send()) guarantees the whole line goes out in one
        # call rather than potentially partial-writing.
        bot.send_raw("PRIVMSG #chan :hello")
        bot.sock.sendall.assert_called_once_with(b"PRIVMSG #chan :hello\r\n")
        bot.sock.send.assert_not_called()

    @pytest.mark.parametrize("breaker", ["\r", "\n", "\r\n", "\x00"])
    def test_a_line_break_or_nul_cannot_start_a_second_command(self, bot, breaker):
        bot.send_raw(f"PONG token{breaker}QUIT :injected")
        bot.sock.sendall.assert_called_once_with(b"PONG tokenQUIT :injected\r\n")

    def test_the_journal_shows_the_line_as_sent(self, bot, capsys):
        bot.send_raw("JOIN #chan\r\nPRIVMSG #chan :x")
        assert "> JOIN #chanPRIVMSG #chan :x\n" in capsys.readouterr().out

    def test_a_failed_journal_write_still_sends_the_line(self, bot, monkeypatch):
        def broken_write(_text):
            raise OSError("journal gone")
        monkeypatch.setattr(sys.stdout, "write", broken_write)
        bot.send_raw("PRIVMSG #chan :hello")  # must not raise
        bot.sock.sendall.assert_called_once_with(b"PRIVMSG #chan :hello\r\n")

    def test_socket_error_does_not_raise(self, bot):
        bot.sock.sendall.side_effect = OSError("broken pipe")
        bot.send_raw("PRIVMSG #chan :hello")  # must not raise

    def test_concurrent_calls_are_serialized_by_the_lock(self, bot):
        # Makes each sendall() call take a moment, so overlapping calls
        # would interleave if the lock weren't actually held around them.
        order = []
        lock_held_concurrently = threading.Event()
        currently_inside = threading.Event()

        def slow_sendall(data):
            if currently_inside.is_set():
                lock_held_concurrently.set()  # a second thread got in - bug
            currently_inside.set()
            order.append(data)
            time.sleep(0.05)
            currently_inside.clear()

        bot.sock.sendall.side_effect = slow_sendall

        threads = [
            threading.Thread(target=bot.send_raw, args=(f"PRIVMSG #chan :{i}",))
            for i in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2)

        assert not lock_held_concurrently.is_set()
        assert len(order) == 5


class TestSendMessage:
    def test_delegates_to_send_raw_with_privmsg_format(self, bot):
        bot.send_message("#chan", "hello world")
        bot.sock.sendall.assert_called_once_with(b"PRIVMSG #chan :hello world\r\n")

    def test_strips_newlines_from_the_message(self, bot):
        bot.send_message("#chan", "line one\nline two\rline three")
        sent = bot.sock.sendall.call_args[0][0]
        assert b"\n" not in sent[:-2]  # only the trailing \r\n terminator
        assert b"line one line two line three" in sent

    def test_a_title_cannot_frame_a_ctcp_message(self, bot):
        # A page title is text its author chose; \x01 at the start made the bot send a CTCP to the channel (#84).
        bot.send_message("#chan", "\x01ACTION waves\x01")
        bot.sock.sendall.assert_called_once_with(b"PRIVMSG #chan :ACTION waves\r\n")

    def test_every_stray_control_byte_is_removed_and_tabs_become_spaces(self, bot):
        kept = set("\x02\x03\x0f\x16\x1d\x1f")
        stray = "".join(chr(c) for c in [*range(32), 127] if chr(c) not in kept | {"\r", "\n", "\t"})
        bot.send_message("#chan", f"a{stray}b\tc")
        assert bot.sock.sendall.call_args[0][0] == b"PRIVMSG #chan :ab c\r\n"

    def test_the_formatting_codes_the_bot_uses_are_sent_unchanged(self, bot):
        line = "\x02\x0303GOAL:\x0f Toronto 1-0 Montreal \x1ditalic\x1d \x1funder\x1f \x16rev\x16 \x0304,01red\x03"
        bot.send_message("#nhl.fi", line)
        assert bot.sock.sendall.call_args[0][0] == f"PRIVMSG #nhl.fi :{line}\r\n".encode()


class TestListen:
    """listen()'s two ways of ending are both logged with a consistent
    "DISCONNECTED: ..." prefix, so a future incident's cause is one grep
    away instead of having to infer it from what's absent (see the real
    investigation this was built from: a network-side event that never
    touched the bot's own connection at all, confirmed only after several
    rounds of manual log correlation)."""

    def test_server_eof_is_logged_as_disconnected(self, bot, capsys):
        bot.running = True
        bot.sock.recv.return_value = b""  # server closed the connection

        bot.listen()  # loop exits on its own once running flips False

        assert bot.running is False
        captured = capsys.readouterr()
        assert "DISCONNECTED: server closed the connection (EOF)" in captured.out

    @pytest.mark.parametrize("link", ["http://[", "http://[x]/", "http://a＃b/"])
    def test_a_link_that_does_not_parse_does_not_end_the_bot(self, bot, capsys, link):
        # Anyone in a channel can post this; it once raised from the link-title path straight into listen()'s
        # catch-all, which ends the loop and the process. Now the loop carries on until the server closes.
        bot.running = True
        line = f":alice!a@host PRIVMSG #bottest123 :see {link}\r\n".encode()
        bot.sock.recv.side_effect = [line, b""]

        bot.listen()
        pending = bot.url_fetcher._pending
        deadline = time.monotonic() + 5  # the link-title worker finishes the message on its own thread
        while pending.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)

        out = capsys.readouterr().out
        assert pending.unfinished_tasks == 0
        assert "not fetching an address that does not parse" in out
        assert "DISCONNECTED: server closed the connection (EOF)" in out
        assert "error in listen loop" not in out
        assert not any("PRIVMSG #bottest123" in str(c) for c in bot.sock.sendall.call_args_list)

    def test_a_slow_link_does_not_hold_the_listener(self, bot):
        # The listener answers the server's PING; a page that never finishes once stalled it until the server
        # dropped the bot (#83). The fetch now runs on the link-title worker.
        release = threading.Event()
        with patch.object(bot.url_fetcher, "get_title", side_effect=lambda url: release.wait(timeout=5) and None):
            started = time.monotonic()
            bot.process_message(":alice!a@host PRIVMSG #bottest123 :see https://slow.example/")
            elapsed = time.monotonic() - started
            release.set()
        assert elapsed < 1

    def test_recv_exception_is_logged_as_disconnected_with_traceback(self, bot, capsys):
        bot.running = True
        bot.sock.recv.side_effect = OSError("connection reset by peer")

        bot.listen()

        assert bot.running is False
        captured = capsys.readouterr()
        assert "DISCONNECTED: error in listen loop: connection reset by peer" in captured.out
        # traceback.print_exc() writes to stderr, not stdout.
        assert "Traceback" in captured.err  # not just str(e) - see class docstring
        assert "OSError" in captured.err

    @staticmethod
    def _break_the_journal(monkeypatch):
        def broken_write(_text):
            raise OSError("journal gone")
        monkeypatch.setattr(sys.stdout, "write", broken_write)

    def test_a_broken_journal_still_ends_the_loop_on_eof(self, bot, monkeypatch):
        # A listener that died with running still set left connect() waiting for good: no restart.
        bot.running = True
        bot.sock.recv.return_value = b""
        self._break_the_journal(monkeypatch)
        with pytest.raises(OSError):
            bot.listen()
        assert bot.running is False

    def test_a_broken_journal_still_ends_the_loop_on_an_error(self, bot, monkeypatch):
        bot.running = True
        bot.sock.recv.side_effect = OSError("connection reset by peer")
        self._break_the_journal(monkeypatch)
        with pytest.raises(OSError):
            bot.listen()
        assert bot.running is False

    def test_a_broken_journal_still_ends_the_loop_on_a_ping_it_cannot_log(self, bot, monkeypatch):
        bot.running = True
        bot.sock.recv.return_value = b"PING :server\r\n"
        self._break_the_journal(monkeypatch)
        with pytest.raises(OSError):
            bot.listen()
        assert bot.running is False

    class _Clock:
        """A clock the fake recv() advances: each recv() that times out takes `step` seconds."""

        def __init__(self):
            self.now = 1000.0

        def __call__(self):
            return self.now

    def _silent_server(self, bot, clock, answers=None, step=30, max_calls=200):
        """recv() that times out after `step` s of fake time, unless `answers(now)` has data to return;
        fails loudly if the loop runs on for too long."""
        calls = []

        def recv(bufsize):
            calls.append(clock.now)
            if len(calls) > max_calls:
                raise AssertionError("recv() called again and again: the loop did not end")
            clock.now += step
            data = answers(clock.now) if answers else None
            if data is not None:
                return data
            raise socket.timeout("timed out")

        bot.sock.recv.side_effect = recv
        return calls

    def test_a_server_that_says_nothing_even_to_our_ping_ends_the_loop_after_the_read_timeout(self, bot, capsys):
        """Issue #52: nothing at all for READ_TIMEOUT_SECONDS means the connection is dead; the loop ends like it
        does on EOF so the process exits and the service manager restarts it."""
        clock = self._Clock()
        self._silent_server(bot, clock)
        bot.running = True
        with patch("irc_bot.time.monotonic", clock), patch.object(bot, "send_raw"):
            bot.listen()

        assert bot.running is False
        captured = capsys.readouterr()
        assert f"DISCONNECTED: nothing from the server for {bot.READ_TIMEOUT_SECONDS} s" in captured.out
        assert "Traceback" not in captured.err  # a timeout is an expected way to end, not a crash
        assert clock.now - 1000.0 >= bot.READ_TIMEOUT_SECONDS and clock.now - 1000.0 < bot.READ_TIMEOUT_SECONDS + 60

    def test_a_broken_journal_still_ends_the_loop_after_the_read_timeout(self, bot, monkeypatch):
        clock = self._Clock()
        self._silent_server(bot, clock)
        bot.running = True
        self._break_the_journal(monkeypatch)
        with patch("irc_bot.time.monotonic", clock), patch.object(bot, "send_raw"), pytest.raises(OSError):
            bot.listen()
        assert bot.running is False

    def test_the_bot_pings_the_server_itself_after_a_silence_and_only_then(self, bot):
        """Issue #67: the server pings only a connection that is idle both ways, so a bot that keeps sending goal
        lines is never pinged. After KEEPALIVE_PING_SECONDS of silence it sends its own PING."""
        clock = self._Clock()
        self._silent_server(bot, clock)
        bot.running = True
        with patch("irc_bot.time.monotonic", clock), patch.object(bot, "send_raw") as send:
            bot.listen()

        pings = [c.args[0] for c in send.call_args_list]
        assert pings and all(p == f"PING :{bot.nickname}" for p in pings)
        assert len(pings) == 3  # at ~180, ~360 and ~540 s of silence, then the 600 s timeout
        assert bot.running is False

    def test_a_server_that_answers_our_ping_is_never_timed_out_however_quiet_the_channels(self, bot, capsys):
        """The 2026-10-29 case: no PING from the server and no chat for 10 minutes while the bot itself was busy
        announcing. A live server answers the bot's PING, so the connection is heard from every few minutes."""
        clock = self._Clock()
        last_ping_at = []

        def answers(now):
            return b":irc.example.net PONG irc.example.net :KukistiBot\r\n" if last_ping_at and now - last_ping_at[-1] < 31 else None

        self._silent_server(bot, clock, answers=answers, max_calls=400)
        bot.running = True

        def send(message):
            if message.startswith("PING"):
                last_ping_at.append(clock.now)

        def stop_after_two_hours(*a):
            if clock.now - 1000.0 > 7200:
                bot.running = False

        original = bot.sock.recv.side_effect

        def recv(bufsize):
            stop_after_two_hours()
            return original(bufsize)

        bot.sock.recv.side_effect = recv
        with patch("irc_bot.time.monotonic", clock), patch.object(bot, "send_raw", side_effect=send):
            bot.listen()

        assert clock.now - 1000.0 > 7200  # ran for the two hours of fake time
        assert "DISCONNECTED" not in capsys.readouterr().out
        assert len(last_ping_at) >= 30  # about one PING every 3 minutes

    def test_any_data_resets_the_silence(self, bot, capsys):
        clock = self._Clock()
        chatter = {"until": 5}

        def answers(now):
            chatter["until"] -= 1
            return b":someone!u@h PRIVMSG #other :hello\r\n" if chatter["until"] > 0 else None

        self._silent_server(bot, clock, answers=answers)
        bot.running = True
        with patch("irc_bot.time.monotonic", clock), patch.object(bot, "send_raw"):
            bot.listen()

        assert bot.running is False
        # the 600 s are counted from the last line heard (4 recv() calls in), not from the start of the loop
        assert clock.now - 1000.0 >= 4 * 30 + bot.READ_TIMEOUT_SECONDS

    @staticmethod
    def _run_listener(b):
        listener = threading.Thread(target=b.listen, daemon=True)
        listener.start()
        return listener

    def _fast_bot(self, near):
        b = IrcBot()
        b.sock = near
        b.READ_TIMEOUT_SECONDS, b.KEEPALIVE_PING_SECONDS, b.SOCKET_POLL_SECONDS = 0.6, 0.2, 0.05
        near.settimeout(b.SOCKET_POLL_SECONDS)
        b.running = True
        return b

    def test_a_real_silent_socket_ends_the_loop(self, capsys):
        """On a real socket: the far end stays open and says nothing, not even to the bot's PING (a silent network
        drop), so only the timeout can end the loop - not EOF, not a reset. The far end sees the bot's PINGs."""
        near, far = socket.socketpair()
        try:
            b = self._fast_bot(near)
            listener = self._run_listener(b)
            # On a thread with a deadline: a regression that keeps the loop going must fail this test, not hang the suite.
            listener.join(timeout=5)
            alive = listener.is_alive()
            b.running = False  # lets a still-running loop end
            assert not alive, "listen() did not end after the read timeout"
            assert "DISCONNECTED: nothing from the server for 0.6 s" in capsys.readouterr().out
            far.settimeout(1)
            assert b"PING :KukistiBot" in far.recv(4096)
        finally:
            near.close()
            far.close()

    def test_a_real_server_that_answers_our_pings_keeps_the_connection(self, capsys):
        """The far end says nothing on its own (quiet channels, no server PING) but answers the bot's PING with a
        PONG, the way a live server does: the connection must outlast the read timeout several times over."""
        near, far = socket.socketpair()
        stop = threading.Event()

        def server():
            far.settimeout(0.05)
            while not stop.is_set():
                try:
                    data = far.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    return
                if not data:
                    return
                if b"PING" in data:
                    far.sendall(b":irc.example.net PONG irc.example.net :KukistiBot\r\n")

        threading.Thread(target=server, daemon=True).start()
        try:
            b = self._fast_bot(near)
            listener = self._run_listener(b)
            time.sleep(2.0)  # more than three read timeouts
            still_running = b.running and listener.is_alive()
            b.running = False
            stop.set()
            assert still_running, "a live server that answers PING was taken as dead"
            assert "DISCONNECTED" not in capsys.readouterr().out
        finally:
            stop.set()
            near.close()
            far.close()

    def test_healthy_recv_does_not_log_disconnected(self, bot, capsys):
        # A single healthy cycle must not print anything implying a
        # disconnect - "DISCONNECTED" is reserved for the two real ways
        # the loop actually ends.
        call_count = 0

        def recv_then_stop(bufsize):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return b":irc.example.net PING :abc\r\n"
            bot.running = False
            return b""

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop

        bot.listen()

        captured = capsys.readouterr()
        assert "DISCONNECTED: error" not in captured.out


class TestListenDispatch:
    """Regression coverage for dispatching on the parsed command (parts[1]
    of a ":prefix COMMAND ..." line) rather than a substring match against
    the whole line - the previous "001" in line / "PRIVMSG" in line checks
    would misfire on ordinary chat text containing those words."""

    def _stop_after_one_line(self, bot, line_bytes):
        call_count = 0

        def recv_then_stop(bufsize):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return line_bytes
            bot.running = False
            return b""

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop

    def test_welcome_reply_triggers_join(self, bot):
        self._stop_after_one_line(bot, b":irc.example.net 001 KukistiBot :Welcome\r\n")
        with patch.object(bot, "join_channels") as mock_join:
            bot.listen()
        mock_join.assert_called_once()

    def test_chat_message_containing_001_does_not_trigger_join(self, bot):
        # Regression test: a real report of chat text containing "001"
        # (e.g. "order 001 arrived") getting misdispatched as the server's
        # welcome reply because of a substring match on " 001 ".
        line = b":alice!a@host PRIVMSG #chan :order 001 arrived\r\n"
        self._stop_after_one_line(bot, line)
        with patch.object(bot, "join_channels") as mock_join, \
             patch.object(bot, "process_message") as mock_process:
            bot.listen()
        mock_join.assert_not_called()
        mock_process.assert_called_once()

    def test_ping_dispatches_to_pong(self, bot):
        line = b"PING :irc.example.net\r\n"
        self._stop_after_one_line(bot, line)
        with patch.object(bot, "pong") as mock_pong:
            bot.listen()
        mock_pong.assert_called_once_with("PING :irc.example.net")

    def test_privmsg_dispatches_to_process_message(self, bot):
        line = b":alice!a@host PRIVMSG #chan :hello\r\n"
        self._stop_after_one_line(bot, line)
        with patch.object(bot, "process_message") as mock_process:
            bot.listen()
        mock_process.assert_called_once_with(line.decode().strip())


class TestIncomingLinesInTheJournal:
    """Issue #31: the journal keeps the server's own answers, not what people say or where they are."""

    def _journal(self, bot, line, capsys):
        bot._log_incoming(line)
        return capsys.readouterr().out

    @pytest.mark.parametrize("line", [
        ":alice!a@host.example PRIVMSG #chan :hello there",
        ":alice!a@host.example NOTICE #chan :hello there",
        ":alice!a@host.example JOIN #chan",
        ":alice!a@host.example PART #chan :bye",
        ":alice!a@host.example QUIT :Ping timeout",
        ":alice!a@host.example NICK :alice_",
        ":alice!a@host.example KICK #chan bob :no",
        ":alice!a@host.example MODE #chan +o bob",
    ])
    def test_chat_and_who_is_where_are_not_journaled(self, bot, capsys, line):
        assert self._journal(bot, line, capsys) == ""

    @pytest.mark.parametrize("line", [
        ":irc.example.net 332 KukistiBot #chan :the topic of the channel",
        ":irc.example.net 333 KukistiBot #chan someone 1790000000",
        ":irc.example.net 353 KukistiBot = #chan :@alice bob +carol",
        ":irc.example.net 366 KukistiBot #chan :End of /NAMES list.",
        ":irc.example.net 375 KukistiBot :- irc.example.net Message of the Day -",
        ":irc.example.net 372 KukistiBot :- welcome to the network",
        ":irc.example.net 376 KukistiBot :End of /MOTD command.",
    ])
    def test_the_motd_nick_lists_and_topics_are_not_journaled(self, bot, capsys, line):
        """Issue #32: about 60 MOTD lines, every member's nick and the topic at every start."""
        assert self._journal(bot, line, capsys) == ""

    @pytest.mark.parametrize("line", [
        ":irc.example.net 001 KukistiBot :Welcome to the network",
        ":irc.example.net 005 KukistiBot TARGMAX=PRIVMSG:4 :are supported by this server",
        ":irc.example.net 451 KukistiBot :You have not registered",
        ":irc.example.net 404 KukistiBot #chan :Cannot send to channel",
        "PING :irc.example.net",
        "ERROR :Closing Link: host.example (Quit)",
        ":irc.example.net CAP * LS :multi-prefix",
    ])
    def test_the_servers_own_answers_are_journaled(self, bot, capsys, line):
        assert self._journal(bot, line, capsys) == f"< {line}\n"

    def test_chat_that_mentions_a_numeric_or_a_command_is_still_not_journaled(self, bot, capsys):
        assert self._journal(bot, ":alice!a@host.example PRIVMSG #chan :001 PING 404 ERROR", capsys) == ""

    def test_a_chat_line_is_dispatched_even_though_it_is_not_journaled(self, bot, capsys):
        line = b":alice!a@host.example PRIVMSG #chan :hello\r\n"
        calls = {"n": 0}

        def recv_then_stop(bufsize):
            calls["n"] += 1
            if calls["n"] == 1:
                return line
            bot.running = False
            return b""

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop
        with patch.object(bot, "process_message") as mock_process:
            bot.listen()
        mock_process.assert_called_once()
        assert "hello" not in capsys.readouterr().out

    def test_the_lines_the_bot_sends_are_still_journaled(self, bot, capsys):
        bot.send_raw("PRIVMSG #chan :GOAL: A 1-0 B")
        assert "> PRIVMSG #chan :GOAL: A 1-0 B" in capsys.readouterr().out

    def test_a_sent_line_is_journaled_in_one_write(self, bot, monkeypatch):
        # Two writes (text, then newline) let another thread's line land in between and glue two
        # sent lines into one journal line.
        writes = []
        monkeypatch.setattr(sys.stdout, "write", writes.append)
        bot.send_raw("PRIVMSG #chan :GOAL: A 1-0 B")
        assert writes == ["> PRIVMSG #chan :GOAL: A 1-0 B\n"]


class TestListenBuffering:
    """Regression coverage for lines split across two recv() calls (e.g.
    at the 2048-byte boundary) - a naive per-call split("\n") would
    process each half as its own broken line."""

    def test_line_split_across_two_recv_calls_is_reassembled(self, bot):
        first_half, second_half = b":alice!a@host PRIVMSG #ch", b"an :hello\r\n"
        call_count = 0

        def recv_then_stop(bufsize):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return first_half
            if call_count == 2:
                return second_half
            bot.running = False
            return b""

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop

        with patch.object(bot, "process_message") as mock_process:
            bot.listen()

        mock_process.assert_called_once_with(":alice!a@host PRIVMSG #chan :hello")

    def test_a_character_split_across_two_recv_calls_is_kept(self, bot):
        """Issue #87: a read that ends inside an ä must not lose it."""
        line = ":alice!a@host PRIVMSG #chan :!liiga next Kärpät\r\n".encode()
        cut = line.index("ä".encode()) + 1
        reads = iter([line[:cut], line[cut:]])

        def recv_then_stop(bufsize):
            chunk = next(reads, None)
            if chunk is None:
                bot.running = False
                return b""
            return chunk

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop

        with patch.object(bot, "process_message") as mock_process:
            bot.listen()

        mock_process.assert_called_once_with(":alice!a@host PRIVMSG #chan :!liiga next Kärpät")

    def test_bytes_that_are_not_utf8_are_dropped_and_the_line_kept(self, bot):
        reads = iter([b":alice!a@host PRIVMSG #chan :K\xe4rp\xe4t\r\n"])

        def recv_then_stop(bufsize):
            chunk = next(reads, None)
            if chunk is None:
                bot.running = False
                return b""
            return chunk

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop

        with patch.object(bot, "process_message") as mock_process:
            bot.listen()

        mock_process.assert_called_once_with(":alice!a@host PRIVMSG #chan :Krpt")

    def test_multiple_complete_lines_in_one_recv_are_all_processed(self, bot):
        chunk = b":a!a@h PRIVMSG #c :one\r\n:a!a@h PRIVMSG #c :two\r\n"
        call_count = 0

        def recv_then_stop(bufsize):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return chunk
            bot.running = False
            return b""

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop

        with patch.object(bot, "process_message") as mock_process:
            bot.listen()

        assert mock_process.call_count == 2


class TestConnect:
    def test_prints_a_startup_banner_with_the_pid(self, bot, capsys):
        bot.sock.connect.side_effect = OSError("unreachable")  # short-circuits before the blocking loop

        with patch("irc_bot.socket.socket", return_value=bot.sock):
            bot.connect()

        captured = capsys.readouterr()
        assert f"BOT STARTED pid={os.getpid()}" in captured.out

    def test_successful_connect_logs_connected(self, bot, capsys):
        # Patch time.sleep so the "while self.running" loop can't block
        # the test - its first sleep() call flips running off, same as a
        # real shutdown would, so the loop never actually spins.
        with patch("irc_bot.socket.socket", return_value=bot.sock), \
             patch("irc_bot.time.sleep", side_effect=lambda _: setattr(bot, "running", False)), \
             patch("irc_bot.threading.Thread"):
            bot.connect()

        captured = capsys.readouterr()
        assert f"CONNECTED: {bot.server}:{bot.port} as {bot.nickname}" in captured.out

    def test_the_socket_gets_a_connect_timeout_and_then_the_read_timeout(self, bot):
        """Issue #52: a hung connect must not block for ever either; once connected, recv() wakes up regularly."""
        with patch("irc_bot.socket.socket", return_value=bot.sock), \
             patch("irc_bot.time.sleep", side_effect=lambda _: setattr(bot, "running", False)), \
             patch("irc_bot.threading.Thread"), \
             patch.object(bot, "send_raw"):
            bot.connect()

        timeouts = [c.args[0] for c in bot.sock.settimeout.call_args_list]
        assert timeouts == [bot.CONNECT_TIMEOUT_SECONDS, bot.SOCKET_POLL_SECONDS]
        order = [c[0] for c in bot.sock.method_calls if c[0] in ("settimeout", "connect")]
        assert order == ["settimeout", "connect", "settimeout"]

    def test_connect_registers_but_does_not_join_the_channels_itself(self, bot):
        """Issue #32: a JOIN sent on a timer, before registration is complete, is refused with 451; the
        channels are joined when the welcome (001) arrives."""
        with patch("irc_bot.socket.socket", return_value=bot.sock), \
             patch("irc_bot.time.sleep", side_effect=lambda _: setattr(bot, "running", False)), \
             patch("irc_bot.threading.Thread"), \
             patch.object(bot, "join_channels") as mock_join, \
             patch.object(bot, "send_raw") as mock_send:
            bot.connect()

        mock_join.assert_not_called()
        assert [c.args[0].split()[0] for c in mock_send.call_args_list] == ["NICK", "USER"]

    def test_failed_connect_logs_connect_failed_with_traceback(self, bot, capsys):
        bot.sock.connect.side_effect = OSError("unreachable")

        with patch("irc_bot.socket.socket", return_value=bot.sock):
            bot.connect()

        captured = capsys.readouterr()
        assert "CONNECT FAILED: unreachable" in captured.out
        assert "Traceback" in captured.err

    def test_connect_creates_the_socket_lazily_not_at_construction(self):
        # Regression test: IrcBot() used to open a real socket in
        # __init__, so simply instantiating a bot (e.g. in any test)
        # created a live OS socket that was never connected or closed
        # unless the test happened to overwrite/close it. The socket
        # should only come into existence once connect() actually needs
        # one.
        b = IrcBot()
        assert b.sock is None

        with patch("irc_bot.socket.socket") as mock_socket_cls:
            mock_socket_cls.return_value.connect.side_effect = OSError("unreachable")
            b.connect()

        mock_socket_cls.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
        assert b.sock is mock_socket_cls.return_value


class TestJoinChannels:
    def test_joins_every_configured_channel_in_order_with_a_pause_between(self, bot):
        bot.channels = ["#a", "#b", "#c"]
        with patch("irc_bot.time.sleep") as mock_sleep, patch.object(bot, "send_raw") as mock_send:
            bot.join_channels()
        assert [c.args[0] for c in mock_send.call_args_list] == ["JOIN #a", "JOIN #b", "JOIN #c"]
        assert mock_sleep.call_count == 3


class TestStop:
    def test_logs_disconnected_for_a_requested_shutdown(self, bot, capsys):
        bot.stop()

        captured = capsys.readouterr()
        assert "DISCONNECTED: stop() called" in captured.out


class TestRefusedSend:
    """QuakeNet answers a refused message with "404 <nick> <channel> :Cannot
    send to channel" and names no message - seen live when #nhl.fi had mode
    +c and every GOAL:/FINAL: line (bold/colour codes) was silently dropped
    while plain replies went through. The log line has to make that
    diagnosable without guesswork."""

    LINE = ":atw.hu.quakenet.org 404 KukistiBot #nhl.fi :Cannot send to channel"

    def test_refusal_after_a_formatted_message_points_at_mode_plus_c(self, bot, capsys):
        bot.send_message("#nhl.fi", "\x02\x0303GOAL:\x0f Toronto 1-0 Montreal")
        capsys.readouterr()

        bot._report_refused_send(self.LINE)

        out = capsys.readouterr().out
        assert out.startswith("SEND REFUSED:")
        assert "#nhl.fi" in out
        assert "bold/colour codes" in out and "+c" in out
        assert "/mode #nhl.fi" in out

    def test_refusal_after_a_plain_message_says_it_is_not_a_plus_c_problem(self, bot, capsys):
        bot.send_message("#nhl.fi", "Tracking 5 NHL game(s) today")
        capsys.readouterr()

        bot._report_refused_send(self.LINE)

        out = capsys.readouterr().out
        assert "not a +c problem" in out
        assert "moderated (+m)" in out and "kicked or banned" in out

    def test_refusal_with_no_message_on_record_still_names_the_channel(self, bot, capsys):
        bot._report_refused_send(self.LINE)
        out = capsys.readouterr().out
        assert "SEND REFUSED:" in out and "#nhl.fi" in out and "no message of ours" in out

    def test_last_message_is_tracked_per_channel(self, bot, capsys):
        bot.send_message("#nhl.fi", "\x02formatted\x0f")
        bot.send_message("#pesis.fi", "plain")
        capsys.readouterr()

        bot._report_refused_send(self.LINE)  # refusal is for #nhl.fi, not the later #pesis.fi send

        assert "bold/colour codes" in capsys.readouterr().out

    def test_malformed_404_does_not_crash(self, bot, capsys):
        bot._report_refused_send(":server 404")
        assert "SEND REFUSED:" in capsys.readouterr().out

    def test_log_line_is_plain_printable_ascii(self, bot, capsys):
        # journalctl shows an entry containing control characters as
        # "[N B blob data]" (unless given -a), which is exactly how the
        # refused GOAL: lines went unseen - this line must never share
        # that fate, however formatted the refused message was.
        bot.send_message("#nhl.fi", "\x02\x0303GOAL:\x0f x")
        capsys.readouterr()

        bot._report_refused_send(self.LINE)

        out = capsys.readouterr().out.rstrip("\n")
        assert all(32 <= ord(ch) < 127 for ch in out)

    def test_listen_dispatches_a_404_to_the_report(self, bot, capsys):
        call_count = 0

        def recv_then_stop(bufsize):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return (self.LINE + "\r\n").encode()
            bot.running = False
            return b""

        bot.running = True
        bot.sock.recv.side_effect = recv_then_stop
        bot.send_message("#nhl.fi", "\x02x\x0f")
        capsys.readouterr()

        bot.listen()

        assert "SEND REFUSED:" in capsys.readouterr().out

    def test_send_message_still_sends_the_same_line(self, bot):
        bot.send_message("#chan", "hello\nworld")
        bot.sock.sendall.assert_called_once_with(b"PRIVMSG #chan :hello world\r\n")


class TestAutoStarter:
    def test_the_welcome_starts_it_once_with_the_joined_channels(self, bot):
        bot.channels = ["#smliiga", "#nhl.fi"]
        with patch.object(bot, "join_channels"), patch("irc_bot.AutoStarter") as starter:
            TestListenDispatch()._stop_after_one_line(bot, b":irc.example.net 001 KukistiBot :Welcome\r\n")
            bot.listen()
            TestListenDispatch()._stop_after_one_line(bot, b":irc.example.net 001 KukistiBot :Welcome\r\n")
            bot.listen()

        starter.assert_called_once_with(bot, bot.command_handler.auto_start_targets(["#smliiga", "#nhl.fi"]))
        starter.return_value.start.assert_called_once()

    def test_not_before_the_welcome(self, bot):
        with patch("irc_bot.AutoStarter") as starter:
            TestListenDispatch()._stop_after_one_line(bot, b":alice!a@host PRIVMSG #chan :hello\r\n")
            bot.listen()
        starter.assert_not_called()


class TestChannelStateAndTopic:
    def test_listen_keeps_track_of_op_and_topic(self, bot):
        lines = (
            b":KukistiBot!~b@h JOIN #nakkimuusi\r\n"
            b":irc.example.net 332 KukistiBot #nakkimuusi :Tervetuloa\r\n"
            b":irc.example.net 353 KukistiBot = #nakkimuusi :@KukistiBot other\r\n"
        )
        TestListenDispatch()._stop_after_one_line(bot, lines)
        bot.listen()
        assert bot.channel_state.is_op("#nakkimuusi") is True
        assert bot.channel_state.topic("#nakkimuusi") == "Tervetuloa"

    def test_set_topic_sends_a_cleaned_topic_line(self, bot):
        bot.set_topic("#chan", "Luukku 1: x\r\nQUIT :bye\x01")
        bot.sock.sendall.assert_called_once_with(b"TOPIC #chan :Luukku 1: x  QUIT :bye\r\n")


class TestJoulukalenteriPosterStart:
    def test_started_once_in_the_channels_that_have_the_command(self, bot):
        bot.channels = ["#nakkimuusi", "#smliiga"]
        with patch("irc_bot.JoulukalenteriPoster") as poster_class:
            bot._start_joulukalenteri_poster()
            bot._start_joulukalenteri_poster()
        poster_class.assert_called_once()
        assert poster_class.call_args.args[2] == ["#nakkimuusi"]
        poster_class.return_value.start.assert_called_once()

    def test_not_started_where_no_channel_has_it(self, bot):
        bot.channels = ["#smliiga"]
        with patch("irc_bot.JoulukalenteriPoster") as poster_class:
            bot._start_joulukalenteri_poster()
        poster_class.assert_not_called()

    def test_the_welcome_starts_it(self, bot):
        TestListenDispatch()._stop_after_one_line(bot, b":irc.example.net 001 KukistiBot :Welcome\r\n")
        with patch.object(bot, "join_channels"), patch.object(bot, "_start_joulukalenteri_poster") as start, \
                patch.object(bot, "_start_checkins_poster") as start_checkins:
            bot.listen()
        start.assert_called_once()
        start_checkins.assert_called_once()


class TestCheckinsPosterStart:
    def test_started_once_in_the_channels_that_have_the_command(self, bot):
        bot.channels = ["#nakkimuusi", "#smliiga"]
        with patch("irc_bot.CheckinsPoster") as poster_class:
            bot._start_checkins_poster()
            bot._start_checkins_poster()
        poster_class.assert_called_once_with(bot, ["#nakkimuusi"])
        poster_class.return_value.start.assert_called_once()

    def test_not_started_where_no_channel_has_it(self, bot):
        bot.channels = ["#smliiga"]
        with patch("irc_bot.CheckinsPoster") as poster_class:
            bot._start_checkins_poster()
        poster_class.assert_not_called()

    def test_signups_of_channels_without_the_command_are_dropped(self, bot, capsys):
        import checkins
        checkins.add_follow("#nakkimuusi", "matti", "olutmies", 7)
        checkins.add_follow("#smliiga", "pekka", "viinimies", 8)
        bot.channels = ["#nakkimuusi", "#smliiga"]
        with patch("irc_bot.CheckinsPoster"):
            bot._start_checkins_poster()
        assert [row[0] for row in checkins.follows()] == ["#nakkimuusi"]
        assert "Check-ins: 1 signups dropped, their channels no longer have !checkins" in capsys.readouterr().out

    def test_a_debug_run_keeps_the_real_channels_signups(self, bot):
        # --debug joins only the debug channel, which hasn't !checkins; channels.toml's own list decides.
        import checkins
        checkins.add_follow("#nakkimuusi", "matti", "olutmies", 7)
        bot.channels = ["#bottest123"]
        with patch("irc_bot.CheckinsPoster") as poster_class:
            bot._start_checkins_poster()
        poster_class.assert_not_called()
        assert [row[0] for row in checkins.follows()] == ["#nakkimuusi"]
