"""The NHL tracker's goal ledger, split out of nhl_command.py (issue #10): what has been announced for each
game, how a feed's goal list is compared with it, and the retraction of a goal that left the feed."""
from irc_format import BOLD, RESET, RED, prefix as irc_prefix


class NHLGoalLedgerMixin:
    """What the NHL tracker has announced for each game, and what it does about a feed that changes.

    A goal is remembered as the team plus its running score plus its event ids (not as a count per team, issue
    #20), so a goal that flickers out of the feed for a poll or is renumbered is not announced again, and a goal
    that stays out of the feed for RETRACT_AFTER_MISSING_POLLS polls is retracted with a `NO GOAL:` line that
    names the reason the feed records near it (a challenge or a video review). Mixed into NHLCommand, whose
    play-by-play fetches, formatting helpers and state it uses.
    """

    NO_GOAL_PREFIX = irc_prefix("NO GOAL:", RED)

    # An announced goal is retracted once it has been missing from the feed
    # for this many polls in a row (about 90-120 s at the 30 s poll rate):
    # long enough to ride out a feed flicker (seen: 20 s and 82 s), short
    # enough to still be news. Goals have been seen to vanish for good
    # 101-281 s after appearing.
    RETRACT_AFTER_MISSING_POLLS = 4
    # A retraction that would go out without a reason waits up to this many more polls for one: a challenge
    # stoppage has reached the feed after the goal left it (2 of 9 retractions to 2026-11-11, issue #64).
    REASON_WAIT_POLLS = 3
    # A goal re-listed by the feed has come back with its clock a second off (#60).
    SAME_GOAL_CLOCK_SECONDS = 2
    # A new goal listed before a goal already known is held this many polls (about 3 min). In 32 probe runs (about
    # 1900 goals, to 2026-11-25) every such goal with a scorer of its own was a phantom that left within 20-100 s;
    # none was a real goal entered late (2026-11-25: a third entry for one goal went out as GOAL and NO GOAL, #95).
    INSERTED_GOAL_HOLD_POLLS = 6
    # While the listed goals' running scores go down somewhere in period and clock order, new goals are held this
    # many polls (about 90 s). The feed has listed a goal that never existed next to a later goal whose score leaves
    # it out, for 20-40 s (2026-10-13, 2026-12-03, #47); every contradiction the probes logged was gone within 40 s.
    CONTRADICTION_HOLD_POLLS = 3
    # A posted goal that left the feed is taken as corrected, not disallowed, by a new goal of its team in its period
    # within this much game clock. One corrected goal's clock moved 10 s between polls (2026-12-10, #112).
    CORRECTED_GOAL_CLOCK_SECONDS = 15
    # A new goal with the scorer, team and period of a posted goal still listed, within this much game clock of it,
    # is held this many polls (about 60 s). The feed has listed one goal a second time 63 s later on the clock, for
    # one poll (2026-12-17, #135); a player really scoring twice that fast is not rare (12 times within 90 s in 40
    # probe runs, about 2200 goals, none of them removed), so the hold is short and the goal goes out after it.
    SAME_SCORER_CLOCK_SECONDS = 90
    SAME_SCORER_HOLD_POLLS = 2

    # How far before/after a removed goal's clock a challenge stoppage may
    # sit and still be taken as its explanation (seen: from 31 s before the
    # goal to 2 s after it).
    CHALLENGE_WINDOW_BEFORE_SECONDS = 60
    CHALLENGE_WINDOW_AFTER_SECONDS = 10
    VIDEO_REVIEW = "video-review"  # the secondary reason of a referee stoppage for a review
    CHALLENGE_REASONS = (
        ("off-side", "offside challenge"),
        ("goal-interference", "goaltender interference challenge"),
    )

    # ---- announcements --------------------------------------------------

    def _real_goals(self, pbp, side):
        """Only plays with typeDescKey "goal" *and* a resolvable
        scoringPlayerId count as a real goal - matches the same "only
        count what actually has a scorer" defensive principle already
        used for LiigaCommand's video-review-disallowed-goal filtering,
        applied here pre-emptively rather than in response to a confirmed
        incident (this API hasn't been observed doing anything
        equivalent, but the same shape of problem - a play-type entry
        with no attributable scorer - is plausible here too)."""
        team_id = (pbp.get(side) or {}).get("id")
        return [
            p for p in (pbp.get("plays") or [])
            if p.get("typeDescKey") == "goal"
            and (p.get("details") or {}).get("scoringPlayerId")
            and (p.get("details") or {}).get("eventOwnerTeamId") == team_id
        ]

    def _all_real_goals(self, pbp) -> list:
        """Both teams' real goals in play order (the play-by-play is
        chronological)."""
        both = self._real_goals(pbp, "homeTeam") + self._real_goals(pbp, "awayTeam")
        position = {id(play): index for index, play in enumerate(pbp.get("plays") or [])}
        return sorted(both, key=lambda goal: position[id(goal)])

    def _goal_key(self, goal):
        """What makes a goal 'the same goal' across polls: the scoring team
        and the running score right after it, i.e. the team's n-th goal.
        Confirmed live that one goal can be listed twice under different
        event ids (same period, clock and running score, the players' roles
        in a different order), so the event id alone is not an identity.
        A shootout goal is keyed by its event id instead: every shootout
        goal carries the same running score and a clock of 00:00. With no
        usable running score the event id is the fallback too."""
        details = goal.get("details") or {}
        home, away = details.get("homeScore"), details.get("awayScore")
        period_type = (goal.get("periodDescriptor") or {}).get("periodType")
        if period_type != "SO" and isinstance(home, int) and isinstance(away, int):
            return ("score", details.get("eventOwnerTeamId"), home, away)
        if goal.get("eventId") is not None:
            return ("id", goal.get("eventId"))
        return ("time", details.get("eventOwnerTeamId"),
                (goal.get("periodDescriptor") or {}).get("number"), goal.get("timeInPeriod"))

    def _new_record(self, ids, posted) -> dict:
        return {"ids": list(ids), "posted": posted, "missing": 0, "retracted": False}

    def _resolve_goals(self, pbp, announced, seed=False) -> tuple:
        """(goals to announce now, posted goals that are gone, the updated
        record) for one game's feed. `announced` maps a goal's key to a
        record: the event ids announced under it, what was posted for it
        (None for goals that were already in the feed when tracking
        started - nobody saw those announced, so they are never retracted),
        how many polls in a row it has been missing, and whether it was
        retracted. Compared with counting goals per team (which this
        replaced), this survives what the feed was seen doing:
          - a goal vanishing for a poll and coming back (same id): known, not
            announced again, and not retracted unless it stays away;
          - the same goal listed under two ids at once: announced once;
          - a goal removed and a different goal later reaching the same
            running score: the old ids are gone, so the new goal is announced.
            If the old goal had already been missing for long enough it was
            retracted on its own (a disallowed goal, then the team's next
            goal). If the new goal arrives sooner, the feed has most likely
            replaced a first entry with the corrected one (the first scorer
            named was wrong: seen as a removal and a new goal 20 s apart, the
            same running score, the first scorer then credited with an assist),
            which is not a disallowed goal, so nothing is retracted and the
            old line is left as it was;
          - a goal whose running score was renumbered, but whose id was
            already announced: known, not announced again. When the score it
            moved to belonged to another announced goal, that goal is the one
            that is gone (a disallowed goal renumbers the team's later goals
            into its place) and is retracted in its turn;
          - an announced goal that stays missing for
            RETRACT_AFTER_MISSING_POLLS polls: reported gone;
          - a new goal whose period and clock come before a goal already
            known and still listed: held for INSERTED_GOAL_HOLD_POLLS polls
            under a ("held", event id) key that holds no ids, then announced
            if still listed; one that leaves while held is never announced;
          - a new goal at the score an announced goal was renumbered away
            from, after the announced one left the feed: the same correction
            as a new scorer at an unchanged score, so nothing is retracted;
          - a new goal of a posted goal's team, in its period and near its clock, after the posted one left the feed,
            at another running score (another goal was out of the feed at the time): the same correction, so
            nothing is retracted;
          - new goals while the listed running scores disagree: held for
            CONTRADICTION_HOLD_POLLS polls under a ("disagree",) key that
            holds no ids, then announced as usual; one that leaves while
            held is never announced;
          - a new goal with the scorer, team and period of a posted goal that
            is still listed, within SAME_SCORER_CLOCK_SECONDS of its clock:
            held for SAME_SCORER_HOLD_POLLS polls under a ("copy", event id)
            key that holds no ids, then announced if still listed; one that
            leaves while held is never announced.
        New goals come back in play order across both teams."""
        record = {key: dict(rec, ids=list(rec["ids"])) for key, rec in announced.items()}
        by_key = {}
        goals = self._all_real_goals(pbp)
        for goal in goals:
            by_key.setdefault(self._goal_key(goal), []).append(goal)

        disagree = self._disagreement(pbp, record, goals, seed)
        listed_ids = {play.get("eventId") for plays in by_key.values() for play in plays} - {None}
        new, gone = [], []
        for key, plays in by_key.items():
            ids = [i for i in (play.get("eventId") for play in plays) if i is not None]
            rec = record.get(key)
            if rec is not None and rec["retracted"]:
                rec = None  # a retracted goal that returns, or a later goal at this score, is new
            if rec is not None and rec["ids"] and any(i in rec["ids"] for i in ids):
                for play, other in self._returning_elsewhere(record, key, plays, rec["ids"]):
                    print(f"NHL: game {pbp.get('id')}: event {play.get('eventId')} listed at {self._key_text(key)} "
                          f"has the scorer, period and clock of goal {self._key_text(other)}, not taking it into "
                          f"this goal's record")
                    ids.remove(play.get("eventId"))
            if rec is not None and (not ids or not rec["ids"] or any(i in rec["ids"] for i in ids)):
                # Journal lines so the server log shows when a repeat was ignored.
                if rec["missing"]:
                    print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} is back after "
                          f"{rec['missing']} missed poll(s), not announced again")
                extra = [i for i in ids if i not in rec["ids"]]
                if extra and rec["ids"]:
                    print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} listed again as "
                          f"event {extra}, not announced again")
                rec["ids"] += [i for i in ids if i not in rec["ids"]]
                rec["missing"] = 0
                continue
            moved = next((k for k, r in record.items()
                          if k != key and not r["retracted"] and any(i in r["ids"] for i in ids)), None)
            if moved is not None:
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(moved)} is now "
                      f"{self._key_text(key)}, not announced again")
                displaced = record.get(key)
                record[key] = record.pop(moved)  # renumbered: same goal under a new key
                record[key]["ids"] += [i for i in ids if i not in record[key]["ids"]]
                record[key]["missing"] = 0
                record[key]["moved_from"] = moved
                if displaced is not None and not displaced["retracted"]:
                    # The goal that used to have this score is the one that is gone (a
                    # disallowed goal renumbers the team's later goals into its place):
                    # keep it under a key no play can have, so it counts as missing and
                    # is retracted after the usual wait.
                    record[("displaced", *displaced["ids"])] = displaced
                continue
            before = announced.get(key)  # as it was when the poll began, whatever the order the plays are met in
            if before is not None and not before["retracted"] and ids and any(i in listed_ids for i in before["ids"]):
                # A different goal at the score of an announced one, while the announced one is still in the feed
                # (listed under another score): not the replacement of a wrongly named first entry (that one would
                # be gone) but a second listing of the same goal, or a goal the feed inserted before it (2026-10-29:
                # one overtime goal went out as three lines, one of them with a score that never existed, #68).
                # Held for now: if the announced goal moves on, this one is announced at the next poll that finds
                # it alone at its score; if the two are listed at one score it is the same goal.
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} also listed as event {ids} while "
                      f"event {before['ids']} is listed under another score, not announcing it yet")
                continue
            twin = None if rec is not None else self._announced_twin(record, key, plays[0])
            if twin is not None:
                # The feed listed an announced goal again under a new id at another running score (2026-11-21: a
                # 1-3 copy next to the real 1-2, which then left while the copy moved down to 1-2, #92). While the
                # first entry is listed the copy is held; once it is gone the copy is that goal under a new key.
                if any(i in listed_ids for i in record[twin]["ids"]):
                    print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} has the scorer, "
                          f"period and clock of goal {self._key_text(twin)}, which is still listed, not announcing it")
                    continue
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(twin)} is now {self._key_text(key)} as event "
                      f"{ids}, same scorer, period and clock, not announced again")
                record[key] = record.pop(twin)
                record[key]["ids"] += [i for i in ids if i not in record[key]["ids"]]
                record[key]["missing"] = 0
                continue
            posted = rec["posted"] if rec is not None else None
            if posted is not None and ids and self._same_goal_rekeyed(plays[0], posted):
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} is now event {ids}, "
                      f"same scorer and period, not announced again")
                rec["ids"] += [i for i in ids if i not in rec["ids"]]
                rec["missing"] = 0
                continue
            if disagree is not None and ids:
                if disagree["polls"] <= self.CONTRADICTION_HOLD_POLLS:
                    if not any(i in disagree["held"] for i in ids):
                        print(f"NHL: game {pbp.get('id')}: the feed's running scores disagree, holding goal "
                              f"{self._key_text(key)} as event {ids} up to {self.CONTRADICTION_HOLD_POLLS} poll(s)")
                    disagree["held"] = (*disagree["held"], *(i for i in ids if i not in disagree["held"]))
                    continue
                print(f"NHL: game {pbp.get('id')}: the feed's running scores still disagree after "
                      f"{self.CONTRADICTION_HOLD_POLLS} poll(s), announcing goal {self._key_text(key)} as event {ids}")
            if not seed and ids and self._listed_before_known(announced, plays[0], by_key):
                held_key = next((k for k in record if k[0] == "held" and k[1] in ids), ("held", ids[0]))
                polls = record.get(held_key, {}).get("polls", 0) + 1
                if polls <= self.INSERTED_GOAL_HOLD_POLLS:
                    if polls == 1:
                        print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} is listed before "
                              f"a goal already known, holding it up to {self.INSERTED_GOAL_HOLD_POLLS} poll(s)")
                    record[held_key] = dict(self._new_record([], None), polls=polls)
                    continue
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} is still listed after "
                      f"{self.INSERTED_GOAL_HOLD_POLLS} poll(s) on hold, announcing it")
                record.pop(held_key, None)
            copy_of = None if seed or rec is not None or not ids else self._scorer_listed_nearby(record, key, plays[0],
                                                                                                listed_ids)
            if copy_of is not None:
                copy_key = next((k for k in record if k[0] == "copy" and k[1] in ids), ("copy", ids[0]))
                polls = record.get(copy_key, {}).get("polls", 0) + 1
                if polls <= self.SAME_SCORER_HOLD_POLLS:
                    if polls == 1:
                        print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} has the scorer "
                              f"and period of goal {self._key_text(copy_of)}, which is still listed, holding it up to "
                              f"{self.SAME_SCORER_HOLD_POLLS} poll(s)")
                    record[copy_key] = dict(self._new_record([], None), polls=polls)
                    continue
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} is still listed after "
                      f"{self.SAME_SCORER_HOLD_POLLS} poll(s) held as a possible copy, announcing it")
                record.pop(copy_key, None)
            # A retracted goal back in the feed is that goal, not a corrected scorer of a goal that left (#136).
            back = self._known_as_another_goal(record, key, plays[0])
            returning = back is not None and record[back]["retracted"]
            replaced = None if seed or returning else self._replaced_after_move(pbp, record, key, listed_ids)
            if replaced is not None:
                posted = record.pop(replaced)["posted"]
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} replaces goal "
                      f"{posted['label']} by {posted['scorer_name']}, which moved to {self._key_text(replaced)} "
                      f"and left the feed, not retracting it")
            nearby = None if seed or returning or replaced is not None else self._replaced_nearby(
                pbp, record, key, plays[0], listed_ids)
            if nearby is not None:
                posted = record.pop(nearby)["posted"]
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} replaces goal "
                      f"{posted['label']} by {posted['scorer_name']}, which left the feed, same team and period, "
                      f"not retracting it")
            entry = self._entry_to_announce(plays)
            info = None if seed else self._posted_info(pbp, entry)
            if info is not None and rec is not None and rec["posted"] is not None:
                old = rec["posted"]
                print(f"NHL: game {pbp.get('id')}: goal {self._key_text(key)} as event {ids} replaces goal "
                      f"{old['label']} by {old['scorer_name']} at the same score, announcing the new entry: "
                      f"{info['label']} by {info['scorer_name']}")
            new.append(entry)
            record[key] = self._new_record(ids, info)

        # A feed with no plays at all, or with no goals while two or more announced
        # ones are missing, looks like a broken response, not a run of disallowed
        # goals (those leave one at a time): do not count it against the goals.
        missing = [r for k, r in record.items() if k not in by_key and r["posted"] is not None and not r["retracted"]]
        broken = not (pbp.get("plays") or []) or (not by_key and len(missing) >= 2)
        if broken and missing:
            print(f"NHL: game {pbp.get('id')}: the feed shows no goal for {len(missing)} announced "
                  f"one(s), not counting this poll as a miss")
        for key, rec in record.items():
            if key in by_key or rec["posted"] is None or rec["retracted"] or broken:
                continue
            rec["missing"] += 1
            if rec["missing"] < self.RETRACT_AFTER_MISSING_POLLS:
                continue
            if (rec["missing"] < self.RETRACT_AFTER_MISSING_POLLS + self.REASON_WAIT_POLLS
                    and self._retraction_reason(pbp, rec["posted"]) is None):
                if rec["missing"] == self.RETRACT_AFTER_MISSING_POLLS:
                    posted = rec["posted"]
                    print(f"NHL: game {pbp.get('id')}: goal {posted['label']} by {posted['scorer_name']} is gone, "
                          f"no reason in the feed yet, waiting up to {self.REASON_WAIT_POLLS} more poll(s)")
                continue
            rec["retracted"] = True
            gone.append(rec["posted"])

        holds = ("held", "copy")
        known_ids = {i for k, r in record.items() if k[0] not in holds for i in r["ids"]}
        for key in [k for k in record if k[0] in holds and (k[1] not in listed_ids or k[1] in known_ids)]:
            held = record.pop(key)
            if key[1] not in listed_ids:
                what = "held goal" if key[0] == "held" else "goal held as a possible copy,"
                print(f"NHL: game {pbp.get('id')}: {what} event {key[1]} left the feed after {held['polls']} "
                      f"poll(s), never announced")

        position = {id(play): index for index, play in enumerate(pbp.get("plays") or [])}
        return sorted(new, key=lambda goal: position[id(goal)]), gone, record

    DISAGREE_KEY = ("disagree",)

    def _disagreement(self, pbp, record, goals, seed):
        """This poll's hold record (moved into `record` under DISAGREE_KEY, its poll count raised) while the feed's
        running scores disagree, else None, with a journal line when a disagreement that held goals is over."""
        previous = record.pop(self.DISAGREE_KEY, None)
        if seed or self._running_scores_agree(goals):
            if previous is not None and previous["held"]:
                print(f"NHL: game {pbp.get('id')}: the feed's running scores agree again after "
                      f"{previous['polls']} poll(s)")
            return None
        current = previous or dict(self._new_record([], None), polls=0, held=())
        current["polls"] += 1
        record[self.DISAGREE_KEY] = current
        return current

    def _running_scores_agree(self, goals) -> bool:
        """Whether no listed goal's running score is lower, for either team, than that of a goal before it in period
        and clock order. Scores only go up, so a goal the later goals' scores leave out is in doubt (#47). Goals with
        no clock or no running score (shootout goals among them) are left out."""
        timed = []
        for goal in goals:
            details = goal.get("details") or {}
            home, away = details.get("homeScore"), details.get("awayScore")
            moment = self._goal_moment(goal)
            if moment is not None and isinstance(home, int) and isinstance(away, int):
                timed.append((moment, home, away))
        timed.sort(key=lambda entry: entry[0])
        return all(b[1] >= a[1] and b[2] >= a[2] for a, b in zip(timed, timed[1:]))

    def _goal_moment(self, goal):
        """(period number, seconds into it) of a non-shootout goal, or None."""
        period = goal.get("periodDescriptor") or {}
        seconds = self._clock_seconds(goal.get("timeInPeriod"))
        if period.get("periodType") == "SO" or not isinstance(period.get("number"), int) or seconds is None:
            return None
        return period["number"], seconds

    def _entry_to_announce(self, plays):
        """Which of a new goal's entries at one running score to announce: the one with the latest period and
        clock, the first listed on a tie or when none has a clock. In every doubly listed goal the probes saw
        (four, to 2026-11-27) the entry with the earlier clock was the one the feed removed, and twice the bot
        had announced it, naming a scorer the goal never had (#95, #99)."""
        timed = [play for play in plays if self._goal_moment(play) is not None]
        return max(timed, key=self._goal_moment) if timed else plays[0]

    def _replaced_after_move(self, pbp, record, key, listed_ids):
        """The key of a posted goal that a new goal at `key` replaces, or None: one renumbered away from `key` that
        has since left the feed, not yet retracted, with no challenge near it. That is the feed correcting the
        scorer with a new entry, shown for a poll before it had a scorer (2026-12-02: the new entry pushed the
        announced goal to the next score, then the announced entry left, #112), not a disallowed goal."""
        for other, rec in record.items():
            if (rec.get("moved_from") == key and rec["posted"] is not None and not rec["retracted"]
                    and not any(i in listed_ids for i in rec["ids"])
                    and self._retraction_reason(pbp, rec["posted"]) is None):
                return other
        return None

    def _replaced_nearby(self, pbp, record, key, goal, listed_ids):
        """The key of a posted goal that a new goal at `key` replaces, or None: one of the same team, in the same
        period and within CORRECTED_GOAL_CLOCK_SECONDS of its clock, that has left the feed, not yet retracted, with
        no challenge near it. That is the feed correcting the scorer with a new entry while another goal was out of
        the feed, so the new entry came in at another running score (2026-12-10: Carlsson at 3-3, then Gauthier at
        2-3 while Montréal's 3-2 goal was away, #112), not a disallowed goal."""
        period = (goal.get("periodDescriptor") or {}).get("number")
        clock = self._clock_seconds(goal.get("timeInPeriod"))
        if clock is None or key[0] != "score":
            return None
        for other, rec in record.items():
            posted = rec["posted"]
            if other == key or other[0] != "score" or other[1] != key[1] or rec["retracted"] or posted is None:
                continue
            posted_clock = self._clock_seconds(posted.get("clock"))
            if (posted["period"] == period and posted_clock is not None
                    and abs(posted_clock - clock) <= self.CORRECTED_GOAL_CLOCK_SECONDS
                    and not any(i in listed_ids for i in rec["ids"])
                    and self._retraction_reason(pbp, posted) is None):
                return other
        return None

    def _listed_before_known(self, announced, goal, by_key) -> bool:
        """Whether this goal's period and clock come before those of a goal known when the poll began (announced
        or seeded, not retracted) that is still listed: the feed inserting a goal under goals it already had."""
        moment = self._goal_moment(goal)
        if moment is None:
            return False
        known = {i for rec in announced.values() if not rec["retracted"] for i in rec["ids"]}
        for plays in by_key.values():
            for play in plays:
                if play.get("eventId") in known:
                    other = self._goal_moment(play)
                    if other is not None and moment < other:
                        return True
        return False

    @staticmethod
    def _same_goal_rekeyed(goal, posted) -> bool:
        """The feed re-listed a posted goal under a new event id (confirmed live:
        the clock a second earlier, the assists filled in): same scorer, same
        period. A different scorer is a correction and is announced."""
        scorer = (goal.get("details") or {}).get("scoringPlayerId")
        period = (goal.get("periodDescriptor") or {}).get("number")
        return scorer is not None and scorer == posted["scorer"] and period == posted["period"]

    def _announced_twin(self, record, key, goal):
        """The key of a posted goal of the same team at another running score with this goal's scorer, period and
        clock (within SAME_GOAL_CLOCK_SECONDS), or None: the same goal listed again, since one player cannot score
        twice within seconds (a faceoff follows every goal)."""
        details = goal.get("details") or {}
        scorer = details.get("scoringPlayerId")
        period = (goal.get("periodDescriptor") or {}).get("number")
        clock = self._clock_seconds(goal.get("timeInPeriod"))
        if scorer is None or clock is None or key[0] != "score":
            return None
        for other, rec in record.items():
            posted = rec["posted"]
            if other == key or other[0] != "score" or other[1] != key[1] or rec["retracted"] or posted is None:
                continue
            posted_clock = self._clock_seconds(posted.get("clock"))
            if (posted["scorer"] == scorer and posted["period"] == period and posted_clock is not None
                    and abs(posted_clock - clock) <= self.SAME_GOAL_CLOCK_SECONDS):
                return other
        return None

    def _returning_elsewhere(self, record, key, plays, known_ids):
        """[(play, other key)] for the plays at `key` with an event id the record there does not hold, that are
        another posted goal by scorer, period and clock (_known_as_another_goal)."""
        pairs = []
        for play in plays:
            if play.get("eventId") is None or play.get("eventId") in known_ids:
                continue
            other = self._known_as_another_goal(record, key, play)
            if other is not None:
                pairs.append((play, other))
        return pairs

    def _known_as_another_goal(self, record, key, goal):
        """The key of another posted goal, retracted ones included, with this goal's scorer, period and clock (within
        SAME_GOAL_CLOCK_SECONDS), or None. An entry like that, listed at the score of the record under `key`, is that
        other goal back in the feed, not a second listing of the record's goal (2026-12-20: a retracted goal came
        back at the score of a later goal renumbered into its place, and its id went into the later goal's record,
        #136)."""
        details = goal.get("details") or {}
        scorer = details.get("scoringPlayerId")
        period = (goal.get("periodDescriptor") or {}).get("number")
        clock = self._clock_seconds(goal.get("timeInPeriod"))
        if scorer is None or clock is None:
            return None
        for other, rec in record.items():
            posted = rec["posted"]
            if other == key or posted is None:
                continue
            posted_clock = self._clock_seconds(posted.get("clock"))
            if (posted["scorer"] == scorer and posted["period"] == period and posted_clock is not None
                    and abs(posted_clock - clock) <= self.SAME_GOAL_CLOCK_SECONDS):
                return other
        return None

    def _scorer_listed_nearby(self, record, key, goal, listed_ids):
        """The key of a posted goal of the same team at another running score with this goal's scorer and period,
        within SAME_SCORER_CLOCK_SECONDS of its clock, that is still listed, or None: possibly the same goal listed
        again with another clock (2026-12-17: 63 s later, for one poll, #135), possibly the player's second goal."""
        details = goal.get("details") or {}
        scorer = details.get("scoringPlayerId")
        period = (goal.get("periodDescriptor") or {}).get("number")
        clock = self._clock_seconds(goal.get("timeInPeriod"))
        if scorer is None or clock is None or key[0] != "score":
            return None
        for other, rec in record.items():
            posted = rec["posted"]
            if other == key or other[0] != "score" or other[1] != key[1] or rec["retracted"] or posted is None:
                continue
            posted_clock = self._clock_seconds(posted.get("clock"))
            if (posted["scorer"] == scorer and posted["period"] == period and posted_clock is not None
                    and abs(posted_clock - clock) <= self.SAME_SCORER_CLOCK_SECONDS
                    and any(i in listed_ids for i in rec["ids"])):
                return other
        return None

    def _key_text(self, key) -> str:
        if key[0] == "score":
            return f"(team {key[1]}, {key[2]}-{key[3]})"
        return "(" + ", ".join(str(part) for part in key) + ")"

    def _posted_info(self, pbp, goal) -> dict:
        """What the announcement said about a goal, kept so a later poll can
        retract it (and, later, correct it)."""
        details = goal.get("details") or {}
        home = pbp.get("homeTeam") or {}
        team = self._team_name(home if details.get("eventOwnerTeamId") == home.get("id") else pbp.get("awayTeam") or {})
        clock = goal.get("timeInPeriod") or ""
        period = goal.get("periodDescriptor") or {}
        return {
            "team": team,
            "scorer": details.get("scoringPlayerId"),
            "scorer_name": self._resolve_player_name(pbp, details.get("scoringPlayerId")),
            "assists": [details.get(f"assist{n}PlayerId") for n in (1, 2) if details.get(f"assist{n}PlayerId")],
            "period": period.get("number"),
            "clock": clock,
            "label": f"{clock} {self._period_label(period)}".strip(),
        }

    def _announce_new_goals(self, irc_bot, channel, pbp, announced) -> dict:
        """Retracts the goals that are gone, announces the goals not
        announced yet, and returns the updated record to store."""
        new, gone, record = self._resolve_goals(pbp, announced)
        for posted in gone:
            print(f"NHL: retracting goal {posted['label']} by {posted['scorer_name']} in {channel}")
            self._safe_send(irc_bot, channel, self._format_retraction(pbp, posted))
        for goal in new:
            self._safe_send(irc_bot, channel, self._format_goal(pbp, goal))
        return record

    def _format_retraction(self, pbp, posted) -> str:
        home = self._team_name(pbp.get("homeTeam") or {})
        away = self._team_name(pbp.get("awayTeam") or {})
        home_score, away_score = self._current_score(pbp)
        reason = self._retraction_reason(pbp, posted)
        why = f" ({reason})" if reason else ""
        # Same shape as the GOAL: line (score, then clock and period). An earlier
        # "the 11:47 3rd goal by ..." was read as "the 3rd goal" - the 3rd is the period.
        when = f" {posted['label']}" if posted.get("label") else ""
        return (
            f"{self.NO_GOAL_PREFIX} {BOLD}{home} {home_score}-{away_score} {away}{RESET}{when}"
            f" | {posted['scorer_name']} ({posted['team']}) was disallowed{why}"
        )

    def _retraction_reason(self, pbp, posted):
        return self._challenge_reason(pbp, posted.get("period"), self._clock_seconds(posted.get("clock")))

    def _current_score(self, pbp) -> tuple:
        """The score as the remaining goals show it: the running score of the
        last real goal, 0-0 with none; the header score if that goal has no
        running score."""
        goals = self._all_real_goals(pbp)
        if not goals:
            return 0, 0
        details = goals[-1].get("details") or {}
        home, away = details.get("homeScore"), details.get("awayScore")
        if isinstance(home, int) and isinstance(away, int):
            return home, away
        return (pbp.get("homeTeam") or {}).get("score", "?"), (pbp.get("awayTeam") or {}).get("score", "?")

    def _clock_seconds(self, clock):
        try:
            minutes, seconds = str(clock).split(":")
            return int(minutes) * 60 + int(seconds)
        except (ValueError, TypeError):
            return None

    def _challenge_reason(self, pbp, period, seconds):
        """Why a goal was taken off, from the stoppage the feed records near it - a coach's challenge (the code
        "chlg-..." in its reason or in its secondary reason), or a video review (a referee stoppage whose
        secondary reason is "video-review"; 2026-10-14: the feed held that and no challenge entry for a goal
        that was taken off) - (its clock is where play was stopped,
        which can be up to half a minute before the goal), or None. A challenge that failed is followed by a
        bench penalty and the goal stands, so such a stoppage is not an explanation. The nearest stoppage
        wins."""
        if seconds is None:
            return None
        plays = pbp.get("plays") or []
        best = None
        for index, play in enumerate(plays):
            if play.get("typeDescKey") != "stoppage":
                continue
            details = play.get("details") or {}
            # The challenge code is usually in "reason", but on 2026-10-15 a stoppage had the generic
            # "referee-or-linesman" there and "chlg-vis-off-side" only in "secondaryReason" (#59).
            code = next((r for r in (details.get("reason"), details.get("secondaryReason"))
                         if (r or "").startswith("chlg")), None)
            challenge = code is not None
            if not challenge and details.get("secondaryReason") != self.VIDEO_REVIEW:
                continue
            if (play.get("periodDescriptor") or {}).get("number") != period:
                continue
            at = self._clock_seconds(play.get("timeInPeriod"))
            if at is None or not (seconds - self.CHALLENGE_WINDOW_BEFORE_SECONDS <= at <= seconds + self.CHALLENGE_WINDOW_AFTER_SECONDS):
                continue
            if challenge and any(p.get("typeDescKey") == "penalty"
                                 and (p.get("details") or {}).get("descKey") == "delaying-game-unsuccessful-challenge"
                                 for p in plays[index + 1:index + 5]):
                continue
            if best is None or abs(at - seconds) < best[0]:
                text = (next((t for fragment, t in self.CHALLENGE_REASONS if fragment in code), "challenge")
                        if challenge else "video review")
                best = (abs(at - seconds), text)
        return best[1] if best else None
