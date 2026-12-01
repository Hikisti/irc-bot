"""What the bot knows about each channel it is in: whether it has op (@) there, and the channel's topic. Built
from what the server sends (the names list on join, MODE, TOPIC, KICK), so anything that wants to change a
topic can first check that the bot may. Channel names are case-insensitive on IRC."""

# The channel modes that take an argument (QuakeNet's CHANMODES=b,k,l,... and PREFIX=(ov)): b, k, o and v
# always, l only when it is set. Without this, "+lo 50 KukistiBot" would read 50 as the nick being opped.
MODES_WITH_ARGUMENT = frozenset("bkov")
MODES_WITH_ARGUMENT_WHEN_SET = frozenset("l")
NICK_PREFIXES = "@+%&~"


def mode_changes(modes, arguments):
    """[(added, mode, argument or None)] for a MODE line's mode string and its arguments."""
    changes = []
    arguments = list(arguments)
    added = True
    for mode in modes:
        if mode in "+-":
            added = mode == "+"
            continue
        takes_argument = mode in MODES_WITH_ARGUMENT or (added and mode in MODES_WITH_ARGUMENT_WHEN_SET)
        argument = arguments.pop(0) if takes_argument and arguments else None
        changes.append((added, mode, argument))
    return changes


class ChannelState:
    def __init__(self):
        self._op = {}  # channel (lower case) -> whether the bot has @ there
        self._topic = {}  # channel (lower case) -> topic text, "" for none; missing until the server has said

    def is_op(self, channel) -> bool:
        return self._op.get(channel.lower(), False)

    def topic(self, channel):
        """The channel's topic, "" when it has none, None when the server has not said yet."""
        return self._topic.get(channel.lower())

    def observe(self, line, own_nick):
        """Updates what is known from one line from the server. A line of any other kind is ignored."""
        prefix, _, rest = line.partition(" ") if line.startswith(":") else ("", "", line)
        text = None
        if " :" in rest:
            rest, _, text = rest.partition(" :")
        params = rest.split()
        if not params:
            return
        command, params = params[0].upper(), params[1:]
        sender = prefix[1:].split("!", 1)[0]
        same = own_nick.lower()

        if command == "JOIN" and sender.lower() == same:
            channel = params[0] if params else text
            if channel:
                self._forget(channel)
        elif command in ("PART", "KICK"):
            channel = params[0] if params else None
            leaving = sender if command == "PART" else (params[1] if len(params) > 1 else "")
            if channel and leaving.lower() == same:
                self._forget(channel)
        elif command == "353" and len(params) >= 3:  # names: "<me> <=|*|@> <channel> :@nick +nick nick"
            channel = params[2]
            for name in (text or "").split():
                if name.lstrip(NICK_PREFIXES).lower() == same:
                    self._op[channel.lower()] = "@" in name[: len(name) - len(name.lstrip(NICK_PREFIXES))]
        elif command == "MODE" and params and params[0][:1] in "#&":
            arguments = params[2:] + ([text] if text is not None else [])
            for added, mode, argument in mode_changes(params[1] if len(params) > 1 else "", arguments):
                if mode == "o" and argument and argument.lower() == same:
                    self._op[params[0].lower()] = added
        elif command == "332" and len(params) >= 2:  # topic on join: "<me> <channel> :topic"
            self._topic[params[1].lower()] = text or ""
        elif command == "331" and len(params) >= 2:  # no topic
            self._topic[params[1].lower()] = ""
        elif command == "TOPIC" and params:
            self._topic[params[0].lower()] = text or ""

    def _forget(self, channel):
        self._op.pop(channel.lower(), None)
        # A join with no topic gets no 332 at all, so "none" is the starting point, not "unknown".
        self._topic[channel.lower()] = ""
