"""tools/journal_report.py: the journal parser. Synthetic journal lines for each case, plus
round trips through the bot's own message builders so a changed wording breaks a test here."""
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import journal_report as jr  # noqa: E402
from irc_format import BOLD, GREEN, ORANGE, RED, RESET  # noqa: E402

YEAR = 2026


def line(time, msg, day="07", host="host-a", proc="python3[100]"):
    return f"Oct {day} {time} {host} {proc}: {msg}"


def sent(time, channel, text, **kw):
    return line(time, f"> PRIVMSG {channel} :{text}", **kw)


def goal_text(home, h, a, away, clock, period, team, rest):
    return f"{BOLD}{GREEN}GOAL:{RESET} {BOLD}{home} {h}-{a} {away}{RESET} {clock} {period} | {team} — {rest}"


def nogoal_text(home, h, a, away, clock, period, scorer, team, reason=None):
    why = f" ({reason})" if reason else ""
    return (f"{BOLD}{RED}NO GOAL:{RESET} {BOLD}{home} {h}-{a} {away}{RESET} {clock} {period} | "
            f"{scorer} ({team}) was disallowed{why}")


def final_text(home, h, a, away, ot=None, att=None):
    return (f"{BOLD}{ORANGE}FINAL:{RESET} {home} {h}-{a} {away}" + (f" ({ot})" if ot else "")
            + (f" | Yleisöä: {att}" if att else ""))


def report(*lines):
    return jr.build_report(jr.parse_journal(list(lines), YEAR))


