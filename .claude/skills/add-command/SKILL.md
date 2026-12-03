---
name: add-command
description: Add a new bot command (a `!something` that users type) - the one registration point, the `HELP` string, the bare `Usage:` reply, tests, and the README commands table that a test checks against the code and channels.toml. Use when adding or renaming a command, or when Heikki types /add-command.
---

# Adding a command

1. Subclass `BaseCommand` (or `LiveTrackerCommand`) and add it to `COMMAND_CLASSES` in
   `src/command_handler.py`. That is the only registration step. The exception is `HelpCommand`,
   which needs the finished handler and is registered in `CommandHandler.__init__`.
   `CommandHandler` dispatches on `ALIASES`, so a command without them can't be reached.
2. Set `HELP`, the usage string `!help` lists (e.g. `"!stock <ticker>"`). A test fails if it is
   missing.
3. If the command takes arguments, calling it bare must reply `Usage: ... (e.g., ...)`. A test
   enforces this.
4. Add tests, plus a row in the README commands table (and a paragraph if the behaviour isn't
   obvious). `tests/test_readme.py` checks that table and the README's Channels section against the
   code and `channels.toml`. A new channel goes in `channels.toml` and that table, and channel names
   appear nowhere else in the README.
5. A command that is `CHANNEL_ONLY` works nowhere until a channel in `channels.toml` adds it.
6. A command that sends user arguments to an outside service handles untrusted input: CLAUDE.md
   ("Methodology on every change") asks for a scoped security audit.
7. Before calling it done, try it against the live service as CLAUDE.md asks (a real call, as
   with `!stock`), not only the mocked tests.
