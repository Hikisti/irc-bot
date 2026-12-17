import os
import re
import socket
import threading
import time
import sys
import traceback

from auto_start import AutoStarter
from checkins import CheckinsPoster, drop_signups_outside
from channel_state import ChannelState
from command_handler import CommandHandler
from joulukalenteri import STATE_FILE as JOULUKALENTERI_STATE_FILE
from joulukalenteri import JoulukalenteriPoster
import penalty_stats
import link_reposts
from link_penalty import LinkPenalties, reply as penalty_reply
from send_queue import PacedSender
from url_fetcher import URLFetcher

class IrcBot:
    # mIRC bold/colour/reset/reverse/italic/underline - what a +c channel refuses.
    FORMATTING_CODES = re.compile("[\x02\x03\x0f\x16\x1d\x1f]")

    # A connection that has gone silent is detected by what the bot hears, but the server only pings a connection
    # that is idle in *both* directions: a bot that keeps announcing goals sends often enough that no PING comes
    # for 10 minutes and more, and quiet channels send nothing either (2026-10-29: 11 games, a 10-minute silence
    # with no PING, and the first version of this timeout restarted a healthy bot in the middle of a slate, #67).
    # So the bot asks for a sign of life itself: after KEEPALIVE_PING_SECONDS without hearing anything it sends
    # a PING, which a live server answers at once. READ_TIMEOUT_SECONDS without hearing anything at all (not
    # even that answer) means the connection is dead: the bot exits and the service manager starts it again
    # (Restart=always). Without any of this a silent network drop left the bot deaf for good (#52).
    READ_TIMEOUT_SECONDS = 600
    KEEPALIVE_PING_SECONDS = 180
    SOCKET_POLL_SECONDS = 30  # how often listen() wakes up to check
    CONNECT_TIMEOUT_SECONDS = 30
    # A taken nick (433) before the welcome: the bot tries the nick with this many underscores added, one more
    # each time, then gives up. Without it the server never welcomes the bot and it joins nothing, while
    # looking connected (#86).
    MAX_NICK_SUFFIX = 3

    def __init__(self, server="irc.quakenet.org", port=6667, nickname="KukistiBot", channels=None):
        self.server = server
        self.port = port
        self.nickname = nickname
        self.running = False
        self.stop_requested = False
        self.registered = False
        self.sock = None
        self._sender = PacedSender(self._write_line)  # paces and serializes every socket write
        self._last_sent = {}  # channel -> last message sent to it, for _report_refused_send()
        self.command_handler = CommandHandler()  # Initialize command handler
        # channels.toml names both the production channels and the debug one, the default here.
        self.channels = channels if channels else [self.command_handler.channel_config.debug_channel]
        self.url_fetcher = URLFetcher(self)  # Initialize URL fetcher
        self.link_penalties = LinkPenalties()
        self.repost_notices = link_reposts.RepostNotices()
        self.auto_starter = None
        self.joulukalenteri_poster = None
        self.checkins_poster = None
        self.channel_state = ChannelState()  # op and topic in each channel, from what the server says

    def connect(self):
        """Connect to the IRC server and join the channel."""
        # A distinct, greppable marker with the PID - lets
        # `journalctl | grep "BOT STARTED"` show every start/restart at a
        # glance instead of having to correlate `systemctl status` output
        # with log timestamps by hand.
        print(f"==== BOT STARTED pid={os.getpid()} ====")
        print(f"Connecting to {self.server}:{self.port} as {self.nickname}...")
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(self.CONNECT_TIMEOUT_SECONDS)
            self.sock.connect((self.server, self.port))
            self.sock.settimeout(self.SOCKET_POLL_SECONDS)
            print(f"CONNECTED: {self.server}:{self.port} as {self.nickname}")
            self.send_raw(f"NICK {self.nickname}")
            self.send_raw(f"USER {self.nickname} 0 * :{self.nickname}")
            self.running = True

            # Start listening in a separate thread
            listener = threading.Thread(target=self.listen, daemon=True)
            listener.start()

            # The channels are joined when the server's welcome (001) arrives, see listen():
            # a JOIN sent earlier is refused with 451 until registration is complete.

            # Keep the bot running
            while self.running:
                time.sleep(1)
        except Exception as e:
            print(f"CONNECT FAILED: {e}")
            traceback.print_exc()

    def listen(self):
        """Listen for messages from the server."""
        buffer = b""
        last_heard = last_pinged = time.monotonic()
        while self.running:
            try:
                data = self.sock.recv(2048)
                last_heard = time.monotonic()
                if not data:
                    # "DISCONNECTED: ..." wording matches the exception
                    # branch below - a single, consistent, greppable
                    # prefix for every way the connection can end.
                    self.running = False
                    print("DISCONNECTED: server closed the connection (EOF)")
                    break

                # A single IRC line isn't guaranteed to arrive in one
                # recv() call - it can be split across the 2048-byte
                # boundary. Buffer across calls and only process complete
                # "\n"-terminated lines, keeping a trailing partial line
                # (if any) for the next recv() to complete. The buffer stays
                # bytes until a line is complete: a read can also end inside
                # a multibyte character (ä, ö), and decoding each read on its
                # own would drop that character.
                buffer += data
                *complete_lines, buffer = buffer.split(b"\n")

                for raw_line in complete_lines:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line:
                        continue
                    self._log_incoming(line)
                    self.channel_state.observe(line, self.nickname)

                    if line.startswith("PING"):
                        self.pong(line)
                        continue

                    # Every real server line is ":prefix COMMAND ...", so
                    # the actual command is parts[1] - matching a command
                    # name as a substring of the whole line (the previous
                    # approach) means chat text that happens to contain
                    # "001" or "PRIVMSG" gets misdispatched as if it were
                    # that server event.
                    parts = line.split(" ", 2)
                    command = parts[1] if line.startswith(":") and len(parts) > 1 else None

                    if command == "001":  # Server welcome message
                        self.registered = True
                        print("Server welcome message received. Joining channels...")
                        self.join_channels()  # Join multiple channels
                        self._start_auto_starter()
                        self._start_joulukalenteri_poster()
                        self._start_checkins_poster()
                    elif command == "433" and not self.registered:  # ERR_NICKNAMEINUSE
                        self._try_another_nick()
                    elif command == "PRIVMSG":
                        self.process_message(line)
                    elif command == "404":  # ERR_CANNOTSENDTOCHAN
                        self._report_refused_send(line)
            # Each ending clears running before it prints: a print to a broken journal raises, and the listener
            # would end with running still set, leaving a process that hears nothing, answers no PING and is
            # never restarted, because connect() waits on running.
            except socket.timeout:
                silent = time.monotonic() - last_heard
                if silent >= self.READ_TIMEOUT_SECONDS:
                    self.running = False
                    print(f"DISCONNECTED: nothing from the server for {self.READ_TIMEOUT_SECONDS} s")
                elif silent >= self.KEEPALIVE_PING_SECONDS and time.monotonic() - last_pinged >= self.KEEPALIVE_PING_SECONDS:
                    self.send_raw(f"PING :{self.nickname}")
                    last_pinged = time.monotonic()
            except Exception as e:
                # The catch-all here is the last line of defense against
                # anything not anticipated by more specific handling - a
                # traceback (not just str(e)) is what actually pinpoints
                # where this broke, same reasoning as the equivalent
                # catch-alls in liiga_command.py/pesis_command.py.
                self.running = False
                print(f"DISCONNECTED: error in listen loop: {e}")
                traceback.print_exc()

    # What the journal keeps of the lines the server sends: the server's own answers (numerics such as
    # 001 or the 404 that SEND REFUSED depends on, PING, ERROR, capability negotiation). Chat, joins,
    # parts, quits and nick changes carry what other people said and their addresses, and are not kept;
    # nor are the numerics that only repeat who is in a channel and what its topic is (nick lists,
    # topic and who set it) or the server's message of the day (about 60 lines at every start).
    LOGGED_INCOMING_COMMANDS = ("PING", "PONG", "ERROR", "CAP", "AUTHENTICATE")
    UNLOGGED_NUMERICS = ("332", "333", "353", "366", "372", "375", "376")

    def _log_incoming(self, line):
        parts = line.split(" ", 2)
        command = parts[1] if line.startswith(":") and len(parts) > 1 else parts[0]
        if command in self.UNLOGGED_NUMERICS:
            return
        if command.isdigit() or command.upper() in self.LOGGED_INCOMING_COMMANDS:
            print(f"< {line}")

    def pong(self, message):
        """Respond to PING messages from the server, with the token it sent (if any)."""
        server = message.partition(" ")[2].strip()
        print(f"Responding to PING from {server}")
        self.send_raw(f"PONG {server}".rstrip())

    def _try_another_nick(self):
        taken = self.nickname
        base = taken.rstrip("_")
        suffix = len(taken) - len(base) + 1
        if suffix > self.MAX_NICK_SUFFIX:
            print(f"NICK IN USE: {taken}, no more nicks to try; the server will not let the bot in")
            return
        self.nickname = base + "_" * suffix
        print(f"NICK IN USE: {taken}, trying {self.nickname}")
        self.send_raw(f"NICK {self.nickname}")

    def send_raw(self, message):
        """Send a raw command to the IRC server at once, ahead of any queued channel messages."""
        self._sender.send_now(message)

    # A CR or LF inside a line ends it early and starts another command; NUL ends it on some servers.
    # send_message() already turns them into spaces; dropping them here also covers send_raw() (#86).
    LINE_BREAKERS = re.compile("[\r\n\x00]")

    def _write_line(self, message):
        """The one place a line reaches the socket; the PacedSender calls it under its lock, so two lines
        never interleave on the wire, whichever thread (trackers, link titles, the listener) sent them."""
        message = self.LINE_BREAKERS.sub("", message)
        # One write, newline included: print() writes the text and the newline separately, and a
        # second thread's line landing between them glued two "> PRIVMSG" lines into one journal
        # line (seen with the two channels' GOAL: lines, which are sent from different threads).
        # Written when the line goes out, not when queued, so the journal's times are the channel's.
        # A journal that cannot be written must not stop the line itself; the sender's own error report
        # would go to the same broken stdout and raise again (#86).
        try:
            sys.stdout.write(f"> {message}\n")
        except (OSError, ValueError):
            pass
        # sendall() (rather than send()) guarantees the whole line goes out in one go.
        self.sock.sendall((message + "\r\n").encode("utf-8"))

    def join_channels(self):
        """Join multiple channels."""
        for channel in self.channels:
            print(f"Attempting to join {channel}...")
            self.send_raw(f"JOIN {channel}")
            time.sleep(1)  # Prevent flooding

    def _start_auto_starter(self):
        """Once the channels are joined, and once per process (the server welcomes the bot once)."""
        if self.auto_starter is None:
            self.auto_starter = AutoStarter(self, self.command_handler.auto_start_targets(self.channels))
            self.auto_starter.start()

    def _start_joulukalenteri_poster(self):
        """Like the auto starter: once per process, in the channels that have !joulukalenteri."""
        if self.joulukalenteri_poster is None:
            command = self.command_handler.commands_by_alias["!joulukalenteri"]
            channels = self.command_handler.allowed_channels(command, self.channels)
            if channels:
                self.joulukalenteri_poster = JoulukalenteriPoster(
                    self, command, channels, state_file=JOULUKALENTERI_STATE_FILE)
                self.joulukalenteri_poster.start()

    def _start_checkins_poster(self):
        """Like the auto starter: once per process, in the channels that have !checkins. First the signups of
        channels that no longer have it are dropped, judged by channels.toml's production channels, never by
        the joined ones: a --debug run joins only the debug channel and would otherwise drop them all."""
        if self.checkins_poster is None:
            command = self.command_handler.commands_by_alias["!checkins"]
            configured = self.command_handler.allowed_channels(command, self.command_handler.channel_config.channels)
            dropped = drop_signups_outside(configured)
            if dropped:
                print(f"Check-ins: {dropped} signups dropped, their channels no longer have !checkins")
            channels = self.command_handler.allowed_channels(command, self.channels)
            if channels:
                self.checkins_poster = CheckinsPoster(self, channels)
                self.checkins_poster.start()

    def _report_refused_send(self, line):
        """Logs, in plain ASCII, that the server refused a message to a
        channel ("404 Cannot send to channel"). Without this the only
        trace was the raw server line among thousands of others, and the
        refused GOAL: lines themselves were invisible in `journalctl`:
        it shows entries containing control characters (bold/colour
        codes) as "[N B blob data]" unless given -a, so a grep for the
        channel found nothing. The 404 names no message, so this says
        whether the last one we sent that channel had formatting codes,
        which is what tells a +c channel (blocks them) from a moderated
        (+m) or kicked/banned one."""
        parts = line.split()
        channel = parts[3] if len(parts) > 3 else "?"
        last = self._last_sent.get(channel)
        if last is None:
            hint = "no message of ours to it is on record - check '/mode %s'" % channel
        elif self.FORMATTING_CODES.search(last):
            hint = (
                "the last message we sent it had bold/colour codes, so most likely the "
                "channel has mode +c, which blocks them - check '/mode %s'" % channel
            )
        else:
            hint = (
                "the last message we sent it had no formatting codes, so this is not a +c "
                "problem - check whether the channel is moderated (+m) without voice for "
                "the bot, or whether the bot was kicked or banned"
            )
        print(f"SEND REFUSED: the server would not deliver a message to {channel} (404 Cannot send to channel); {hint}")

    # Control bytes no message of ours needs. Titles and API replies are text someone else chose: \x01 would
    # frame a CTCP request or /me action from the bot to the whole channel (#84), NUL and DEL have no place in
    # a line. The formatting codes the bot sends on purpose (FORMATTING_CODES) are kept.
    STRAY_CONTROLS = re.compile("[\x00\x01\x04-\x08\x0b\x0c\x0e\x10-\x15\x17-\x1c\x1e\x7f]")

    def _safe_text(self, text):
        safe_text = re.sub("[\r\n\t]", " ", text)  # line breaks and tabs become spaces
        safe_text = self.STRAY_CONTROLS.sub("", safe_text)
        # A feed's JSON can carry a lone surrogate (\udXXX), which cannot be sent as UTF-8; it becomes "?".
        return safe_text.encode("utf-8", "replace").decode("utf-8")

    def send_message(self, channel, message, max_wait=None):
        """Send a message to the specified IRC channel; if it has to queue, drop it after max_wait seconds."""
        safe_message = self._safe_text(message)
        self._last_sent[channel] = safe_message
        self._sender.send(f"PRIVMSG {channel} :{safe_message}", max_wait=max_wait)  # Prefix colon to prevent misinterpretation
        
    def set_topic(self, channel, topic):
        """Sets a channel's topic, through the same queue and cleaning as a message. The server refuses it
        (482) where the bot has no op."""
        self._sender.send(f"TOPIC {channel} :{self._safe_text(topic)}")

    def process_message(self, message):
        """Extracts sender, channel, and message, then processes commands."""
        parts = message.split(" ", 3)
        if len(parts) < 4:
            return
        prefix, command, channel, msg = parts
        nick = prefix.split("!")[0][1:]  # Extract nickname
        msg = msg[1:]  # Remove leading ':'
        
        if channel in self.channels:
            if msg.startswith("!"):  # Command handling
                self.command_handler.handle_command(self, nick, channel, msg)
                return
            # Before the title, which comes later from the fetcher's worker; and for every message, not only
            # those with a link: the tail of a link split over two lines usually holds none.
            if self.command_handler.link_penalties_allowed(channel):
                level = self.link_penalties.check(channel, nick, msg, len(message.encode("utf-8")))
                if level:
                    self.send_message(channel, penalty_reply(nick, level))
                    penalty_stats.record(channel, nick, level)
            if self.command_handler.link_reposts_allowed(channel):
                repost = self.repost_notices.check(channel, nick, msg)
                if repost:
                    self.send_message(channel, repost, max_wait=link_reposts.NOTICE_MAX_WAIT_SECONDS)
            if self.command_handler.url_titles_allowed(channel):  # Check for URLs in messages
                self.url_fetcher.submit(nick, channel, msg)
    
    def stop(self):
        """Stop the bot and close the connection."""
        print("DISCONNECTED: stop() called (requested shutdown)")
        self.stop_requested = True
        self.running = False
        self.send_raw("QUIT :Bot shutting down")
        self.sock.close()

def main(argv) -> int:
    debug_mode = "--debug" in argv  # Check if --debug argument is present

    if debug_mode:
        print("Running in debug mode: Joining only the default channel.")
        bot = IrcBot()  # No channels argument, so it joins channels.toml's debug channel
    else:
        bot = IrcBot()
        bot.channels = list(bot.command_handler.channel_config.channels)

    bot.connect()
    # connect() returns when the connection has ended. Anything but a requested stop is a failure, and says so
    # to the service manager instead of exiting as if all were well (#86).
    return 0 if bot.stop_requested else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
