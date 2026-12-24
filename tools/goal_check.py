"""Compares the NHL GOAL lines of one game night with the official play-by-play. Read-only.

Goal lines are never corrected after posting, so a wrong scorer stays in the channel; this measures
how often that happens instead of finding it by hand in the goal probe's log. It reads a fetched
journal (tools/logs/journal_NAME.log), takes the bot's own GOAL and NO GOAL lines (parsed by
journal_report.py), fetches each game's play-by-play as it is now, and lists every posted goal whose
scorer or clock differs from the official one, every posted goal with no official match, and every
official goal never posted (a goal before the tracker started is one too), then one count line.

    .venv/bin/python tools/goal_check.py tools/logs/journal_NAME.log [--year 2026]

Shootout goals are left out: their lines carry no clock, and the result is checked through the FINAL.
Liiga goal lines in the same journal are left out too (their teams match no NHL game).
Names are compared as the bot writes them (NHLCommand._resolve_player_name), so a match means the
line was right, and the journal's times are taken as UTC (the server's clock).
"""
import datetime
import sys

import probe_common  # noqa: F401  (puts src/ on the path)
from journal_report import parse_journal  # noqa: E402
from nhl_command import NHLCommand  # noqa: E402

CLOCK_TOLERANCE_SECONDS = 2  # the feed moves a goal's clock by a second or two after the fact
# A posted goal whose running score has no official goal (a disallowed goal renumbered the later ones) is
# matched by team, period and clock instead, within this much.
NEARBY_CLOCK_SECONDS = 60


def clock_seconds(clock):
    try:
        minutes, seconds = str(clock).split(":")
        return int(minutes) * 60 + int(seconds)
    except (ValueError, TypeError):
        return None


def posted_goals(entries):
    """{(channel, home, away): [goal entry, ...]} of the GOAL lines that stood: a NO GOAL line takes back the
    latest earlier GOAL line of its game with the same scorer, period and clock. Shootout goals left out."""
    games = {}
    for e in entries:
        key = (e.get("channel"), e.get("home"), e.get("away"))
        if e["kind"] == "goal" and not e.get("shootout"):
            games.setdefault(key, []).append(e)
        elif e["kind"] == "nogoal":
            goals = games.get(key, [])
            for i in range(len(goals) - 1, -1, -1):
                g = goals[i]
                if (g["scorer"], g["period"], g["clock"]) == (e["scorer"], e["period"], e["clock"]):
                    del goals[i]
                    break
    return games


def official_goals(command, pbp):
    """The play-by-play's goals as the bot would have written them: team, running score, period label, clock,
    scorer. Shootout goals left out."""
    home = command._team_name(pbp.get("homeTeam") or {})
    away = command._team_name(pbp.get("awayTeam") or {})
    home_id = (pbp.get("homeTeam") or {}).get("id")
    goals = []
    for play in command._all_real_goals(pbp):
        period = play.get("periodDescriptor") or {}
        if period.get("periodType") == "SO":
            continue
        details = play.get("details") or {}
        goals.append({
            "team": home if details.get("eventOwnerTeamId") == home_id else away,
            "h": details.get("homeScore"), "a": details.get("awayScore"),
            "period": command._period_label(period), "clock": play.get("timeInPeriod"),
            "scorer": command._resolve_player_name(pbp, details.get("scoringPlayerId")),
        })
    return goals


def compare(posted, official):
    """(rows, never posted) for one game. Each row is (verdict, posted, official or None), the verdict one of
    "ok", "scorer", "clock", "scorer+clock", "unmatched". A posted goal is matched to the official goal of its
    team and running score, else to the nearest one of its team and period within NEARBY_CLOCK_SECONDS."""
    left = list(official)
    matches = []
    for p in posted:
        o = next((o for o in left if (o["team"], o["h"], o["a"]) == (p["team"], p["h"], p["a"])), None)
        if o is not None:
            left.remove(o)
        matches.append([p, o])
    for match in matches:
        p, o = match
        if o is not None or clock_seconds(p["clock"]) is None:
            continue
        near = [(abs(clock_seconds(o["clock"]) - clock_seconds(p["clock"])), i) for i, o in enumerate(left)
                if o["team"] == p["team"] and o["period"] == p["period"] and clock_seconds(o["clock"]) is not None]
        near = [n for n in near if n[0] <= NEARBY_CLOCK_SECONDS]
        if near:
            match[1] = left.pop(min(near)[1])
    rows = []
    for p, o in matches:
        if o is None:
            rows.append(("unmatched", p, None))
            continue
        a, b = clock_seconds(p["clock"]), clock_seconds(o["clock"])
        wrong = [w for w, bad in (("scorer", p["scorer"] != o["scorer"]),
                                  ("clock", p["period"] != o["period"] or a is None or b is None
                                   or abs(a - b) > CLOCK_TOLERANCE_SECONDS)) if bad]
        rows.append(("+".join(wrong) or "ok", p, o))
    return rows, left


