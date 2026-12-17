import traceback
import channel_config as channel_config_module
from electricity import ElectricityCommand
from weather import WeatherCommand
from stock import StockCommand
from crypto import CryptoCommand
from aijamatto import AijaMattoCommand
from time_command import TimeCommand
from f1_command import F1Command
from darts_command import DartsCommand
from help_command import HelpCommand
from liiga_command import LiigaCommand
from distance_command import DistanceCommand
from imdb_command import ImdbCommand
from beer_command import BeerCommand, BreweryCommand, TrendingCommand
from checkins import CheckinsCommand
from nhl_command import NHLCommand
from pesis_command import SuperpesisCommand, YkkospesisCommand
from joulukalenteri import JoulukalenteriCommand
from penalty_stats import JaahytCommand

class CommandHandler:
    """Handles IRC bot commands and delegates them to specific classes.

    See base_command.py for the interface every command class here
    implements (ALIASES/ALLOW_ARGS/CHANNEL_ONLY, execute()'s signature, the
    optional needs_irc_context attribute) - dispatch below is still
    plain duck-typing (attribute access, not isinstance()), just built
    once from each class's own declared ALIASES instead of a
    hand-maintained dict of instance -> config here.
    """

    # Every command class the bot knows about - the only place that has
    # to change to register a new one; everything else (alias lookup,
    # ALLOW_ARGS enforcement, its line in !help) is driven by
    # each class's own BaseCommand attributes. (HelpCommand is the one
    # exception: it needs the finished handler, so __init__ registers it.)
    COMMAND_CLASSES = [
        ElectricityCommand,
        WeatherCommand,
        StockCommand,
        CryptoCommand,
        AijaMattoCommand,
        TimeCommand,
        F1Command,
        DartsCommand,
        LiigaCommand,
        DistanceCommand,
        ImdbCommand,
        BeerCommand,
        BreweryCommand,
        TrendingCommand,
        CheckinsCommand,
        NHLCommand,
        SuperpesisCommand,
        YkkospesisCommand,
        JoulukalenteriCommand,
        JaahytCommand,
    ]

    def __init__(self, channel_config=None):
        self.commands_by_alias = {}
        self._commands = []  # each command once (its aliases share one instance)
        for command_class in self.COMMAND_CLASSES:
            instance = command_class()
            self._commands.append(instance)
            for alias in instance.ALIASES:
                self.commands_by_alias[alias] = instance

        help_command = HelpCommand(self)
        for alias in help_command.ALIASES:
            self.commands_by_alias[alias] = help_command

        # Which commands work in which channel: channels.toml, checked here so a mistake in it
        # stops the bot at startup instead of leaving a command quietly on or off somewhere.
        self.channel_config = channel_config or channel_config_module.load(self._commands)

    def is_allowed(self, command, channel) -> bool:
        """The one place that decides whether `command` may run in
        `channel`, used by both handle_command() and help_text() so !help
        can never list something dispatch would ignore (or the reverse)."""
        return self.channel_config.allows(command.ALIASES[0], channel)

    def auto_start_targets(self, channels):
        """[(tracker, [channel, ...])]: each tracker that starts by itself, with the channels among
        `channels` where it is allowed."""
        targets = []
        for command in self._commands:
            if getattr(command, "AUTO_START", False):
                allowed = self.allowed_channels(command, channels)
                if allowed:
                    targets.append((command, allowed))
        return targets

    def allowed_channels(self, command, channels):
        """The channels among `channels` where `command` may run."""
        return [channel for channel in channels if self.is_allowed(command, channel)]

    def url_titles_allowed(self, channel) -> bool:
        return self.channel_config.link_titles(channel)

    def link_penalties_allowed(self, channel) -> bool:
        return self.channel_config.link_penalties(channel)

    def link_reposts_allowed(self, channel) -> bool:
        return self.channel_config.link_reposts(channel)

    def help_text(self, channel) -> str:
        """One line listing every command usable in `channel` (same
        is_allowed() rule handle_command() enforces), in COMMAND_CLASSES
        order."""
        entries = [
            command.HELP for command in self._commands
            if command.HELP and self.is_allowed(command, channel)
        ]
        return "Commands: " + " | ".join(entries)

    def handle_command(self, irc_bot, nick, channel, message):
        """Parses and executes commands from IRC messages, handling aliases and argument restrictions."""
        try:
            parts = message.split(" ", 1)  # Split command and arguments
            command = parts[0].lower()
            args = parts[1] if len(parts) > 1 else ""

            main_command = self.commands_by_alias.get(command)
            if main_command is None:
                print(f"Unknown command: {command}")  # Debugging
                return

            # channels.toml decides which commands work in which channel.
            if not self.is_allowed(main_command, channel):
                print(f"Command {command} is not allowed in channel {channel}. Ignoring.")
                return  # Ignore command

            if not main_command.ALLOW_ARGS and args:
                # Replying (rather than silently dropping) so "!f1 2026"
                # doesn't look like a broken bot.
                print(f"Command {command} does not allow arguments. Replying with usage.")
                irc_bot.send_message(channel, f"Usage: {command} (takes no arguments)")
                return

            context = {}
            if getattr(main_command, "needs_irc_context", False) is True:
                context.update(irc_bot=irc_bot, channel=channel)
            if getattr(main_command, "needs_nick", False) is True:
                context.update(channel=channel, nick=nick)
            response = main_command.execute(args, **context)

            if response:
                irc_bot.send_message(channel, response)  # Send response to IRC
        except Exception as e:
            # The command's name only: its arguments are what a user typed (a title, a place, ...) and
            # stay out of the journal. `message` is not assumed to be text; the name is rebuilt here.
            name = str(message).split(" ", 1)[0].lower()
            print(f"Error handling command {name}: {e}")
            traceback.print_exc()
