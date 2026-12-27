"""Report on one game night from the bot's own journal. Read-only; standard library only.

Reads `journalctl -a` text (a file, or stdin) and prints, per channel and game, the GOAL / NO GOAL
/ FINAL lines the bot posted, how long after the last goal the FINAL came, whether the attendance
arrived, and the lines the bot journals about its own decisions (a repeated goal ignored, a goal
retracted, the attendance found late, the FINAL score source). It flags what looks wrong: a
duplicate GOAL line, a goal retracted and then announced again, a NO GOAL with no reason, a FINAL
whose score differs from the last goal, a FINAL that never got its attendance, a game with goals
and no FINAL, restarts and errors.

Only the bot's own lines are used (`> PRIVMSG ...` it sent, and its own prints). Incoming chat
(`< ...`) is ignored, and host names, process ids, nicks and addresses never reach the report;
free text that is printed is scrubbed of home paths, IPv4 addresses and user@host strings.

Usage:
    sudo journalctl -u <the bot's unit> -a --since "..." --until "..." | python3 tools/journal_report.py
    python3 tools/journal_report.py journal.txt [--year 2026]
Journal lines carry no year; --year (default: this year) is only used to order a night that spans
midnight. NHL and Liiga lines are covered; the Pesis trackers' lines are not.
"""
import re
import sys
from collections import defaultdict, deque
from datetime import datetime

LINE = re.compile(r"^(?P<mon>[A-Z][a-z]{2}) +(?P<day>\d{1,2}) (?P<time>\d\d:\d\d:\d\d) \S+ [^\s:\[]+(?:\[\d+\])?: (?P<msg>.*)$")
CONTROL = re.compile(r"\x03(?:\d{1,2}(?:,\d{1,2})?)?|[\x02\x0f\x1d\x1f\x16]")

_WHEN = r"(?: (?P<clock>\d{1,3}:\d{2}) (?P<period>\S+(?: \d+)?))?"
# A shootout goal carries the shootout tally instead of a clock and period: "... 2-2 Penguins SO 1-0 | ..."
_WHEN_GOAL = (r"(?: (?P<clock>\d{1,3}:\d{2}) (?P<period>\S+(?: \d+)?)"
              r"| SO (?P<so_h>\d+)-(?P<so_a>\d+))?")
GOAL = re.compile(r"^GOAL: (?P<home>.+?) (?P<h>\d+)-(?P<a>\d+) (?P<away>.+?)" + _WHEN_GOAL +
                  r" \| (?P<team>.+?) \u2014 (?P<rest>.+)$")
NOGOAL_OLD = re.compile(r"^NO GOAL: (?P<home>.+?) (?P<h>\d+)-(?P<a>\d+) (?P<away>.+?) \| the (?P<clock>\d{1,3}:\d{2}) "
                        r"(?P<period>\S+(?: \d+)?) goal by (?P<scorer>.+?) \((?P<team>[^()]+)\) was disallowed"
                        r"(?: \((?P<reason>[^()]+)\))?$")
NOGOAL_NEW = re.compile(r"^NO GOAL: (?P<home>.+?) (?P<h>\d+)-(?P<a>\d+) (?P<away>.+?)" + _WHEN +
                        r" \| (?P<scorer>.+?) \((?P<team>[^()]+)\) was disallowed(?: \((?P<reason>[^()]+)\))?$")
FINAL = re.compile(r"^FINAL: (?P<home>.+?) (?P<h>\d+)-(?P<a>\d+) (?P<away>.+?)(?: \((?P<ot>OT|SO)\))?"
                   r"(?: \| Yleis\u00f6\u00e4: (?P<att>\d+))?$")
RESULTS = re.compile(r"^NHL results (?P<label>\S+): (?P<body>.+)$")
RESULT_ENTRY = re.compile(r"\b[A-Z]{2,3} \d+-\d+ [A-Z]{2,3}(?: \((?:OT|SO)\))?(?: \((?P<att>\d+)\))?")
FINISHED = re.compile(r"^All of today's (?P<sport>\S+) games have finished")
BOARD = re.compile(r"^(?:Live|Final|Upcoming): ")  # a `!nhl now` reply
BOARD_STATUS = re.compile(r"(?:\d?(?:1st|2nd|3rd|OT)|SO)(?: (?:\d+:\d\d left|int\.|end))?|\bover\b|\[[A-Z?]+\]")
SUMMARY_FOLLOWS_SECONDS = 5  # the end-of-slate results list is followed at once by "all ... games have finished"

