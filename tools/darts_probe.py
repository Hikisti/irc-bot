"""PDC darts feed probe. Read-only: it only reads the public tournament feed behind pdc.tv and never
touches the bot.

Polls one tournament (default 10873, the 2026/27 World Championship) every 20 s, one request per poll.
The reply carries every stage with its fixtures: status, set scores, winner, start date and time. The
probe logs a line whenever one of the date's fixtures changes (status, score, winner, start time), with
a flag when it went BACKWARDS against the previous poll (SCORE-BACK, WINNER-FLAP, a status returning to
one seen earlier), plus the reply's cache headers. Every distinct status name is logged when first seen,
since the feed's live and finished names are not known yet. Whenever the date's fixtures change, the
whole reply is kept (gzipped, one file per poll) so recorded polls can be replayed in tests later.

What it answers for a tracker (see the new-tracker skill, step 1): the status names and their order,
whether scores move per set only or jump, how late a finish is marked, whether anything goes back,
and which zone startDate/startTime are in (UK local and UTC are the same until March).

Usage (from the repository root):
    .venv/bin/python tools/darts_probe.py YYYY-MM-DD [max_hours] [tournament_id]
Stops when every fixture of the date has a winner, or after max_hours (default 6).
Log: tools/logs/darts_probe.log, raw replies in tools/logs/darts_raw/
"""
import gzip
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

from probe_common import LOG_DIR, make_logger

TOURNAMENT_URL = "https://tournaments.darts.web.gc.pdcservices.co.uk/v2/{}"
DEFAULT_TOURNAMENT = "10873"
POLL_SECONDS = 20
TIMEOUT_SECONDS = 15
CACHE_HEADERS = ("Age", "Cache-Control", "X-Cache", "Last-Modified")

log = make_logger("darts_probe")


def fixtures_of(reply, date):
    """{fixtureID: fixture} for the fixtures of `date` (YYYY-MM-DD), with the stage name added. Pure;
    anything missing or of the wrong type is skipped, never raised."""
    try:
        stages = reply["data"]["attributes"]["stages"]
    except (KeyError, TypeError):
        return {}
    found = {}
    for stage in stages if isinstance(stages, list) else []:
        stage_name = ((stage or {}).get("stage") or {}).get("name")
        for fixture in (stage or {}).get("fixtures") or []:
            if isinstance(fixture, dict) and fixture.get("startDate") == date and fixture.get("fixtureID"):
                found[fixture["fixtureID"]] = dict(fixture, stage=stage_name)
    return found


def state_of(fixture):
    return {"status": fixture.get("status"),
            "p1": fixture.get("participant1Score"), "p2": fixture.get("participant2Score"),
            "winner": fixture.get("winnerParticipantID"),
            "start": f'{fixture.get("startDate")} {str(fixture.get("startTime"))[:5]}'}


def judge(prev, cur, statuses_seen):
    """Backwards flags between two polls of one fixture, as a list of strings. Pure. `statuses_seen`
    is the fixture's earlier statuses in order, so a return to an older one is flagged."""
    flags = []
    if prev is None:
        return flags
    for side in ("p1", "p2"):
        if isinstance(prev[side], int) and isinstance(cur[side], int) and cur[side] < prev[side]:
            flags.append(f'SCORE-BACK {prev["p1"]}-{prev["p2"]}->{cur["p1"]}-{cur["p2"]}')
            break
    if prev["winner"] and cur["winner"] != prev["winner"]:
        flags.append(f'WINNER-FLAP {prev["winner"]}->{cur["winner"]}')
    if cur["status"] != prev["status"] and cur["status"] in statuses_seen:
        flags.append(f'STATUS-BACK {prev["status"]}->{cur["status"]}')
    if cur["start"] != prev["start"]:
        flags.append(f'START-MOVED {prev["start"]}->{cur["start"]}')
    return flags


def describe(fixture, state):
    return (f'{fixture.get("fixtureID")} {fixture.get("name")!r} [{fixture.get("stage")}] '
            f'{state["status"]} {state["p1"]}-{state["p2"]} winner={state["winner"]} start={state["start"]}')


def save_raw(reply, poll_no):
    raw_dir = os.path.join(LOG_DIR, "darts_raw")
    os.makedirs(raw_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with gzip.open(os.path.join(raw_dir, f"{stamp}_{poll_no:05d}.json.gz"), "wt") as f:
        json.dump(reply, f)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    date = sys.argv[1]
    max_hours = float(sys.argv[2]) if len(sys.argv) > 2 else 6
    tournament = sys.argv[3] if len(sys.argv) > 3 else DEFAULT_TOURNAMENT
    url = TOURNAMENT_URL.format(tournament)
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (darts feed probe)"

    deadline = time.monotonic() + max_hours * 3600
    previous = {}
    history = {}  # fixtureID -> statuses seen, in order
    statuses_known = set()
    counts = {"polls": 0, "errors": 0, "changes": 0, "flags": 0, "raw_saved": 0}
    log(f"darts_probe start date={date} tournament={tournament} poll={POLL_SECONDS}s max_hours={max_hours}")

    while time.monotonic() < deadline:
        counts["polls"] += 1
        try:
            response = session.get(url, timeout=TIMEOUT_SECONDS)
            response.raise_for_status()
            reply = response.json()
        except (requests.RequestException, ValueError) as exc:
            counts["errors"] += 1
            log(f"poll {counts['polls']} ERROR {type(exc).__name__}: {str(exc)[:200]}")
            time.sleep(POLL_SECONDS)
            continue

        fixtures = fixtures_of(reply, date)
        headers = " ".join(f"{h}={response.headers.get(h)}" for h in CACHE_HEADERS if response.headers.get(h))
        changed = False
        for fixture_id, fixture in sorted(fixtures.items(), key=lambda kv: kv[1].get("startTime") or ""):
            state = state_of(fixture)
            if state["status"] not in statuses_known:
                statuses_known.add(state["status"])
                log(f"NEW-STATUS {state['status']!r} first on {fixture_id}")
            prev = previous.get(fixture_id)
            if prev == state:
                continue
            changed = True
            seen = history.setdefault(fixture_id, [])
            flags = judge(prev, state, seen[:-1] if seen else [])
            if not seen or seen[-1] != state["status"]:
                seen.append(state["status"])
            counts["changes"] += 1
            counts["flags"] += len(flags)
            tag = "FIXTURE" if prev is None else "CHANGE"
            log(f"poll {counts['polls']} {tag} {describe(fixture, state)}"
                + (f" FLAGS {' '.join(flags)}" if flags else "") + (f" | {headers}" if headers else ""))
            previous[fixture_id] = state
        for gone in set(previous) - set(fixtures):
            log(f"poll {counts['polls']} GONE {gone} (last {previous.pop(gone)})")
            changed = True
        if changed:
            save_raw(reply, counts["polls"])
            counts["raw_saved"] += 1

        if fixtures and all(f.get("winnerParticipantID") for f in fixtures.values()):
            log(f"every fixture of {date} has a winner")
            break
        time.sleep(POLL_SECONDS)

    log(f"SUMMARY {counts} statuses={sorted(map(str, statuses_known))}")
    for fixture_id, seen in history.items():
        log(f"STATUS-PATH {fixture_id} {' -> '.join(map(str, seen))}")


if __name__ == "__main__":
    main()