def eastern_dates(entries):
    """The US-Eastern dates the GOAL lines fall on (NHL buckets its games by Eastern date)."""
    utc = datetime.timezone.utc
    return sorted({e["ts"].replace(tzinfo=utc).astimezone(NHLCommand.EASTERN_TZ).date()
                   for e in entries if e["kind"] == "goal"})


def _when(goal):
    return f"{goal['h']}-{goal['a']} {goal['clock'] or '?'} {goal['period'] or ''}".rstrip()


def render(results, unfetched=0):
    """The report: the differences per game, then one count line. `results` maps (channel, home, away) to
    (rows, never posted)."""
    out = ["NHL goal check: posted GOAL lines against the official play-by-play"]
    counts = {"ok": 0, "scorer": 0, "clock": 0, "unmatched": 0, "never": 0}
    for (channel, home, away), (rows, never) in sorted(results.items()):
        lines = []
        for verdict, p, o in rows:
            if verdict == "ok":
                counts["ok"] += 1
                continue
            for part in verdict.split("+"):
                counts[part] += 1
            if o is None:
                lines.append(f"    no official match: {_when(p)} {p['scorer']} ({p['team']})")
            else:
                lines.append(f"    {verdict}: posted {_when(p)} {p['scorer']}; official {_when(o)} {o['scorer']}")
        for o in never:
            counts["never"] += 1
            lines.append(f"    never posted: {_when(o)} {o['scorer']} ({o['team']})")
        if lines:
            out += [f"  {channel} {home} - {away}"] + lines
    if unfetched:
        out.append(f"  {unfetched} game(s) whose play-by-play could not be fetched: their goals are not checked")
    posted = sum(len(rows) for rows, _ in results.values())
    out.append(f"Summary: {posted} goal(s) posted in {len(results)} game(s): {counts['ok']} as official, "
               f"{counts['scorer']} scorer differs, {counts['clock']} clock differs, {counts['unmatched']} no official "
               f"match; {counts['never']} official goal(s) never posted")
    return "\n".join(out) + "\n"


def pick_game(candidates, first_goal_at):
    """Of the fetched games between the same two teams (a journal can span two Eastern dates, and on
    2026-12-19/20 Dallas played at Winnipeg on both), the one that had started by the first posted goal
    (`(start, pbp)` pairs, start an aware datetime or None): the latest such start. If no start fits,
    the earliest known start, else the first."""
    started = [(start, i) for i, (start, _) in enumerate(candidates) if start is not None and start <= first_goal_at]
    if started:
        return candidates[max(started)[1]][1]
    known = [(start, i) for i, (start, _) in enumerate(candidates) if start is not None]
    return candidates[min(known)[1] if known else 0][1]


def check(entries, command):
    """(results, games whose play-by-play could not be fetched) for a parsed journal: the fetching around
    compare(). A posted game that matches no fetched NHL game (a Liiga game) is left out."""
    posted = posted_goals(entries)
    ids = [gid for date in eastern_dates(entries) for gid in (command._fetch_scores(f"{date}") or {})]
    fetched = command._fetch_concurrently(ids, command._fetch_play_by_play)
    by_teams = {}
    for pbp in fetched.values():
        if pbp:
            teams = (command._team_name(pbp.get("homeTeam") or {}), command._team_name(pbp.get("awayTeam") or {}))
            by_teams.setdefault(teams, []).append((command._parse_start_dt(pbp.get(command.START_TIME_KEY)), pbp))
    utc = datetime.timezone.utc
    results = {key: compare(goals, official_goals(command, pick_game(by_teams[key[1:]],
                                                                     goals[0]["ts"].replace(tzinfo=utc))))
               for key, goals in posted.items() if goals and key[1:] in by_teams}
    return results, sum(1 for pbp in fetched.values() if not pbp)


def main(argv):
    args = list(argv)
    year = datetime.date.today().year
    if "--year" in args:
        i = args.index("--year")
        year = int(args[i + 1])
        del args[i:i + 2]
    if len(args) != 1:
        print("usage: goal_check.py tools/logs/journal_NAME.log [--year 2026]", file=sys.stderr)
        return 2
    with open(args[0], encoding="utf-8", errors="replace") as f:
        entries = parse_journal(f, year)
    sys.stdout.write(render(*check(entries, NHLCommand())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