PRINTS = (  # the bot's own journal lines (not IRC traffic): kind, pattern
    ("retract", re.compile(r"^(?P<sport>NHL|Liiga): retracting goal (?P<label>.+?) by (?P<name>.+?) in (?P<channel>#\S+)$")),
    ("back", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) is back after (?P<n>\d+) missed poll\(s\), "
                        r"not announced again$")),
    ("listed_again", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) listed again as event .*, "
                                r"not announced again$")),
    ("renumbered", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<old>.*?)\) is now \((?P<new>.*?)\), "
                              r"not announced again$")),
    ("final_changed", re.compile(r"^NHL: game (?P<gid>\d+): the score changed between the first FINAL poll and the "
                                 r"confirming one: (?P<before>\S+) -> (?P<after>\S+)$")),
    ("taken_back", re.compile(r"^NHL: game (?P<gid>\d+): the feed took the game back from final after its FINAL line$")),
    ("reason_wait", re.compile(r"^NHL: game (?P<gid>\d+): goal (?P<label>.+?) by (?P<name>.+?) is gone, "
                               r"no reason in the feed yet, waiting up to (?P<n>\d+) more poll\(s\)$")),
    ("held_conflict", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) also listed as event .*, "
                                 r"not announcing it yet$")),
    ("twin_held", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event .* has the scorer, period and "
                             r"clock of goal \((?P<twin>.*?)\), which is still listed, not announcing it$")),
    ("twin_moved", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<old>.*?)\) is now \((?P<new>.*?)\) as event .*, "
                              r"same scorer, period and clock, not announced again$")),
    ("inserted_held", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\]) is listed before "
                                 r"a goal already known, holding it up to (?P<n>\d+) poll\(s\)$")),
    ("inserted_left", re.compile(r"^NHL: game (?P<gid>\d+): held goal event (?P<event>\d+) left the feed after "
                                 r"(?P<n>\d+) poll\(s\), never announced$")),
    ("inserted_announced", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\]) is still "
                                      r"listed after (?P<n>\d+) poll\(s\) on hold, announcing it$")),
    ("copy_held", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\]) has the scorer "
                             r"and period of goal \((?P<first>.*?)\), which is still listed, holding it up to "
                             r"(?P<n>\d+) poll\(s\)$")),
    ("copy_left", re.compile(r"^NHL: game (?P<gid>\d+): goal held as a possible copy, event (?P<event>\d+) left the feed "
                             r"after (?P<n>\d+) poll\(s\), never announced$")),
    ("copy_announced", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\]) is still "
                                  r"listed after (?P<n>\d+) poll\(s\) held as a possible copy, announcing it$")),
    ("returned_apart", re.compile(r"^NHL: game (?P<gid>\d+): event (?P<event>\d+) listed at \((?P<key>.*?)\) has the "
                                  r"scorer, period and clock of goal \((?P<other>.*?)\), not taking it into this "
                                  r"goal's record$")),
    ("replaced_after_move", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\]) replaces "
                                       r"goal (?P<label>.+?) by (?P<name>.+?), which moved to \((?P<moved>.*?)\) and left "
                                       r"the feed, not retracting it$")),
    ("replaced_nearby", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\]) replaces "
                                   r"goal (?P<label>.+?) by (?P<name>.+?), which left the feed, same team and period, "
                                   r"not retracting it$")),
    ("corrected", re.compile(r"^NHL: game (?P<gid>\d+): goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\]) replaces goal "
                             r"(?P<label>.+?) by (?P<name>.+?) at the same score, announcing the new entry: "
                             r"(?P<new_label>.+?) by (?P<new_name>.+)$")),
    ("scores_held", re.compile(r"^NHL: game (?P<gid>\d+): the feed's running scores disagree, holding goal "
                               r"\((?P<key>.*?)\) as event (?P<ids>\[.*?\]) up to (?P<n>\d+) poll\(s\)$")),
    ("scores_agree", re.compile(r"^NHL: game (?P<gid>\d+): the feed's running scores agree again after "
                                r"(?P<n>\d+) poll\(s\)$")),
    ("scores_announced", re.compile(r"^NHL: game (?P<gid>\d+): the feed's running scores still disagree after "
                                    r"(?P<n>\d+) poll\(s\), announcing goal \((?P<key>.*?)\) as event (?P<ids>\[.*?\])$")),
    ("guard", re.compile(r"^NHL: game (?P<gid>\d+): the feed shows no goal for (?P<n>\d+) announced one\(s\), "
                         r"not counting this poll as a miss$")),
    ("found", re.compile(r"^NHL: game (?P<gid>\d+): attendance (?P<att>\d+) found (?P<s>\d+) s after the FINAL line$")),
    ("implausible", re.compile(r"^NHL: game (?P<gid>\d+): attendance (?P<att>\d+) in the game report is above "
                               r"(?P<max>\d+), leaving it out$")),
    ("disagree", re.compile(r"^NHL: game (?P<gid>\d+): the play-by-play header says (?P<header>.+?) at FINAL, "
                            r"the score endpoint says (?P<endpoint>.+?); using the endpoint's$")),
    ("no_endpoint", re.compile(r"^NHL: game (?P<gid>\d+): no result from the score endpoint for the FINAL line, "
                               r"using the play-by-play header$")),
    ("from_plays", re.compile(r"^NHL: game (?P<gid>\d+): level at (?P<level>\d+-\d+) at FINAL, "
                              r"the plays say (?P<plays>\d+-\d+ \w+); using the plays'$")),
    ("mark_from_plays", re.compile(r"^NHL: game (?P<gid>\d+): FINAL without an overtime mark, "
                                   r"the plays say (?P<plays>\d+-\d+ \w+); using the plays' mark$")),
    ("held", re.compile(r"^NHL: game (?P<gid>\d+): FINAL held back, level at (?P<level>\d+-\d+) "
                        r"and the plays do not decide it$")),
    ("liiga_missing", re.compile(r"^Liiga: game (?P<gid>\d+): (?P<team>.+?): announced goals missing from the feed "
                                 r"(?P<before>\d+) -> (?P<after>\d+)$")),
    ("liiga_identity", re.compile(r"^Liiga: game (?P<gid>\d+): (?P<team>.+?): a goal's eventId (?P<what>changed|appeared), "
                                  r"still the same goal: (?P<change>.+?) \((?P<at>[^()]*)\)$")),
    ("queue_dropped", re.compile(r"^Send queue: dropped PRIVMSG (?P<channel>\S+) after (?P<s>\d+) s in the queue$")),
    ("start", re.compile(r"^==== BOT STARTED")),
    ("disconnect", re.compile(r"^(?:DISCONNECTED|CONNECT FAILED)")),
)
ERRORISH = re.compile(r"(?i)\b(?:error|failed|traceback|SEND REFUSED)\b")
FOUND_MATCH_SECONDS = 3  # a "found N s after the FINAL line" line belongs to the FINAL posted N s earlier, +-3 s
# The Liiga tracker retracted a goal on its 4th poll without it until #138 (2026-12-27), so a goal back on the
# 5th poll or later, 120 s after the first miss at the 30 s poll (less a little for timing), would have been
# retracted as disallowed then: such a return is what the longer wait is for.
LIIGA_OLD_WAIT_SECONDS = 110