CH = "#chan"
GOAL1 = sent("01:00:00", CH, goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann (assists: Bo Bee)"))


class TestStripAndScrub:
    def test_bold_colour_and_reset_codes_are_removed(self):
        assert jr.strip_irc(f"{BOLD}{ORANGE}FINAL:{RESET} A 1-0 B") == "FINAL: A 1-0 B"

    def test_a_colour_with_a_background_is_removed_whole(self):
        assert jr.strip_irc("\x0304,01red\x0f on black") == "red on black"

    def test_home_paths_addresses_and_user_at_host_are_scrubbed(self):
        text = jr.scrub('File "/home/someone/git/x.py" from 192.0.2.40 by nick!uid@host.example.net')
        assert "someone" not in text and "192.0.2.40" not in text and "host.example.net" not in text
        assert "/home/<user>" in text and "<ip>" in text and "<user@host>" in text


class TestParseLine:
    def test_colour_digits_left_over_from_a_lossy_copy_are_dropped(self):
        for label, text in (("final", "07FINAL: Reds 5-3 Blues"), ("nogoal", "04NO GOAL: Reds 4-1 Blues 06:08 2nd | A B (Reds) was disallowed"),
                            ("goal", "03GOAL: Reds 1-0 Blues 05:00 1st | Reds \u2014 A B")):
            assert jr.parse_line(sent("01:00:00", CH, text), YEAR)["kind"] == label

    def test_the_bots_own_goal_line_is_parsed(self):
        e = jr.parse_line(sent("01:02:03", CH, goal_text("Reds", 2, 1, "Blues", "07:12", "2nd", "Reds",
                                                          "Alice Ann (PP) (assists: Bo Bee, Cy Cee)")), YEAR)
        assert (e["kind"], e["channel"], e["home"], e["away"], e["h"], e["a"]) == ("goal", CH, "Reds", "Blues", 2, 1)
        assert (e["clock"], e["period"], e["scorer"], e["assists"], e["tags"]) == ("07:12", "2nd", "Alice Ann", True, ["PP"])
        assert (e["ts"].year, e["ts"].month, e["ts"].day, e["ts"].hour) == (YEAR, 10, 7, 1)

    def test_a_shootout_goal_with_its_tally_instead_of_a_clock(self):
        text = f"{BOLD}{GREEN}GOAL:{RESET} {BOLD}Reds 2-2 Blues Penguins{RESET} SO 1-0 | Reds \u2014 Alice Ann"
        e = jr.parse_line(sent("01:00:00", CH, text), YEAR)
        assert (e["kind"], e["home"], e["away"], e["h"], e["a"]) == ("goal", "Reds", "Blues Penguins", 2, 2)
        assert (e["period"], e["clock"], e["shootout"], e["scorer"]) == ("SO", None, (1, 0), "Alice Ann")

    def test_an_ordinary_goal_has_no_shootout_tally(self):
        assert jr.parse_line(GOAL1, YEAR)["shootout"] is None

    def test_a_goal_without_assists_or_tags(self):
        e = jr.parse_line(sent("01:00:00", CH, goal_text("Reds", 1, 0, "Blues", "04:38", "OT", "Reds", "Alice Ann")), YEAR)
        assert (e["scorer"], e["assists"], e["tags"], e["period"]) == ("Alice Ann", False, [], "OT")

    def test_team_names_with_hyphens_and_accents(self):
        e = jr.parse_line(sent("01:00:00", CH, goal_text("Kärpät", 6, 2, "K-Espoo", "17:25", "2nd", "Kärpät",
                                                          "Rasmus Rissanen")), YEAR)
        assert (e["home"], e["away"], e["h"], e["a"]) == ("Kärpät", "K-Espoo", 6, 2)

    def test_no_goal_in_the_current_wording(self):
        e = jr.parse_line(sent("01:00:00", CH, nogoal_text("Reds", 4, 4, "Blues", "11:47", "3rd", "Alice Ann", "Reds",
                                                            "offside challenge")), YEAR)
        assert (e["kind"], e["clock"], e["period"], e["scorer"], e["reason"]) == \
            ("nogoal", "11:47", "3rd", "Alice Ann", "offside challenge")
        assert (e["h"], e["a"]) == (4, 4)

    def test_no_goal_without_a_reason(self):
        e = jr.parse_line(sent("01:00:00", CH, nogoal_text("Reds", 4, 1, "Blues", "06:08", "2nd", "Alice Ann", "Reds")), YEAR)
        assert e["reason"] is None

    def test_no_goal_in_the_old_wording_still_parses(self):
        text = (f"{BOLD}{RED}NO GOAL:{RESET} {BOLD}Reds 4-1 Blues{RESET} | the 06:08 2nd goal by Alice Ann (Reds) "
                "was disallowed (offside challenge)")
        e = jr.parse_line(sent("01:00:00", CH, text), YEAR)
        assert (e["kind"], e["clock"], e["period"], e["scorer"], e["reason"]) == \
            ("nogoal", "06:08", "2nd", "Alice Ann", "offside challenge")

    @pytest.mark.parametrize("text, ot, att", [
        (final_text("Reds", 5, 3, "Blues"), None, None),
        (final_text("Reds", 3, 2, "Blues", ot="OT", att=18792), "OT", 18792),
        (final_text("Reds", 3, 2, "Blues", ot="SO"), "SO", None),
    ])
    def test_final_variants(self, text, ot, att):
        e = jr.parse_line(sent("01:00:00", CH, text), YEAR)
        assert (e["kind"], e["ot"], e["att"]) == ("final", ot, att)

    def test_the_results_list_counts_its_games_and_figures(self):
        text = "NHL results 7.10.: TOR 5-4 NSH (OT) (18792), MTL 4-6 CAR (20962), NJD 3-5 UTA, BUF 3-2 MIN (OT) (19070)"
        e = jr.parse_line(sent("01:00:00", CH, text), YEAR)
        assert (e["kind"], e["games"], e["with_figure"]) == ("results", 4, 3)

    def test_the_results_list_with_each_match_in_bold_counts_the_same(self):
        text = (f"NHL results 7.10.: {BOLD}TOR 5-4 NSH{BOLD} (OT) (18792), {BOLD}MTL 4-6 CAR{BOLD} (20962), "
                f"{BOLD}NJD 3-5 UTA{BOLD}, {BOLD}BUF 3-2 MIN{BOLD} (OT) (19070)")
        e = jr.parse_line(sent("01:00:00", CH, text), YEAR)
        assert (e["kind"], e["games"], e["with_figure"]) == ("results", 4, 3)

    def test_the_all_finished_message(self):
        e = jr.parse_line(sent("01:00:00", CH, "All of today's Liiga games have finished. Live tracking stopped."), YEAR)
        assert (e["kind"], e["sport"]) == ("finished", "Liiga")

    @pytest.mark.parametrize("msg, kind", [
        ("NHL: retracting goal 06:08 2nd by Alice Ann in #chan", "retract"),
        ("NHL: game 45: goal (team 12, 3-5) is back after 2 missed poll(s), not announced again", "back"),
        ("NHL: game 45: goal (team 12, 3-5) listed again as event [7], not announced again", "listed_again"),
        ("NHL: game 45: goal (team 12, 3-5) is now (team 12, 2-5), not announced again", "renumbered"),
        ("NHL: game 45: the feed shows no goal for 2 announced one(s), not counting this poll as a miss", "guard"),
        ("NHL: game 45: attendance 17583 found 151 s after the FINAL line", "found"),
        ("NHL: game 45: the play-by-play header says 2-2 REG at FINAL, the score endpoint says 3-2 OT; using the endpoint's",
         "disagree"),
        ("NHL: game 45: no result from the score endpoint for the FINAL line, using the play-by-play header", "no_endpoint"),
        ("Liiga: game 7: Jokerit: announced goals missing from the feed 0 -> 1", "liiga_missing"),
        ("==== BOT STARTED pid=123 ====", "start"),
        ("DISCONNECTED: server closed the connection (EOF)", "disconnect"),
    ])
    def test_the_bots_own_prints(self, msg, kind):
        assert jr.parse_line(line("01:00:00", msg), YEAR)["kind"] == kind

    def test_an_error_print_is_kept_but_scrubbed(self):
        e = jr.parse_line(line("01:00:00", 'NHL API score request failed for date=2026-10-07: 192.0.2.3 /home/svc/x'), YEAR)
        assert e["kind"] == "error" and "192.0.2.3" not in e["text"] and "/home/svc" not in e["text"]

    def test_incoming_chat_is_ignored_even_when_it_looks_like_a_bot_line_or_an_error(self):
        chat = line("01:00:00", f"< :nick!uid@host.example PRIVMSG {CH} :" + goal_text("A", 1, 0, "B", "01:00", "1st", "A", "X Y"))
        error = line("01:00:00", f"< :nick!uid@host.example PRIVMSG {CH} :this is an error")
        assert jr.parse_line(chat, YEAR) is None and jr.parse_line(error, YEAR) is None

    def test_other_commands_replies_and_other_noise_are_ignored(self):
        assert jr.parse_line(sent("01:00:00", CH, "Current weather in Austin: Sunny, 29 C"), YEAR) is None
        assert jr.parse_line(line("01:00:00", "Responding to PING from irc.example.org"), YEAR) is None
        assert jr.parse_line("not a journal line", YEAR) is None
        assert jr.parse_line(line("01:00:00", "> PONG irc.example.org"), YEAR) is None

    def test_host_and_process_id_never_reach_the_entry(self):
        e = jr.parse_line(GOAL1, YEAR)
        assert "host-a" not in repr(e) and "python3" not in repr(e)


class TestAnomalies:
    def test_a_duplicate_goal_line_is_flagged(self):
        r = report(GOAL1, sent("01:00:05", CH, goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann")))
        assert any("duplicate GOAL line" in a for a in r["anomalies"])

    def test_two_different_goals_are_not_duplicates(self):
        r = report(GOAL1, sent("01:10:00", CH, goal_text("Reds", 2, 0, "Blues", "09:00", "1st", "Reds", "Alice Ann")),
                   sent("01:50:00", CH, final_text("Reds", 2, 0, "Blues", att=1000)))
        assert r["anomalies"] == []

    def test_a_retracted_goal_that_returns_is_flagged_as_reinstated_with_the_gap(self):
        def g(t):
            return sent(t, CH, goal_text("Reds", 4, 2, "Blues", "06:08", "2nd", "Blues", "Alice Ann (PP)"))
        r = report(g("01:13:43"), sent("01:27:13", CH, nogoal_text("Reds", 4, 1, "Blues", "06:08", "2nd", "Alice Ann", "Blues")),
                   g("02:16:54"))
        assert any("retracted and announced again 49 min 41 s later (reinstated)" in a for a in r["anomalies"])
        assert not any("duplicate" in a for a in r["anomalies"])

    def test_a_no_goal_without_a_reason_is_flagged_and_one_with_a_reason_is_not(self):
        first = sent("01:00:00", CH, goal_text("Reds", 1, 0, "Blues", "05:25", "3rd", "Reds", "Alice Ann"))
        no_reason = sent("01:02:00", CH, nogoal_text("Reds", 0, 0, "Blues", "05:25", "3rd", "Alice Ann", "Reds"))
        with_reason = sent("01:02:00", CH, nogoal_text("Reds", 0, 0, "Blues", "05:25", "3rd", "Alice Ann", "Reds", "offside challenge"))
        assert any("without a reason" in a for a in report(first, no_reason)["anomalies"])
        assert not any("without a reason" in a for a in report(first, with_reason)["anomalies"])

    def test_a_final_that_differs_from_the_last_goal_is_flagged(self):
        r = report(GOAL1, sent("01:50:00", CH, final_text("Reds", 2, 0, "Blues", att=1000)))
        assert any("FINAL 2-0 but the last GOAL line said 1-0" in a for a in r["anomalies"])

    def test_a_matching_final_is_fine_and_a_shootout_final_is_not_compared(self):
        assert report(GOAL1, sent("01:50:00", CH, final_text("Reds", 1, 0, "Blues", att=1000)))["anomalies"] == []
        assert report(GOAL1, sent("01:50:00", CH, final_text("Reds", 2, 1, "Blues", ot="SO", att=1000)))["anomalies"] == []

    def test_the_last_no_goal_scores_is_what_the_final_is_compared_with(self):
        second = sent("01:05:00", CH, goal_text("Reds", 2, 0, "Blues", "09:00", "1st", "Reds", "Bo Bee"))
        r = report(GOAL1, second, sent("01:10:00", CH, nogoal_text("Reds", 1, 0, "Blues", "09:00", "1st", "Bo Bee", "Reds", "x")),
                   sent("01:50:00", CH, final_text("Reds", 1, 0, "Blues", att=1000)))
        assert r["anomalies"] == []

    def test_goals_without_a_final_are_flagged(self):
        assert any("no FINAL line" in a for a in report(GOAL1)["anomalies"])

    def test_errors_become_anomalies(self):
        r = report(GOAL1, line("01:05:00", "NHL API score request failed for date=2026-10-07: timeout"))
        assert any("score request failed" in a for a in r["anomalies"])


class TestAttendance:
    FINAL_A = sent("01:42:26", "#a", final_text("Reds", 1, 0, "Blues"))
    FINAL_B = sent("01:42:27", "#b", final_text("Reds", 1, 0, "Blues"))
    GOAL_A = sent("01:40:00", "#a", goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann"))
    GOAL_B = sent("01:40:01", "#b", goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann"))

    def found(self, time, seconds):
        return line(time, f"NHL: game 45: attendance 17583 found {seconds} s after the FINAL line")

    def test_each_channels_final_gets_its_own_found_line(self):
        r = report(self.GOAL_A, self.GOAL_B, self.FINAL_A, self.FINAL_B, self.found("01:44:57", 151), self.found("01:44:58", 151))
        assert r["anomalies"] == []
        assert {k[0]: g["found"] for k, g in r["games"].items()} == {"#a": (17583, 151), "#b": (17583, 151)}

    def test_a_final_with_the_figure_on_the_line_needs_no_found_line(self):
        r = report(self.GOAL_A, sent("01:42:26", "#a", final_text("Reds", 1, 0, "Blues", att=17583)))
        assert r["anomalies"] == []

    def test_a_final_with_no_figure_ever_is_flagged(self):
        r = report(self.GOAL_A, self.FINAL_A)
        assert any("FINAL without attendance" in a for a in r["anomalies"])

    def test_a_found_line_for_another_time_does_not_match(self):
        r = report(self.GOAL_A, self.FINAL_A, self.found("01:44:57", 40))
        assert any("FINAL without attendance" in a for a in r["anomalies"])


class TestGluedLines:
    def test_messages_run_together_on_one_journal_line_are_each_read(self):
        other = "#other"
        glued = sent("01:00:00", CH, goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann")) \
            + f"> PRIVMSG {other} :" + goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann")
        entries = jr.parse_journal([glued], YEAR)
        assert [(e["kind"], e["channel"]) for e in entries] == [("goal", CH), ("goal", other)]

    def test_three_run_together_messages_are_all_read(self):
        text = final_text("Reds", 1, 0, "Blues", att=5)
        glued = sent("01:00:00", "#a", text) + "".join(f"> PRIVMSG {c} :{text}" for c in ("#b", "#c"))
        assert [e["channel"] for e in jr.parse_journal([glued], YEAR)] == ["#a", "#b", "#c"]

    def test_a_single_message_is_untouched(self):
        assert len(jr.parse_journal([GOAL1], YEAR)) == 1

    def test_a_marker_inside_message_text_is_not_split_after_the_glue_fix(self):
        # Since 2026-10-12 nothing glues, so "> PRIVMSG" in a line is text someone chose (a link title).
        title = "x" + "> PRIVMSG #other :" + final_text("Reds", 9, 0, "Blues", att=5)
        entries = jr.parse_journal([sent("01:00:00", CH, title, day="12")], YEAR)
        assert not any(e.get("kind") == "final" for e in entries)
        assert all(e["channel"] == CH for e in entries)


class TestReport:
    def test_the_delay_after_the_last_goal_line(self):
        r = report(GOAL1, sent("01:01:30", CH, final_text("Reds", 1, 0, "Blues", att=1000)))
        assert next(iter(r["games"].values()))["delay"] == 90

    def test_journal_events_are_counted(self):
        r = report(GOAL1, line("01:00:10", "NHL: game 1: goal (team 1, 1-0) is back after 1 missed poll(s), not announced again"),
                   line("01:00:11", "NHL: retracting goal 05:00 1st by Alice Ann in #chan"),
                   line("00:59:00", "==== BOT STARTED pid=9 ===="))
        assert (len(r["events"]["back"]), len(r["events"]["retract"]), len(r["events"]["start"])) == (1, 1, 1)

    def test_entries_are_ordered_by_time_even_if_the_input_is_not(self):
        def g(t):
            return sent(t, CH, goal_text("Reds", 4, 2, "Blues", "06:08", "2nd", "Blues", "Alice Ann"))
        nogoal = sent("01:27:13", CH, nogoal_text("Reds", 4, 1, "Blues", "06:08", "2nd", "Alice Ann", "Blues"))
        r = report(g("02:16:54"), nogoal, g("01:13:43"))  # a later GOAL first, the earlier one last
        assert any("announced again 49 min 41 s later" in a for a in r["anomalies"])

    def test_a_night_across_midnight_keeps_its_order(self):
        late = sent("23:59:00", CH, goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann"), day="07")
        after = sent("00:30:00", CH, final_text("Reds", 1, 0, "Blues", att=1), day="08")
        assert next(iter(report(late, after)["games"].values()))["delay"] == 31 * 60

    def test_empty_input(self):
        assert "No bot lines found" in jr.render(report())


class TestRender:
    def text(self, *lines):
        return jr.render(report(*lines))

    def test_the_report_shows_games_channels_and_anomalies(self):
        out = self.text(GOAL1, sent("01:50:00", CH, final_text("Reds", 1, 0, "Blues", ot="OT", att=1000)))
        assert "Reds - Blues: FINAL 1-0 (OT)" in out and "#chan: 1 GOAL" in out and "attendance 1000 on the line" in out
        assert "Anomalies (0)" in out and "none" in out

    def test_chat_host_names_and_process_ids_never_appear(self):
        out = self.text(GOAL1, line("01:00:30", f"< :nick!uid@host.example PRIVMSG {CH} :an error in the chat"),
                        sent("01:50:00", CH, final_text("Reds", 1, 0, "Blues", att=1000)))
        assert "nick" not in out and "host-a" not in out and "host.example" not in out and "python3" not in out
        assert "Anomalies (0)" in out

    def test_liiga_goals_missing_from_the_feed_are_listed(self):
        out = self.text(GOAL1, line("01:05:00", "Liiga: game 7: Jokerit: announced goals missing from the feed 0 -> 1"),
                        line("01:05:10", "Liiga: game 7: Jokerit: announced goals missing from the feed 1 -> 0"))
        assert "announced goals missing from the feed (a dip, or a goal taken away): 2 change(s)" in out
        assert "01:05:00 Jokerit: 0 -> 1" in out and "01:05:10 Jokerit: 1 -> 0" in out

    def test_nothing_is_said_about_missing_liiga_goals_when_there_are_none(self):
        assert "missing from the feed" not in self.text(GOAL1)

    def test_retracted_goals_are_listed_by_name(self):
        out = self.text(GOAL1, line("01:05:00", "NHL: retracting goal 06:08 2nd by Alice Ann in #chan"))
        assert "goals retracted: 1" in out and "01:05:00 06:08 2nd by Alice Ann in #chan" in out

    def test_a_missing_attendance_and_the_score_source_lines_are_shown(self):
        out = self.text(GOAL1, sent("01:50:00", CH, final_text("Reds", 1, 0, "Blues")),
                        line("01:50:01", "NHL: game 1: the play-by-play header says 2-2 REG at FINAL, the score endpoint says 3-2 OT; "
                                         "using the endpoint's"))
        assert "no attendance" in out and "header 2-2 REG -> endpoint 3-2 OT" in out


class TestRenderSummaryLines:
    def test_a_late_attendance_the_results_list_and_the_all_finished_line_are_shown(self):
        out = jr.render(report(
            sent("01:40:00", CH, goal_text("Reds", 1, 0, "Blues", "05:00", "1st", "Reds", "Alice Ann")),
            sent("01:42:26", CH, final_text("Reds", 1, 0, "Blues")),
            line("01:44:57", "NHL: game 45: attendance 17583 found 151 s after the FINAL line"),
            sent("01:50:00", CH, "NHL results 7.10.: RED 1-0 BLU (17583)"),
            sent("01:50:01", CH, "All of today's NHL games have finished. Live tracking stopped.")))
        assert "attendance 17583 found 151 s later" in out
        assert "end-of-slate results list 01:50:00 in #chan: 1 games, 1 with a figure" in out
        assert "'NHL games finished' 01:50:01 in #chan" in out


class TestBoardsAndResultsReplies:
    """The slate's results list versus someone's `!nhl results`, and the `!nhl now` boards."""

    def test_a_results_line_followed_at_once_by_the_finished_message_is_the_summary(self):
        r = report(sent("01:50:00", CH, "NHL results 7.10.: RED 1-0 BLU (17583)"),
                   sent("01:50:01", CH, "All of today's NHL games have finished. Live tracking stopped."))
        assert len(r["events"]["summary"]) == 1 and r["events"]["results_reply"] == []

    def test_a_results_line_with_no_finished_message_after_it_is_a_reply_to_the_command(self):
        r = report(sent("01:50:00", CH, "NHL results 7.10.: RED 1-0 BLU (1 game(s) still on: !nhl now)"))
        assert r["events"]["summary"] == [] and len(r["events"]["results_reply"]) == 1
        assert "replies to `!nhl results`: 1" in jr.render(r)

    def test_a_finished_message_in_another_channel_does_not_make_it_a_summary(self):
        r = report(sent("01:50:00", "#a", "NHL results 7.10.: RED 1-0 BLU"),
                   sent("01:50:01", "#b", "All of today's NHL games have finished. Live tracking stopped."))
        assert r["events"]["summary"] == [] and len(r["events"]["results_reply"]) == 1

    def test_board_replies_are_counted_and_their_live_statuses_listed(self):
        out = jr.render(report(
            sent("01:00:00", CH, "Live: ANA 1-0 EDM 1st 13:14 left || Final: WSH 5-3 PIT"),
            sent("01:30:00", CH, "Live: ANA 2-0 EDM 1st int. || Final: WSH 5-3 PIT"),
            sent("02:00:00", CH, "Upcoming: 05:00 ANA-EDM")))
        assert "`!nhl now` replies: 3; live statuses seen: 1st 13:14 left, 1st int." in out

    def test_a_board_with_each_match_in_bold_is_read_the_same(self):
        r = report(sent("01:00:00", CH, f"Live: {BOLD}ANA 1-0 EDM{BOLD} 1st 00:00 left || Final: {BOLD}WSH 5-3 PIT{BOLD}"))
        assert "live statuses seen: 1st 00:00 left" in jr.render(r)
        assert any("'00:00 left'" in a for a in r["anomalies"])

    def test_a_board_showing_zero_zero_left_is_flagged_as_issue_11(self):
        r = report(sent("01:00:00", CH, "Live: ANA 1-0 EDM 1st 00:00 left"))
        assert any("'00:00 left'" in a and "#11" in a for a in r["anomalies"])

    def test_a_board_with_an_intermission_or_end_status_is_not_flagged(self):
        r = report(sent("01:00:00", CH, "Live: ANA 1-0 EDM 1st end || Final: A 1-0 B"),
                   sent("01:01:00", CH, "Live: ANA 1-0 EDM 1st int."))
        assert r["anomalies"] == []


class TestMain:
    def test_main_reads_a_file_and_prints_the_report(self, tmp_path, capsys):
        path = tmp_path / "journal.txt"
        path.write_text("\n".join([GOAL1, sent("01:50:00", CH, final_text("Reds", 1, 0, "Blues", att=1))]), encoding="utf-8")
        jr.main([str(path), "--year", "2026"])
        assert "Reds - Blues: FINAL 1-0" in capsys.readouterr().out

    def test_main_reads_standard_input(self, monkeypatch, capsys):
        import io
        monkeypatch.setattr(sys, "stdin", io.StringIO(GOAL1 + "\n"))
        jr.main([])
        assert "1 GOAL" in capsys.readouterr().out

    def test_help_exits_with_the_usage(self):
        with pytest.raises(SystemExit):
            jr.main(["--help"])


class TestLevelFinal:
    """Issue #12, the second live case: a FINAL posted for a level score is a stale result, and the lines the
    fix journals (the result read from the plays, a FINAL held back) are counted."""

    def test_a_level_final_is_an_anomaly(self):
        r = report(GOAL1, sent("01:10:00", CH, final_text("Reds", 2, 2, "Blues", att=1000)))
        assert any("FINAL 2-2 is level" in a and "issue #12" in a for a in r["anomalies"])

    def test_a_level_shootout_final_is_an_anomaly_too(self):
        r = report(GOAL1, sent("01:10:00", CH, final_text("Reds", 2, 2, "Blues", ot="SO", att=1000)))
        assert any("FINAL 2-2 is level" in a for a in r["anomalies"])

    def test_a_decided_final_is_not(self):
        r = report(GOAL1, sent("01:10:00", CH, final_text("Reds", 1, 0, "Blues", att=1000)))
        assert not any("is level" in a for a in r["anomalies"])

    def test_the_new_journal_lines_are_parsed(self):
        e = jr.parse_line(line("02:03:37", "NHL: game 2026020094: level at 2-2 at FINAL, the plays say 2-3 SO; using the plays'"), YEAR)
        assert (e["kind"], e["gid"], e["level"], e["plays"]) == ("from_plays", "2026020094", "2-2", "2-3 SO")
        e = jr.parse_line(line("02:03:37", "NHL: game 2026020094: FINAL held back, level at 2-2 and the plays do not decide it"), YEAR)
        assert (e["kind"], e["gid"], e["level"]) == ("held", "2026020094", "2-2")

    def test_a_liiga_retraction_is_parsed_and_its_no_goal_line_is_not_flagged_for_having_no_reason(self):
        e = jr.parse_line(line("18:30:00", "Liiga: retracting goal 04:05 3rd by Jani Lajunen in #smliiga"), YEAR)
        assert (e["kind"], e["sport"], e["label"], e["name"], e["channel"]) == (
            "retract", "Liiga", "04:05 3rd", "Jani Lajunen", "#smliiga")
        no_goal = "NO GOAL: K-Espoo 0-2 HIFK 04:05 3rd | Jani Lajunen (K-Espoo) was disallowed"
        r = report(sent("18:30:00", "#smliiga", no_goal), line("18:30:00", "Liiga: retracting goal 04:05 3rd by Jani Lajunen in #smliiga"))
        assert not any("without a reason" in a for a in r["anomalies"])
        assert "goals retracted: 1" in jr.render(r)

    def test_an_nhl_no_goal_line_without_a_reason_is_still_flagged(self):
        no_goal = "NO GOAL: Reds 1-1 Blues 20:00 1st | Kent Johnson (Reds) was disallowed"
        r = report(sent("02:00:00", CH, no_goal), line("02:00:00", "NHL: retracting goal 20:00 1st by Kent Johnson in " + CH))
        assert any("without a reason" in a for a in r["anomalies"])

    def test_the_final_changed_line_is_parsed_counted_and_listed(self):
        text_line = "NHL: game 2026020227: the score changed between the first FINAL poll and the confirming one: 2-1 -> 3-1"
        e = jr.parse_line(line("02:38:47", text_line), YEAR)
        assert (e["kind"], e["gid"], e["before"], e["after"]) == ("final_changed", "2026020227", "2-1", "3-1")
        text = jr.render(report(line("02:38:47", text_line)))
        assert "the score changed between the first FINAL poll and the confirming one (#70): 1 game(s)" in text
        assert "game 2026020227: 2-1 -> 3-1" in text

    def test_the_bots_own_final_changed_line_round_trips(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import make_pbp, make_schedule_game
        nhl = NHLCommand()
        nhl.session.get = MagicMock()
        state = {1: {"home_id": 10, "away_id": 20, "announced": {}, "ended": False, "final_seen": (2, 1)}}
        nhl._channels["#nhl.fi"] = {"stop_event": MagicMock(), "thread": None, "games": state}
        game = make_schedule_game(gid=1, home_id=10, away_id=20, game_state="FINAL", home_score=3, away_score=1)
        pbp = make_pbp(game_id=1, home_id=10, away_id=20, home_score=3, away_score=1, game_state="FINAL")
        with patch.object(nhl, "_fetch_tracked_games", return_value={1: game}), \
                patch.object(nhl, "_fetch_play_by_play", return_value=pbp), \
                patch.object(nhl, "_fetch_attendance", return_value=1000):
            nhl._poll_once(MagicMock(), "#nhl.fi")
        events = [jr.parse_line(line("02:38:47", text), YEAR) for text in capsys.readouterr().out.splitlines()]
        assert [(e["kind"], e["before"], e["after"]) for e in events if e and e["kind"] == "final_changed"] == [("final_changed", "2-1", "3-1")]

    def test_a_final_line_posted_twice_is_flagged_with_the_gap(self):
        r = report(sent("02:58:07", CH, final_text("Reds", 5, 4, "Blues", ot="OT")),
                   sent("03:01:08", CH, final_text("Reds", 5, 4, "Blues", ot="OT", att=1000)))
        assert any("FINAL line posted twice, 181 s apart" in a for a in r["anomalies"])

    def test_one_final_per_channel_is_not_a_duplicate(self):
        r = report(sent("02:58:07", "#a", final_text("Reds", 2, 0, "Blues", att=1000)),
                   sent("02:58:09", "#b", final_text("Reds", 2, 0, "Blues", att=1000)))
        assert not any("posted twice" in a for a in r["anomalies"])

    def test_the_taken_back_line_is_parsed_counted_and_listed(self):
        text_line = "NHL: game 2026020270: the feed took the game back from final after its FINAL line"
        e = jr.parse_line(line("03:00:08", text_line), YEAR)
        assert (e["kind"], e["gid"]) == ("taken_back", "2026020270")
        text = jr.render(report(line("03:00:08", text_line)))
        assert "a game the feed took back from final after its FINAL line (#73): 1 time(s)" in text

    def test_the_bots_own_taken_back_line_round_trips(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import make_pbp, make_schedule_game
        nhl = NHLCommand()
        nhl.session.get = MagicMock()
        state = {1: {"home_id": 10, "away_id": 20, "announced": {}, "ended": True, "final": {"at": 0, "attendance": 1000}}}
        nhl._channels["#nhl.fi"] = {"stop_event": MagicMock(), "thread": None, "games": state}
        game = make_schedule_game(gid=1, home_id=10, away_id=20, game_state="LIVE", home_score=1, away_score=0)
        pbp = make_pbp(game_id=1, home_id=10, away_id=20, home_score=1, away_score=0, game_state="LIVE")
        with patch.object(nhl, "_fetch_tracked_games", return_value={1: game}), \
                patch.object(nhl, "_fetch_play_by_play", return_value=pbp):
            nhl._poll_once(MagicMock(), "#nhl.fi")
        events = [jr.parse_line(line("03:00:08", text), YEAR) for text in capsys.readouterr().out.splitlines()]
        assert [e["kind"] for e in events if e and e["kind"] == "taken_back"] == ["taken_back"]

    def test_the_reason_wait_line_is_parsed_counted_and_listed(self):
        text_line = "NHL: game 2026020123: goal 05:25 3rd by Jack Hughes is gone, no reason in the feed yet, waiting up to 3 more poll(s)"
        e = jr.parse_line(line("01:41:02", text_line), YEAR)
        assert (e["kind"], e["gid"], e["label"], e["name"], e["n"]) == ("reason_wait", "2026020123", "05:25 3rd", "Jack Hughes", "3")
        text = jr.render(report(line("01:41:02", text_line)))
        assert "a retraction held back for a reason not yet in the feed (#64): 1 time(s)" in text
        assert "game 2026020123: 05:25 3rd by Jack Hughes" in text

    def test_the_bots_own_reason_wait_line_round_trips(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        goal = goal_play(event_id=1, event_owner_team_id=20, scoring_player_id=1, home_score=0, away_score=1,
                         time_in_period="05:25", period_number=3)
        roster = [roster_spot(1, "Jack", "Hughes")]
        record = {}
        for plays in [[goal]] + [[]] * 4:
            faceoff = {"typeDescKey": "faceoff", "eventId": 900, "periodDescriptor": {"number": 3}, "timeInPeriod": "01:00"}
            pbp = make_pbp(game_id=7, home_id=10, away_id=20, plays=plays + [faceoff], roster=roster)
            _, _, record = nhl._resolve_goals(pbp, record)
        events = [jr.parse_line(line("01:41:02", text), YEAR) for text in capsys.readouterr().out.splitlines()]
        assert [(e["kind"], e["label"], e["name"]) for e in events if e and e["kind"] == "reason_wait"] == \
            [("reason_wait", "05:25 3rd", "Jack Hughes")]

    def test_the_held_conflict_line_is_parsed_counted_and_listed(self):
        text_line = "NHL: game 2026020205: goal (team 68, 3-4) also listed as event [1141] while event [1142] is listed under another score, not announcing it yet"
        e = jr.parse_line(line("01:50:51", text_line), YEAR)
        assert (e["kind"], e["gid"], e["key"]) == ("held_conflict", "2026020205", "team 68, 3-4")
        text = jr.render(report(line("01:50:51", text_line)))
        assert "held back while the announced one was still listed (#68): 1 time(s)" in text
        assert "game 2026020205: goal (team 68, 3-4)" in text

    def test_the_bots_own_92_lines_round_trip_and_are_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        first = goal_play(event_id=870, event_owner_team_id=20, scoring_player_id=1, home_score=1, away_score=2,
                          time_in_period="03:26", period_number=3)
        copy = goal_play(event_id=880, event_owner_team_id=20, scoring_player_id=1, home_score=1, away_score=3,
                         time_in_period="03:26", period_number=3)
        record = {}
        for plays in ([first], [first, copy], [copy]):
            pbp = make_pbp(game_id=7, home_id=10, away_id=20, plays=plays, roster=[roster_spot(1, "Simon", "Holmstrom")])
            _, _, record = nhl._resolve_goals(pbp, record)
        lines = [line("02:00:33", text) for text in capsys.readouterr().out.splitlines()]
        kinds = [e["kind"] for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert kinds == ["twin_held", "twin_moved"]
        text = jr.render(report(*lines))
        assert "an announced goal listed again at another running score (#92): held 1 time(s), taken as that goal 1 time(s)" in text
        assert "game 7: goal (team 20, 1-3) held, same as (team 20, 1-2)" in text
        assert "game 7: goal (team 20, 1-2) is now (team 20, 1-3)" in text

    def test_the_bots_own_135_lines_round_trip_and_are_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp
        nhl = NHLCommand()
        first = goal_play(event_id=151, event_owner_team_id=20, scoring_player_id=4, home_score=0, away_score=2,
                          time_in_period="03:04", period_number=1)
        copy = goal_play(event_id=160, event_owner_team_id=20, scoring_player_id=4, home_score=0, away_score=3,
                         time_in_period="04:07", period_number=1)
        second = goal_play(event_id=170, event_owner_team_id=20, scoring_player_id=4, home_score=0, away_score=3,
                           time_in_period="04:20", period_number=1)
        record = {}
        hold = nhl.SAME_SCORER_HOLD_POLLS
        for plays in [[first], [first, copy], [first]] + [[first, second]] * (hold + 1):
            _, _, record = nhl._resolve_goals(make_pbp(game_id=7, home_id=10, away_id=20, plays=plays), record)
        lines = [line("00:16:20", text) for text in capsys.readouterr().out.splitlines()]
        kinds = [e["kind"] for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert kinds == ["copy_held", "copy_left", "copy_held", "copy_announced"]
        text = jr.render(report(*lines))
        assert ("a new goal by the scorer of a listed goal, near its clock, held as a possible copy (#135): held 2 "
                "time(s), left the feed while held 1, announced after the hold 1") in text
        assert "game 7: goal (team 20, 0-3) as event [160] held, near (team 20, 0-2)" in text
        assert "game 7: event 160 left after 1 poll(s)" in text
        assert "game 7: goal (team 20, 0-3) announced after the hold" in text

    def test_the_bots_own_136_line_round_trips_and_is_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.test_nhl_goal_ledger import TestTwoGoalsInOneRecord
        nhl, night = NHLCommand(), TestTwoGoalsInOneRecord()
        record = {}
        for pbp in night._night(after=1):
            _, _, record = nhl._resolve_goals(pbp, record)
        lines = [line("01:51:37", text) for text in capsys.readouterr().out.splitlines()]
        kinds = [e["kind"] for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert kinds.count("returned_apart") == 1
        text = jr.render(report(*lines))
        assert ("another known goal back in the feed at an announced goal's score, kept out of its record (#136): "
                "1 time(s)") in text
        assert "game 1: event 21 at (team 20, 1-1) is (displaced, 20)" in text

    def test_the_bots_own_95_lines_round_trip_and_are_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp
        nhl = NHLCommand()
        known = goal_play(event_id=100, scoring_player_id=3, home_score=2, time_in_period="04:05")
        inserted = goal_play(event_id=101, scoring_player_id=4, home_score=2, time_in_period="03:39")
        moved = goal_play(event_id=100, scoring_player_id=3, home_score=3, time_in_period="04:05")
        record = {}
        held = nhl.INSERTED_GOAL_HOLD_POLLS
        for plays in [[known], [inserted, moved], [inserted, moved], [moved]] + [[inserted, moved]] * (held + 1):
            _, _, record = nhl._resolve_goals(make_pbp(game_id=7, plays=plays), record)
        lines = [line("00:55:25", text) for text in capsys.readouterr().out.splitlines()]
        kinds = [e["kind"] for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert kinds.count("inserted_held") == 2 and kinds.count("inserted_left") == 1
        assert kinds.count("inserted_announced") == 1
        text = jr.render(report(*lines))
        assert ("a new goal listed before goals already known (#95): held 2 time(s), left the feed while held 1, "
                "announced after the hold 1") in text
        assert "game 7: event 101 left after 1 poll(s)" in text

    def test_the_bots_own_47_lines_round_trip_and_are_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp
        nhl = NHLCommand()
        earlier = goal_play(event_id=351, home_score=1, away_score=1, time_in_period="17:17")
        phantom = goal_play(event_id=653, home_score=2, away_score=1, time_in_period="11:58", period_number=2)
        later = goal_play(event_id=657, event_owner_team_id=20, home_score=1, away_score=2, time_in_period="12:25",
                          period_number=2)
        record = {}
        hold = nhl.CONTRADICTION_HOLD_POLLS
        for plays in [[earlier], [earlier, phantom, later], [earlier, later], [earlier, later, phantom]] + \
                [[earlier, later, phantom]] * hold:
            _, _, record = nhl._resolve_goals(make_pbp(game_id=7, plays=plays), record)
        lines = [line("01:27:40", text) for text in capsys.readouterr().out.splitlines()]
        kinds = [e["kind"] for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        # past this hold the late entry is listed before an announced goal, so the #95 hold takes it over
        assert kinds == ["scores_held", "scores_held", "scores_agree", "scores_held", "scores_announced", "inserted_held"]
        text = jr.render(report(*lines))
        assert ("new goals held while the feed's running scores disagreed (#47): 3 goal(s), scores agreed again "
                "1 time(s), announced after the hold 1") in text
        assert "game 7: goal (team 10, 2-1) as event [653] held" in text
        assert "game 7: scores agreed again after 1 poll(s)" in text
        assert "game 7: goal (team 10, 2-1) announced after the hold" in text

    def test_the_bots_own_112_nearby_line_round_trips_and_is_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        home = goal_play(event_id=200, scoring_player_id=4, home_score=1, away_score=0, time_in_period="13:43",
                         period_number=3)
        first = goal_play(event_id=201, scoring_player_id=5, event_owner_team_id=20, home_score=1, away_score=1,
                          time_in_period="13:58", period_number=3)
        corrected = goal_play(event_id=206, scoring_player_id=6, event_owner_team_id=20, home_score=0, away_score=1,
                              time_in_period="14:08", period_number=3)
        roster = [roster_spot(4, "Juraj", "Slafkovsky"), roster_spot(5, "Leo", "Carlsson"),
                  roster_spot(6, "Cutter", "Gauthier")]
        record = {}
        for plays in ([home, first], [home], [corrected]):
            _, _, record = nhl._resolve_goals(make_pbp(game_id=7, plays=plays, roster=roster), record)
        lines = [line("02:26:17", text) for text in capsys.readouterr().out.splitlines()]
        events = [e for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert [e["kind"] for e in events] == ["replaced_nearby"]
        assert (events[0]["key"], events[0]["label"], events[0]["name"]) == \
            ("team 20, 0-1", "13:58 3rd", "Leo Carlsson")
        text = jr.render(report(*lines))
        assert "near its clock at another score, not retracted (#112): 1 time(s)" in text
        assert "game 7: goal (team 20, 0-1) replaces 13:58 3rd by Leo Carlsson" in text

    def test_the_bots_own_112_line_round_trips_and_is_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        first = goal_play(event_id=530, scoring_player_id=4, home_score=2, away_score=2, time_in_period="04:47",
                          period_number=2)
        pending = goal_play(event_id=535, scoring_player_id=None, home_score=2, away_score=2, time_in_period="04:38",
                            period_number=2)
        moved = goal_play(event_id=530, scoring_player_id=4, home_score=3, away_score=2, time_in_period="04:47",
                          period_number=2)
        new = goal_play(event_id=535, scoring_player_id=5, home_score=2, away_score=2, time_in_period="04:38",
                        period_number=2)
        roster = [roster_spot(4, "Philip", "Broberg"), roster_spot(5, "Jake", "Neighbours")]
        record = {}
        for plays in ([first], [pending, moved], [new]):
            _, _, record = nhl._resolve_goals(make_pbp(game_id=7, plays=plays, roster=roster), record)
        lines = [line("02:12:07", text) for text in capsys.readouterr().out.splitlines()]
        events = [e for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert [e["kind"] for e in events] == ["renumbered", "replaced_after_move"]
        assert (events[1]["key"], events[1]["label"], events[1]["name"], events[1]["moved"]) == \
            ("team 10, 2-2", "04:47 2nd", "Philip Broberg", "team 10, 3-2")
        text = jr.render(report(*lines))
        assert "replaced by a new scorer at its old score, not retracted (#112): 1 time(s)" in text
        assert "game 7: goal (team 10, 2-2) replaces 04:47 2nd by Philip Broberg" in text

    def test_the_bots_own_114_line_round_trips_and_is_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        ekblad = goal_play(event_id=88, scoring_player_id=4, home_score=0, away_score=1, time_in_period="01:15")
        reinhart = goal_play(event_id=91, scoring_player_id=5, home_score=0, away_score=1, time_in_period="01:16")
        roster = [roster_spot(4, "Aaron", "Ekblad"), roster_spot(5, "Sam", "Reinhart")]
        record = {}
        for plays in ([ekblad], [reinhart]):
            _, _, record = nhl._resolve_goals(make_pbp(game_id=7, plays=plays, roster=roster), record)
        lines = [line("18:12:03", text) for text in capsys.readouterr().out.splitlines()]
        events = [e for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert [(e["kind"], e["label"], e["name"], e["new_label"], e["new_name"]) for e in events] == \
            [("corrected", "01:15 1st", "Aaron Ekblad", "01:16 1st", "Sam Reinhart")]
        text = jr.render(report(*lines))
        assert "announced as another GOAL line (#114): 1 time(s)" in text
        assert "18:12:03 game 7: goal (team 10, 0-1) 01:15 1st by Aaron Ekblad -> 01:16 1st by Sam Reinhart" in text

    def test_the_bots_own_113_line_round_trips_and_is_reported(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import html_response, make_pbp
        nhl = NHLCommand()
        with patch.object(nhl.session, "get", return_value=html_response("Attendance 171,549 at Bridgestone Arena")):
            assert nhl._fetch_attendance(make_pbp(game_id=7, season=20262027)) is None
        lines = [line("21:32:55", text) for text in capsys.readouterr().out.splitlines()]
        events = [e for e in (jr.parse_line(text, YEAR) for text in lines) if e]
        assert [(e["kind"], e["gid"], e["att"], e["max"]) for e in events] == \
            [("implausible", "7", "171549", str(nhl.MAX_ATTENDANCE))]
        text = jr.render(report(*lines))
        assert "an attendance figure in the game report above the maximum, left out (#113): 1 time(s)" in text
        assert "21:32:55 game 7: 171549" in text

    def test_the_overtime_mark_line_is_parsed_counted_and_listed(self):
        e = jr.parse_line(line("02:48:34", "NHL: game 2026020161: FINAL without an overtime mark, the plays say 3-2 OT; using the plays' mark"), YEAR)
        assert (e["kind"], e["gid"], e["plays"]) == ("mark_from_plays", "2026020161", "3-2 OT")
        text = jr.render(report(line("02:48:34", "NHL: game 7: FINAL without an overtime mark, the plays say 3-2 OT; using the plays' mark")))
        assert "FINAL given its overtime mark from the plays (header and endpoint had none): 1" in text
        assert "game 7: plays 3-2 OT" in text

    def test_they_are_counted_and_listed_in_the_report(self):
        text = jr.render(report(
            line("02:03:37", "NHL: game 7: level at 2-2 at FINAL, the plays say 2-3 SO; using the plays'"),
            line("02:03:07", "NHL: game 8: FINAL held back, level at 1-1 and the plays do not decide it"),
        ))
        assert "FINAL read from the plays after a level score: 1, held back for a level score: 1" in text
        assert "game 7: level 2-2 -> plays 2-3 SO" in text and "game 8: held back, level 1-1" in text

    def test_the_bots_own_lines_round_trip(self, capsys):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        nhl.session.get = MagicMock()
        so = [goal_play(event_id=n, event_owner_team_id=team, scoring_player_id=100, period_number=5, period_type="SO",
                        time_in_period="00:00", home_score=2, away_score=2) for n, team in ((10, 20), (11, 10), (12, 20))]
        decided = make_pbp(game_id=7, home_id=10, away_id=20, home_score=2, away_score=2, plays=so, roster=[roster_spot(100)])
        with patch.object(nhl, "_fetch_attendance", return_value=None):
            nhl._announce_end(MagicMock(), CH, decided)
            nhl._announce_end(MagicMock(), CH, make_pbp(game_id=8, home_score=1, away_score=1), hold_allowed=True)
        events = [jr.parse_line(line("02:03:37", text), YEAR) for text in capsys.readouterr().out.splitlines()]
        kinds = [(e["kind"], e["gid"]) for e in events if e and e["kind"] in ("from_plays", "held")]
        assert kinds == [("from_plays", "7"), ("held", "8")]


class TestLiigaIdentityLine:
    """Issue #48: the line the Liiga tracker journals when a goal's eventId changes but the goal is still recognised."""

    def test_the_bots_own_line_round_trips_into_the_report(self, capsys):
        from liiga_command import LiigaCommand
        from tests.test_liiga_command import goal_event, make_game
        liiga = LiigaCommand()
        first = goal_event(period=5, game_time=3900, home_score=3, away_score=3, tags=["VL"], event_id=218)
        rekeyed = dict(first, eventId=219)
        state = liiga._snapshot(make_game(away_goals=[first]))
        now = liiga._snapshot(make_game(away_goals=[rekeyed]), state)
        liiga._log_missing_goals(7, make_game(away_goals=[rekeyed]), state, now)
        lines = [jr.parse_line(line("18:10:59", text), YEAR) for text in capsys.readouterr().out.splitlines()]
        events = [e for e in lines if e and e["kind"] == "liiga_identity"]
        assert len(events) == 1
        assert (events[0]["gid"], events[0]["what"], events[0]["change"]) == ("7", "changed", "eventId 218 -> eventId 219")

    def test_the_bots_own_retraction_line_round_trips_into_the_report(self, capsys):
        from liiga_command import LiigaCommand
        from tests.test_liiga_command import goal_event, make_game
        liiga = LiigaCommand()
        goal = goal_event(period=3, game_time=2645, home_score=1, away_score=0, event_id=161)
        state = liiga._snapshot(make_game(home_goals=[]))
        state = liiga._snapshot(make_game(home_goals=[goal]), state)
        for _ in range(liiga.RETRACT_AFTER_MISSING_POLLS):
            state = liiga._snapshot(make_game(home_goals=[]), state)
        liiga._retract_gone_goals(MagicMock(), "#smliiga", make_game(home_goals=[]), state)
        lines = [jr.parse_line(line("18:30:00", text), YEAR) for text in capsys.readouterr().out.splitlines()]
        (event,) = [e for e in lines if e and e["kind"] == "retract"]
        assert (event["sport"], event["label"], event["name"], event["channel"]) == (
            "Liiga", "04:05 3rd", "Kristian Vesalainen", "#smliiga")

    def test_it_is_counted_and_listed_in_the_report(self):
        text = jr.render(report(line(
            "18:10:59", "Liiga: game 2701360: TPS: a goal's eventId appeared, still the same goal: none -> eventId 219 "
                        "(period 5 time 3900 scorer 4014)")))
        assert "a goal's eventId changed or appeared, the goal still recognised (issue #48): 1 change(s)" in text
        assert "TPS: eventId appeared: none -> eventId 219 (period 5 time 3900 scorer 4014)" in text

    def test_a_report_without_such_a_line_says_nothing_about_it(self):
        assert "issue #48" not in jr.render(report(GOAL1))


class TestLiigaGoalBackLate:
    """Issue #138: a Liiga goal that comes back into the feed after the old 4-poll wait without being retracted is
    the longer wait at work; the report pairs the `announced goals missing from the feed` lines to find it."""

    @staticmethod
    def missing(time, before, after, gid=2701567, team="Sport"):
        return line(time, f"Liiga: game {gid}: {team}: announced goals missing from the feed {before} -> {after}")

    def test_the_2026_12_26_return_would_be_listed_with_its_gap(self):
        r = report(self.missing("16:06:35", 0, 1), self.missing("16:09:05", 1, 0))
        ((went, back, gid, team, seconds),) = r["liiga_back_late"]
        assert (f"{went:%H:%M:%S}", f"{back:%H:%M:%S}", gid, team, seconds) == ("16:06:35", "16:09:05", "2701567",
                                                                               "Sport", 150)
        text = jr.render(r)
        assert "goals back in the feed after the old wait, not retracted (#138): 1" in text
        assert "game 2701567 Sport: out 16:06:35, back 16:09:05, 150 s" in text

    def test_a_short_dip_is_not_listed(self):
        r = report(self.missing("16:06:35", 0, 1), self.missing("16:07:05", 1, 0))
        assert r["liiga_back_late"] == []
        assert "not retracted (#138): 0" in jr.render(r)

    def test_back_on_the_fifth_poll_counts_and_on_the_fourth_does_not(self):
        assert len(report(self.missing("16:00:00", 0, 1), self.missing("16:02:00", 1, 0))["liiga_back_late"]) == 1
        assert report(self.missing("16:00:00", 0, 1), self.missing("16:01:30", 1, 0))["liiga_back_late"] == []

    def test_a_retracted_goal_leaves_no_fall_so_nothing_is_listed(self):
        # the retraction lowers the count without a line: the rise stays open
        assert report(self.missing("16:06:35", 0, 1))["liiga_back_late"] == []

    def test_two_goals_out_at_once_pair_with_the_earliest_miss(self):
        r = report(self.missing("16:00:00", 0, 1), self.missing("16:00:30", 1, 2),
                   self.missing("16:01:00", 2, 1), self.missing("16:03:00", 1, 0))
        assert [(f"{w:%H:%M:%S}", s) for w, _, _, _, s in r["liiga_back_late"]] == [("16:00:30", 150)]

    def test_games_and_teams_are_kept_apart(self):
        r = report(self.missing("16:00:00", 0, 1, team="Sport"), self.missing("16:03:00", 1, 0, team="Lukko"),
                   self.missing("16:00:00", 0, 1, gid=1), self.missing("16:03:00", 1, 0, gid=2))
        assert r["liiga_back_late"] == []

    def test_the_bots_own_lines_round_trip(self, capsys):
        from liiga_command import LiigaCommand
        from tests.test_liiga_command import goal_event, make_game
        liiga = LiigaCommand()
        goal = goal_event(period=1, game_time=420, home_score=1, away_score=0, event_id=32)
        polls = ([make_game(home_goals=[]), make_game(home_goals=[goal])]
                 + [make_game(home_goals=[])] * (liiga.RETRACT_AFTER_MISSING_POLLS - 1)
                 + [make_game(home_goals=[dict(goal, eventId=117)])])
        journal, state = [], None
        for n, game in enumerate(polls):
            now = liiga._snapshot(game, state)
            if state is not None:
                liiga._log_missing_goals(7, game, state, now)
                liiga._retract_gone_goals(MagicMock(), "#chan", game, now)
                journal += [line(f"16:{n // 2:02d}:{n % 2 * 30:02d}", text) for text in capsys.readouterr().out.splitlines()]
            state = now
        assert "retracting goal" not in "\n".join(journal)
        ((_, _, gid, team, seconds),) = report(*journal)["liiga_back_late"]
        assert (gid, team) == ("7", "HIFK")
        assert seconds == 30 * (liiga.RETRACT_AFTER_MISSING_POLLS - 1) >= jr.LIIGA_OLD_WAIT_SECONDS


class TestRoundTrip:
    """The bot's own message builders feed the parser, so a reworded message fails here."""

    def test_nhl_goal_no_goal_and_final(self):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        nhl.session.get = MagicMock()
        goal = goal_play(event_id=7, event_owner_team_id=10, scoring_player_id=100, period_number=3, time_in_period="11:47",
                         home_score=5, away_score=4, assist1=101)
        pbp = make_pbp(game_id=1, home_id=10, away_id=20, home_score=4, away_score=4, plays=[goal],
                       roster=[roster_spot(100, "Wil", "Nyl"), roster_spot(101, "Aus", "Mat")])
        e = jr.parse_line(sent("01:00:00", CH, nhl._format_goal(pbp, goal)), YEAR)
        assert (e["kind"], e["home"], e["away"], e["h"], e["a"], e["clock"], e["period"], e["scorer"], e["assists"]) == \
            ("goal", "Carolina Hurricanes", "Florida Panthers", 5, 4, "11:47", "3rd", "Wil Nyl", True)
        posted = nhl._posted_info(pbp, goal)
        e = jr.parse_line(sent("01:03:00", CH, nhl._format_retraction(pbp, posted)), YEAR)
        assert (e["kind"], e["clock"], e["period"], e["scorer"]) == ("nogoal", "11:47", "3rd", "Wil Nyl")
        bot = MagicMock()
        final_pbp = make_pbp(game_id=1, home_id=10, away_id=20, home_score=5, away_score=4, last_period_type="OT")
        nhl._announce_end(bot, CH, final_pbp)
        e = jr.parse_line(sent("01:20:00", CH, bot.send_message.call_args[0][1]), YEAR)
        assert (e["kind"], e["h"], e["a"], e["ot"]) == ("final", 5, 4, "OT")

    def test_nhl_shootout_goal_round_trip(self):
        from nhl_command import NHLCommand
        from tests.nhl_test_helpers import goal_play, make_pbp, roster_spot
        nhl = NHLCommand()
        nhl.session.get = MagicMock()
        goal = goal_play(event_id=7, event_owner_team_id=10, scoring_player_id=100, period_number=5, period_type="SO",
                         time_in_period="00:00", home_score=2, away_score=2)
        pbp = make_pbp(game_id=1, home_id=10, away_id=20, plays=[goal], roster=[roster_spot(100, "Kent", "Johnson")])
        e = jr.parse_line(sent("01:00:00", CH, nhl._format_goal(pbp, goal)), YEAR)
        assert (e["home"], e["away"], e["h"], e["a"], e["period"], e["shootout"], e["scorer"]) == \
            ("Carolina Hurricanes", "Florida Panthers", 2, 2, "SO", (1, 0), "Kent Johnson")

    def test_liiga_goal_and_final(self):
        from liiga_command import LiigaCommand
        from tests.test_liiga_command import goal_event, make_game
        liiga = LiigaCommand()
        game = make_game(home_goals=[goal_event(home_score=1, away_score=0, assists=[{"firstName": "Bo", "lastName": "Bee"}])],
                         ended=True)
        game["spectators"] = 4366
        e = jr.parse_line(sent("01:00:00", CH, liiga._format_goal(game, "homeTeam", game["homeTeam"]["goalEvents"][0])), YEAR)
        assert (e["kind"], e["h"], e["a"], e["assists"]) == ("goal", 1, 0, True)
        bot = MagicMock()
        liiga._announce_end(bot, CH, game)
        e = jr.parse_line(sent("01:20:00", CH, bot.send_message.call_args[0][1]), YEAR)
        assert (e["kind"], e["h"], e["a"], e["att"]) == ("final", 1, 0, 4366)


class TestSendQueueDropLine:
    """The line the send queue journals when it drops a link title that waited too long (#53)."""

    def test_the_bots_own_line_round_trips_into_the_report(self, capsys):
        import time
        from send_queue import PacedSender, SendPacer

        class Slow(SendPacer):
            BASE_COST_SECONDS = 0.05
            BYTES_PER_EXTRA_SECOND = 10**9
            MAX_AHEAD_SECONDS = 0

        written = []
        sender = PacedSender(written.append, pacer=Slow())
        for i in range(8):
            sender.send(f"PRIVMSG #links :title {i}", max_wait=0.06)
        sender.send("PRIVMSG #links :last")
        deadline = time.monotonic() + 3
        while written[-1:] != ["PRIVMSG #links :last"] and time.monotonic() < deadline:
            time.sleep(0.01)
        out = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("Send queue")]
        assert out
        entries = [jr.parse_line(line("18:10:59", text), YEAR) for text in out]
        assert all(e and e["kind"] == "queue_dropped" and e["channel"] == "#links" for e in entries)
        text = jr.render(jr.build_report(entries))
        assert f"link titles dropped after a minute in the send queue (#53): {len(out)} (#links {len(out)})" in text
