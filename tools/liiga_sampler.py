"""Liiga feed sampler. Read-only: it only reads liiga.fi's public games feed and never touches the bot.

Polls the `runkosarja` games of one date every 10 s (one request per poll) and logs every poll as
one line with the response's CDN headers (Age, first-hop CloudFront node, X-Cache) and each live
game's (period / gameTime / score / number of goal events), plus a flag when a game's gameTime, score,
goal-event count, period or `ended` went BACKWARDS compared with the previous poll. The goal-event
list is what the tracker counts, so its flag (EVENTS-BACK) is the one that matters for duplicates. FIELD lines record when a game's `spectators` or
`finishedType` changes (to see whether they appear before `ended`). The summary at the end counts
the backwards steps by kind, the Age values and the cache nodes seen.

Usage (from the repository root):
    .venv/bin/python tools/liiga_sampler.py YYYY-MM-DD [max_hours]
Stops when every game of the date has ended, or after max_hours (default 8).
Log: tools/logs/liiga_sampler.log
"""
import collections
from datetime import datetime
import sys
import time

from probe_common import make_logger
from liiga_command import LiigaCommand

POLL_SECONDS = 10

log = make_logger("liiga_sampler")


def edge_of(via):
    """First CloudFront hop id (first 6 characters) from a Via header, or '?'."""
    try:
        return via.split(",")[0].split()[1][:6]
    except Exception:
        return "?"


def went_back(prev, cur, key):
    """Whether `key` went down between two polls. Only numbers are compared: a missing value or one of
    another type (the feed is unofficial) must not raise and cost the whole poll."""
    a, b = prev[key], cur[key]
    numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (a, b))
    return numbers and b < a


def judge(prev, cur):
    """Backwards flags between two polls of one game, as a list of strings. Pure."""
    flags = []
    if prev is None:
        return flags
    if went_back(prev, cur, "gameTime"):
        flags.append(f'CLOCK-BACK {prev["gameTime"] - cur["gameTime"]}s')
    if went_back(prev, cur, "home") or went_back(prev, cur, "away"):
        flags.append(f'SCORE-BACK {prev["home"]}-{prev["away"]}->{cur["home"]}-{cur["away"]}')
    if cur["events_home"] < prev["events_home"] or cur["events_away"] < prev["events_away"]:
        flags.append(f'EVENTS-BACK {prev["events_home"]}-{prev["events_away"]}->{cur["events_home"]}-{cur["events_away"]}')
    if prev["ended"] and not cur["ended"]:
        flags.append("ENDED-FLAP")
    if went_back(prev, cur, "period"):
        flags.append(f'PERIOD-BACK {prev["period"]}->{cur["period"]}')
    return flags


def state_of(game):
    return {"gameTime": game.get("gameTime"),
            "home": (game.get("homeTeam") or {}).get("goals") or 0,
            "away": (game.get("awayTeam") or {}).get("goals") or 0,
            "events_home": len((game.get("homeTeam") or {}).get("goalEvents") or []),
            "events_away": len((game.get("awayTeam") or {}).get("goalEvents") or []),
            "ended": bool(game.get("ended")), "period": game.get("currentPeriod")}


def goal_identities(game):
    """(home, away): for each side the identity of every real goal event as the tracker sees it - eventId,
    period, game time, scorer's player id (numbers only) - in feed order. A goal with no scorer is a goal
    disallowed by video review and is left out, as in the tracker. Logged whenever it changes, to see the
    feed re-keying a goal (issue #48: a shootout's winning shot was announced twice)."""
    def side(name):
        return tuple((e.get("eventId"), e.get("period"), e.get("gameTime"),
                      (e.get("scorerPlayer") or {}).get("playerId") or e.get("scorerPlayerId"))
                     for e in (game.get(name) or {}).get("goalEvents") or [] if e.get("scorerPlayer"))
    return side("homeTeam"), side("awayTeam")


def describe_goals(identities):
    def cell(goal):
        return "/".join("-" if part is None else str(part) for part in goal)
    return " | ".join(f"{label} " + (", ".join(cell(g) for g in goals) or "-")
                      for label, goals in zip(("home", "away"), identities))


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    command = LiigaCommand()
    date = sys.argv[1]
    deadline = time.time() + float(sys.argv[2] if len(sys.argv) > 2 else 8) * 3600
    season = command._current_season(datetime.strptime(date, "%Y-%m-%d"))
    log(f"liiga sampler start, date {date}")
    previous, field_state, goal_state = {}, {}, {}
    kinds = collections.Counter()
    ages, back_ages = [], []
    edges, back_edges = collections.Counter(), collections.Counter()
    polls = 0
    while time.time() < deadline:
        try:
            r = command.session.get(command.BASE_URL, params={"tournament": "runkosarja", "season": season,
                                                              "date": date}, timeout=15)
            age = r.headers.get("Age")
            edge = edge_of(r.headers.get("Via", ""))
            cache = r.headers.get("X-Cache", "?")
            games = r.json().get("games") or []
            polls += 1
            edges[edge] += 1
            if age and age.isdigit():
                ages.append(int(age))
            cells, flagged = [], []
            for game in games:
                name = f'{game["homeTeam"]["teamName"]}-{game["awayTeam"]["teamName"]}'
                cur = state_of(game)
                if game.get("started") and not game.get("ended"):
                    cells.append(f'{game["homeTeam"]["teamName"][:4]}:p{cur["period"]}/{cur["gameTime"]}/'
                                 f'{cur["home"]}-{cur["away"]}/ev{cur["events_home"]}-{cur["events_away"]}')
                for flag in judge(previous.get(game["id"]), cur):
                    flagged.append(f"{name}: {flag}")
                    kinds[flag.split()[0]] += 1
                previous[game["id"]] = cur
                identities = goal_identities(game)
                if goal_state.get(game["id"]) != identities:
                    log(f"GOALS {name}: {describe_goals(identities)}  (eventId/period/gameTime/scorer)")
                    goal_state[game["id"]] = identities
                fields = (game.get("spectators"), game.get("finishedType"))
                if field_state.get(game["id"]) != fields:
                    log(f'FIELD {name}: spectators={fields[0]} finishedType={fields[1]} (ended={cur["ended"]}, '
                        f'period={cur["period"]}, gameTime={cur["gameTime"]}, score={cur["home"]}-{cur["away"]})')
                    field_state[game["id"]] = fields
            if cells or flagged:
                log(f"age={age} edge={edge} {cache} | " + " ".join(cells)
                    + (" | **" + "; ".join(flagged) + "**" if flagged else ""))
            if flagged:
                back_ages.append(int(age) if age and age.isdigit() else -1)
                back_edges[edge] += 1
            if games and all(command._is_over(g) for g in games):  # ended, or postponed (never started)
                log("all games ended, done")
                break
        except Exception as e:
            log(f"error: {type(e).__name__}: {e}")
        time.sleep(POLL_SECONDS)
    log(f"summary: {polls} polls; backwards events by kind: {dict(kinds)}")
    if ages:
        log(f"  Age header: min {min(ages)}, median {sorted(ages)[len(ages) // 2]}, max {max(ages)}")
    log(f"  Age at the polls that went backwards: {sorted(back_ages)}")
    log(f"  cache nodes seen: {len(edges)}; nodes at backwards polls: {len(back_edges)}")


if __name__ == "__main__":
    main()