def strip_irc(text):
    """The text of an IRC message without its bold / colour / reset codes."""
    return CONTROL.sub("", text)


def _clean(text):
    """strip_irc, plus the stray colour digits ('07FINAL:') left when a copy through a terminal lost the
    colour byte but kept its digits."""
    return re.sub(r"^\d{2}(?=(?:GOAL|NO GOAL|FINAL):)", "", strip_irc(text))


def scrub(text):
    """Free text made safe to paste: home paths, IPv4 addresses and user@host strings removed."""
    text = re.sub(r"/home/[^/\s]+", "/home/<user>", text)
    text = re.sub(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", "<ip>", text)
    return re.sub(r"[\w.~-]+@[\w.-]+", "<user@host>", text)


def parse_line(line, year):
    """One journal line as a dict (kind, ts, ...), or None for lines that are not the bot's own."""
    m = LINE.match(line.rstrip("\r\n"))
    if not m:
        return None
    ts = datetime.strptime(f"{year} {m['mon']} {m['day']} {m['time']}", "%Y %b %d %H:%M:%S")
    msg = m["msg"]
    if msg.startswith("< "):
        return None  # incoming traffic, chat included: never used
    if msg.startswith("> "):
        sent = re.match(r"> PRIVMSG (\S+) :(.*)$", msg, re.S)
        return _parse_sent(ts, sent[1], _clean(sent[2])) if sent else None
    for kind, pattern in PRINTS:
        found = pattern.match(msg)
        if found:
            return {"kind": kind, "ts": ts, **found.groupdict()}
    if ERRORISH.search(msg):
        return {"kind": "error", "ts": ts, "text": scrub(msg)[:200]}
    return None


def _parse_sent(ts, channel, text):
    base = {"ts": ts, "channel": channel}
    m = GOAL.match(text)
    if m:
        rest = m["rest"]
        shootout = m["so_h"] is not None
        return {**base, "kind": "goal", **_game(m), "clock": m["clock"], "period": "SO" if shootout else m["period"],
                "shootout": (int(m["so_h"]), int(m["so_a"])) if shootout else None,
                "team": m["team"], "scorer": re.split(r" \(", rest, maxsplit=1)[0], "assists": "(assists:" in rest,
                "tags": [t for t in re.findall(r"\(([^()]*)\)", rest) if not t.startswith("assists:")]}
    m = NOGOAL_OLD.match(text) or NOGOAL_NEW.match(text)
    if m:
        return {**base, "kind": "nogoal", **_game(m), "clock": m["clock"], "period": m["period"],
                "scorer": m["scorer"], "reason": m["reason"]}
    m = FINAL.match(text)
    if m:
        return {**base, "kind": "final", **_game(m), "ot": m["ot"], "att": int(m["att"]) if m["att"] else None}
    m = RESULTS.match(text)
    if m:
        entries = list(RESULT_ENTRY.finditer(m["body"]))
        return {**base, "kind": "results", "label": m["label"], "games": len(entries),
                "with_figure": sum(1 for e in entries if e["att"])}
    m = FINISHED.match(text)
    if m:
        return {**base, "kind": "finished", "sport": m["sport"]}
    if BOARD.match(text):
        return {**base, "kind": "board", "text": text[:300]}
    return None


def _game(m):
    return {"home": m["home"], "away": m["away"], "h": int(m["h"]), "a": int(m["a"])}


# Since this day each sent message is journalled in one write (2ec2b9f), so lines can no longer glue. After it
# "> PRIVMSG " inside a line is message text (a link title can spell it) and splitting on it would forge a sent line.
GLUE_FIXED = datetime(2026, 10, 12)


def _unglue(line, year):
    """The lines of one journal line that holds several sent messages. Two threads printing at once
    (the two channels' GOAL: lines) used to run together as "...> PRIVMSG #a :x> PRIVMSG #b :y"."""
    m = LINE.match(line)
    if not m or datetime.strptime(f"{year} {m['mon']} {m['day']}", "%Y %b %d") >= GLUE_FIXED:
        return [line]
    head, sep, tail = line.partition("> PRIVMSG ")
    if not sep or "> PRIVMSG " not in tail:
        return [line]
    return [head + sep + part for part in tail.split("> PRIVMSG ")]


def parse_journal(lines, year):
    entries = [e for line in lines for part in _unglue(line, year) if (e := parse_line(part, year))]
    return sorted(entries, key=lambda e: e["ts"])  # stable: lines of the same second keep their order


# ---- the report ------------------------------------------------------------------------------

def build_report(entries):
    """Per channel and game what was posted, plus the journal events and the anomalies found."""
    games = {}  # (channel, home, away) -> {"goals": [...], "nogoals": [...], "final": entry | None}
    anomalies = []
    events = defaultdict(list)
    # Liiga's feed gives no reason for a goal taken away, so its NO GOAL lines are not flagged for having none.
    liiga_retracts = {(e["channel"], e["label"], e["name"]) for e in entries
                      if e.get("kind") == "retract" and e.get("sport") == "Liiga"}
    for e in entries:
        if "home" in e:
            g = games.setdefault((e["channel"], e["home"], e["away"]),
                                 {"goals": [], "nogoals": [], "final": None, "first": e["ts"], "live": {}})
            _apply(g, e, anomalies, liiga_retracts)
        else:
            events[e["kind"]].append(e)
    _split_results(events)
    founds = list(events["found"])
    for key, g in games.items():
        final = g["final"]
        if final:
            g["delay"] = int((final["ts"] - g["goals"][-1]["ts"]).total_seconds()) if g["goals"] else None
            _check_final(key, g, final, anomalies)
            if final["att"] is None:
                found = _match_found(final, founds)
                if found:
                    g["found"] = (int(found["att"]), int(found["s"]))
                else:
                    anomalies.append(f"{_name(key)} [{key[0]}]: FINAL without attendance and no figure was found later")
        elif g["goals"]:
            anomalies.append(f"{_name(key)} [{key[0]}]: goals posted but no FINAL line in the journal")
    for e in events["board"]:
        if "00:00 left" in e["text"]:
            anomalies.append(f"{e['ts']:%b %d %H:%M:%S}: a `!nhl now` board shows '00:00 left' (issue #11): {e['text'][:120]}")
    for e in events["error"]:
        anomalies.append(f"{e['ts']:%b %d %H:%M:%S}: {e['text']}")
    return {"games": games, "events": events, "anomalies": anomalies,
            "liiga_back_late": liiga_goals_back_late(events["liiga_missing"]),
            "span": (entries[0]["ts"], entries[-1]["ts"]) if entries else None}


def liiga_goals_back_late(missing, min_seconds=LIIGA_OLD_WAIT_SECONDS):
    """[(went, back, gid, team, seconds)] for each announced Liiga goal that came back into the feed at least
    `min_seconds` after it left, from the `announced goals missing from the feed` lines. A retraction lowers the
    count without a line, so a logged fall is always a goal back, never one taken away; each one is paired with
    the earliest open miss of its game and team."""
    open_misses = defaultdict(deque)
    found = []
    for e in missing:
        key = (e["gid"], e["team"])
        before, after = int(e["before"]), int(e["after"])
        for _ in range(after - before):
            open_misses[key].append(e["ts"])
        for _ in range(before - after):
            if not open_misses[key]:
                break
            went = open_misses[key].popleft()
            seconds = int((e["ts"] - went).total_seconds())
            if seconds >= min_seconds:
                found.append((went, e["ts"], e["gid"], e["team"], seconds))
    return found


def _split_results(events):
    """A results line is the end-of-slate summary only if the 'all ... games have finished' message follows it
    at once in the same channel; any other one is the reply to someone's `!nhl results`."""
    finished = defaultdict(list)
    for e in events["finished"]:
        finished[e["channel"]].append(e["ts"])
    for e in events["results"]:
        follows = any(0 <= (t - e["ts"]).total_seconds() <= SUMMARY_FOLLOWS_SECONDS for t in finished[e["channel"]])
        events["summary" if follows else "results_reply"].append(e)


def _apply(g, e, anomalies, liiga_retracts=frozenset()):
    name = f"{e['home']} - {e['away']}"
    if e["kind"] == "goal":
        identity = (e["h"], e["a"], e["clock"], e["period"], e["scorer"])
        again = g["live"].get(identity)
        if again is not None:
            anomalies.append(f"{name} [{e['channel']}]: duplicate GOAL line {e['h']}-{e['a']} {e['clock']} "
                             f"{e['period']} {e['scorer']} ({int((e['ts'] - again).total_seconds())} s after the first)")
        removed = g.setdefault("removed", {}).pop((e["clock"], e["period"], e["scorer"]), None)
        if removed is not None:
            anomalies.append(f"{name} [{e['channel']}]: the {e['clock']} {e['period']} goal by {e['scorer']} was "
                             f"retracted and announced again {_minutes(e['ts'] - removed)} later (reinstated)")
        g["live"][identity] = e["ts"]
        g["goals"].append(e)
    elif e["kind"] == "nogoal":
        for identity in [i for i in g["live"] if i[2:] == (e["clock"], e["period"], e["scorer"])]:
            del g["live"][identity]
        g.setdefault("removed", {})[(e["clock"], e["period"], e["scorer"])] = e["ts"]
        g["nogoals"].append(e)
        if not e["reason"] and (e["channel"], f"{e['clock']} {e['period']}", e["scorer"]) not in liiga_retracts:
            anomalies.append(f"{name} [{e['channel']}]: NO GOAL for the {e['clock']} {e['period']} goal by "
                             f"{e['scorer']} without a reason")
    else:
        if g.get("final"):
            anomalies.append(f"{name} [{e['channel']}]: FINAL line posted twice, "
                             f"{int((e['ts'] - g['final']['ts']).total_seconds())} s apart")
        g["final"] = e


def _check_final(key, g, final, anomalies):
    if final["h"] == final["a"]:
        anomalies.append(f"{_name(key)} [{key[0]}]: FINAL {final['h']}-{final['a']} is level - a game never ends level, "
                         f"so a stale result went out (issue #12)")
    if final["ot"] == "SO":
        return  # the shootout winner's extra goal is not a GOAL line
    posted = sorted(g["goals"] + g["nogoals"], key=lambda e: e["ts"])
    if posted and (posted[-1]["h"], posted[-1]["a"]) != (final["h"], final["a"]):
        anomalies.append(f"{_name(key)} [{key[0]}]: FINAL {final['h']}-{final['a']} but the last "
                         f"{'GOAL' if posted[-1]['kind'] == 'goal' else 'NO GOAL'} line said "
                         f"{posted[-1]['h']}-{posted[-1]['a']}")


def _match_found(final, founds):
    """The not yet used 'attendance found N s after the FINAL line' that belongs to this FINAL."""
    best = None
    for f in founds:
        gap = abs((f["ts"] - final["ts"]).total_seconds() - int(f["s"]))
        if gap <= FOUND_MATCH_SECONDS and (best is None or gap < best[0]):
            best = (gap, f)
    if best:
        founds.remove(best[1])
        return best[1]
    return None


def _name(key):
    return f"{key[1]} - {key[2]}"


def _minutes(delta):
    seconds = int(delta.total_seconds())
    return f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"


def render(report):
    out = []
    span = report["span"]
    ev = report["events"]
    out.append("GAME NIGHT REPORT (journal time)")
    if not span:
        return "GAME NIGHT REPORT\nNo bot lines found in the input.\n"
    out.append(f"  from {span[0]:%b %d %H:%M:%S} to {span[1]:%b %d %H:%M:%S}")
    out.append(f"  bot starts: {len(ev['start'])}, disconnects: {len(ev['disconnect'])}")
    out.append("")
    by_channel = defaultdict(lambda: [0, 0, 0])
    for (channel, _, _), g in report["games"].items():
        by_channel[channel][0] += len(g["goals"])
        by_channel[channel][1] += len(g["nogoals"])
        by_channel[channel][2] += 1 if g["final"] else 0
    out.append("Lines posted")
    for channel, (goals, nogoals, finals) in sorted(by_channel.items()):
        out.append(f"  {channel}: {goals} GOAL, {nogoals} NO GOAL, {finals} FINAL")
    out.append("")
    out.append("Games")
    names = defaultdict(list)
    for key in report["games"]:
        names[(key[1], key[2])].append(key)
    for (home, away), keys in sorted(names.items(), key=lambda item: min(report["games"][k]["first"] for k in item[1])):
        final = next((report["games"][k]["final"] for k in keys if report["games"][k]["final"]), None)
        score = f"FINAL {final['h']}-{final['a']}{' (' + final['ot'] + ')' if final['ot'] else ''}" if final else "no FINAL"
        out.append(f"  {home} - {away}: {score}")
        for key in sorted(keys):
            g = report["games"][key]
            line = f"    {key[0]}: {len(g['goals'])} GOAL" + (f", {len(g['nogoals'])} NO GOAL" if g["nogoals"] else "")
            if g["final"]:
                line += f"; FINAL {g['final']['ts']:%H:%M:%S}"
                if g.get("delay") is not None:
                    line += f", {g['delay']} s after the last GOAL line"
                if g["final"]["att"] is not None:
                    line += f"; attendance {g['final']['att']} on the line"
                elif g.get("found"):
                    line += f"; attendance {g['found'][0]} found {g['found'][1]} s later"
                else:
                    line += "; no attendance"
            out.append(line)
    out.append("")
    out.append("Journal events")
    out.append(f"  repeated goals ignored (feed flicker): {len(ev['back'])}"
               f", listed twice: {len(ev['listed_again'])}, renumbered: {len(ev['renumbered'])}"
               f", broken-feed polls not counted: {len(ev['guard'])}")
    out.append(f"  goals retracted: {len(ev['retract'])}")
    for e in ev["retract"]:
        out.append(f"    {e['ts']:%H:%M:%S} {e['label']} by {e['name']} in {e['channel']}")
    if ev["liiga_missing"]:
        out.append(f"  Liiga: announced goals missing from the feed (a dip, or a goal taken away): {len(ev['liiga_missing'])} change(s)")
        for e in ev["liiga_missing"]:
            out.append(f"    {e['ts']:%H:%M:%S} {e['team']}: {e['before']} -> {e['after']}")
        late = report["liiga_back_late"]
        out.append(f"  Liiga: goals back in the feed after the old wait, not retracted (#138): {len(late)}")
        for went, back, gid, team, seconds in late:
            out.append(f"    game {gid} {team}: out {went:%H:%M:%S}, back {back:%H:%M:%S}, {seconds} s")
    if ev["liiga_identity"]:
        out.append(f"  Liiga: a goal's eventId changed or appeared, the goal still recognised (issue #48): "
                   f"{len(ev['liiga_identity'])} change(s)")
        for e in ev["liiga_identity"]:
            out.append(f"    {e['ts']:%H:%M:%S} {e['team']}: eventId {e['what']}: {e['change']} ({e['at']})")
    if ev["queue_dropped"]:
        by_channel = defaultdict(int)
        for e in ev["queue_dropped"]:
            by_channel[e["channel"]] += 1
        out.append(f"  link titles dropped after a minute in the send queue (#53): {len(ev['queue_dropped'])} ("
                   + ", ".join(f"{c} {n}" for c, n in sorted(by_channel.items())) + ")")
    out.append(f"  FINAL score source: {len(ev['disagree'])} header/endpoint disagreement(s), "
               f"{len(ev['no_endpoint'])} without an endpoint result")
    for e in ev["disagree"]:
        out.append(f"    {e['ts']:%H:%M:%S} header {e['header']} -> endpoint {e['endpoint']}")
    out.append(f"  FINAL read from the plays after a level score: {len(ev['from_plays'])}"
               f", held back for a level score: {len(ev['held'])}")
    for e in ev["from_plays"]:
        out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: level {e['level']} -> plays {e['plays']}")
    for e in ev["held"]:
        out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: held back, level {e['level']}")
    if ev["final_changed"]:
        out.append(f"  the score changed between the first FINAL poll and the confirming one (#70): "
                   f"{len(ev['final_changed'])} game(s)")
        for e in ev["final_changed"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: {e['before']} -> {e['after']}")
    if ev["taken_back"]:
        out.append(f"  a game the feed took back from final after its FINAL line (#73): {len(ev['taken_back'])} time(s)")
        for e in ev["taken_back"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}")
    if ev["reason_wait"]:
        out.append(f"  a retraction held back for a reason not yet in the feed (#64): {len(ev['reason_wait'])} time(s)")
        for e in ev["reason_wait"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: {e['label']} by {e['name']}")
    if ev["held_conflict"]:
        out.append(f"  a second goal at the score of an announced one held back while the announced one was still "
                   f"listed (#68): {len(ev['held_conflict'])} time(s)")
        for e in ev["held_conflict"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']})")
    if ev["twin_held"] or ev["twin_moved"]:
        out.append(f"  an announced goal listed again at another running score (#92): held {len(ev['twin_held'])} "
                   f"time(s), taken as that goal {len(ev['twin_moved'])} time(s)")
        for e in ev["twin_held"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) held, same as ({e['twin']})")
        for e in ev["twin_moved"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['old']}) is now ({e['new']})")
    if ev["inserted_held"]:
        out.append(f"  a new goal listed before goals already known (#95): held {len(ev['inserted_held'])} time(s), "
                   f"left the feed while held {len(ev['inserted_left'])}, announced after the hold "
                   f"{len(ev['inserted_announced'])}")
        for e in ev["inserted_held"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) as event {e['ids']} held")
        for e in ev["inserted_left"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: event {e['event']} left after {e['n']} poll(s)")
        for e in ev["inserted_announced"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) announced after the hold")
    if ev["copy_held"]:
        out.append(f"  a new goal by the scorer of a listed goal, near its clock, held as a possible copy (#135): "
                   f"held {len(ev['copy_held'])} time(s), left the feed while held {len(ev['copy_left'])}, "
                   f"announced after the hold {len(ev['copy_announced'])}")
        for e in ev["copy_held"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) as event {e['ids']} held, "
                       f"near ({e['first']})")
        for e in ev["copy_left"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: event {e['event']} left after {e['n']} poll(s)")
        for e in ev["copy_announced"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) announced after the hold")
    if ev["returned_apart"]:
        out.append(f"  another known goal back in the feed at an announced goal's score, kept out of its record (#136): "
                   f"{len(ev['returned_apart'])} time(s)")
        for e in ev["returned_apart"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: event {e['event']} at ({e['key']}) is ({e['other']})")
    if ev["replaced_after_move"]:
        out.append(f"  a goal renumbered away and then replaced by a new scorer at its old score, not retracted (#112): "
                   f"{len(ev['replaced_after_move'])} time(s)")
        for e in ev["replaced_after_move"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) replaces {e['label']} by {e['name']}")
    if ev["replaced_nearby"]:
        out.append(f"  a goal that left the feed replaced by a new entry of its team near its clock at another score, "
                   f"not retracted (#112): {len(ev['replaced_nearby'])} time(s)")
        for e in ev["replaced_nearby"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) replaces {e['label']} by {e['name']}")
    if ev["corrected"]:
        out.append(f"  a posted goal replaced by a new entry at the same score, announced as another GOAL line (#114): "
                   f"{len(ev['corrected'])} time(s)")
        for e in ev["corrected"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) {e['label']} by {e['name']} -> "
                       f"{e['new_label']} by {e['new_name']}")
    if ev["scores_held"]:
        out.append(f"  new goals held while the feed's running scores disagreed (#47): {len(ev['scores_held'])} goal(s), "
                   f"scores agreed again {len(ev['scores_agree'])} time(s), announced after the hold "
                   f"{len(ev['scores_announced'])}")
        for e in ev["scores_held"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) as event {e['ids']} held")
        for e in ev["scores_agree"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: scores agreed again after {e['n']} poll(s)")
        for e in ev["scores_announced"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: goal ({e['key']}) announced after the hold")
    if ev["implausible"]:
        out.append(f"  an attendance figure in the game report above the maximum, left out (#113): "
                   f"{len(ev['implausible'])} time(s)")
        for e in ev["implausible"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: {e['att']}")
    if ev["mark_from_plays"]:
        out.append(f"  FINAL given its overtime mark from the plays (header and endpoint had none): "
                   f"{len(ev['mark_from_plays'])}")
        for e in ev["mark_from_plays"]:
            out.append(f"    {e['ts']:%H:%M:%S} game {e['gid']}: plays {e['plays']}")
    for e in ev["summary"]:
        out.append(f"  end-of-slate results list {e['ts']:%H:%M:%S} in {e['channel']}: {e['games']} games, "
                   f"{e['with_figure']} with a figure")
    if ev["results_reply"]:
        out.append(f"  replies to `!nhl results`: {len(ev['results_reply'])}")
    if ev["board"]:
        statuses = list(dict.fromkeys(t for e in ev["board"] if e["text"].startswith("Live: ")
                                      for t in BOARD_STATUS.findall(e["text"].split(" || ")[0])))
        out.append(f"  `!nhl now` replies: {len(ev['board'])}" + (f"; live statuses seen: {', '.join(statuses)}" if statuses else ""))
    for e in ev["finished"]:
        out.append(f"  '{e['sport']} games finished' {e['ts']:%H:%M:%S} in {e['channel']}")
    out.append("")
    out.append(f"Anomalies ({len(report['anomalies'])})")
    out.extend(f"  - {a}" for a in report["anomalies"] or ["none"])
    return "\n".join(out) + "\n"


def main(argv):
    year = datetime.now().year
    args = [a for a in argv if a != "-"]
    if "--year" in args:
        i = args.index("--year")
        year = int(args[i + 1])
        del args[i:i + 2]
    if args and args[0] in ("-h", "--help"):
        sys.exit(__doc__)
    if args:
        with open(args[0], encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    else:
        lines = sys.stdin.read().splitlines()
    sys.stdout.write(render(build_report(parse_journal(lines, year))))


if __name__ == "__main__":
    main(sys.argv[1:])
