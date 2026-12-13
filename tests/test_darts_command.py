import datetime
from unittest.mock import MagicMock

import pytest
import requests

import darts_command
from irc_format import bold
from darts_command import (
    MAX_LINE_BYTES,
    DartsCommand,
    fixtures_by_date,
    local_start,
    pick_tournament,
    reply_for,
)
from tests.conftest import make_json_response

UTC = datetime.timezone.utc


def player(first, last):
    return {"participantID": last, "firstName": first, "lastName": last}


def fixture(fid, p1, p2, date, start, status="Fixture", score=(0, 0), winner=None):
    """A fixture in the shape the tournament feed gave on 2026-12-11."""
    return {"fixtureID": fid, "name": f"{p1[1]} vs {p2[1]}", "status": status, "startDate": date,
            "startTime": f"{start}:00.000000", "participant1Score": score[0], "participant2Score": score[1],
            "winnerParticipantID": winner, "participant1": player(*p1), "participant2": player(*p2)}


def tournament(*stages, name="2026/27 World Championship"):
    return {"data": {"type": "tournament", "id": "10873",
                     "attributes": {"name": name, "stages": [
                         {"stage": {"name": stage_name}, "fixtures": fixtures} for stage_name, fixtures in stages]}}}


# Opening night as the feed ended it, plus the next day and an undrawn final.
OPENING_NIGHT = [
    fixture("518514", ("Joe", "Cullen"), ("Tommy", "Morris"), "2026-12-11", "19:19", "Result", (3, 1), "81"),
    fixture("518573", ("Max", "Hopp"), ("Greg", "Ritchie"), "2026-12-11", "20:10", "Result", (3, 2), "585"),
    fixture("518512", ("Luke", "Littler"), ("Christian", "Kist"), "2026-12-11", "21:18"),
    fixture("518523", ("Jeffrey", "De Graaf"), ("David", "Fidler"), "2026-12-11", "22:05"),
    fixture("518515", ("Scott", "Williams"), ("Jeffrey", "De Zwaan"), "2026-12-12", "12:45"),
]
FINAL = {"fixtureID": "518638", "name": "N/A vs N/A", "status": "Fixture", "startDate": "2027-01-03",
         "startTime": "20:00:00.000000", "participant1Score": None, "participant2Score": None,
         "winnerParticipantID": None, "participant1": None, "participant2": None}
REPLY = tournament(("Final", [FINAL]), ("Last 128", OPENING_NIGHT))

DURING_OPENING_NIGHT = datetime.datetime(2026, 12, 11, 21, 40, tzinfo=UTC)


class TestPickTournament:
    LISTING = [
        {"id": "10500", "attributes": {"startDate": "2025-12-11"}},
        {"id": "10873", "attributes": {"startDate": "2026-12-11"}},
        {"id": "8626", "attributes": {"startDate": "1993-12-28"}},
    ]

    def test_the_latest_one_that_has_started(self):
        assert pick_tournament(self.LISTING, datetime.date(2027, 6, 1)) == "10873"

    def test_one_starting_within_the_lead_days_already_counts(self):
        assert pick_tournament(self.LISTING, datetime.date(2026, 11, 20)) == "10873"

    def test_one_starting_later_than_that_does_not(self):
        assert pick_tournament(self.LISTING, datetime.date(2026, 10, 1)) == "10500"

    def test_junk_entries_are_skipped(self):
        listing = [None, "x", {"id": "1"}, {"attributes": {"startDate": "2026-12-11"}},
                   {"id": "2", "attributes": {"startDate": 2026}}] + self.LISTING
        assert pick_tournament(listing, datetime.date(2027, 6, 1)) == "10873"

    def test_nothing_usable(self):
        assert pick_tournament(None, datetime.date(2027, 6, 1)) is None
        assert pick_tournament([], datetime.date(2027, 6, 1)) is None


class TestFixturesByDate:
    def test_grouped_by_feed_date_and_sorted_by_start(self):
        days = fixtures_by_date(tournament(("Last 128", list(reversed(OPENING_NIGHT)))))
        assert sorted(days) == ["2026-12-11", "2026-12-12"]
        assert [f["fixtureID"] for f in days["2026-12-11"]] == ["518514", "518573", "518512", "518523"]
        assert days["2026-12-11"][0]["stage"] == "Last 128"

    @pytest.mark.parametrize("reply", [
        None, {}, {"data": None}, {"data": {"attributes": {"stages": "x"}}},
        {"data": {"attributes": {"stages": [None, "x", {"stage": "x", "fixtures": [None, {"startDate": None}]}]}}},
    ])
    def test_unexpected_shapes_give_nothing_instead_of_raising(self, reply):
        assert fixtures_by_date(reply) == {}


class TestLocalStart:
    def test_winter_london_is_two_hours_behind_helsinki(self):
        assert local_start(OPENING_NIGHT[0]) == "21:19"

    def test_summer_time_is_still_two_hours(self):
        summer = fixture("1", ("A", "A"), ("B", "B"), "2026-07-10", "19:00")
        assert local_start(summer) == "21:00"

    @pytest.mark.parametrize("start", [None, "", "25:00:00", 1900])
    def test_a_bad_time_gives_none(self, start):
        assert local_start(dict(OPENING_NIGHT[0], startTime=start)) is None


class TestReply:
    def test_today_results_first_then_the_matches_still_to_play(self):
        assert reply_for("", REPLY, DURING_OPENING_NIGHT) == (
            f"2026/27 World Championship today (Last 128): {bold('Cullen 3-1 Morris')}, {bold('Hopp 3-2 Ritchie')}"
            f" | Still to play: 23:18 {bold('Littler-Kist')}, 00:05 {bold('De Graaf-Fidler')}")

    def test_a_day_with_no_results_yet_lists_its_matches_with_times(self):
        before = datetime.datetime(2026, 12, 11, 18, 0, tzinfo=UTC)
        pending = [dict(f, status="Fixture", participant1Score=0, participant2Score=0)
                   for f in OPENING_NIGHT]
        assert reply_for("", tournament(("Last 128", pending)), before) == (
            f"2026/27 World Championship today (Last 128): 21:19 {bold('Cullen-Morris')}, 22:10 {bold('Hopp-Ritchie')},"
            f" 23:18 {bold('Littler-Kist')}, 00:05 {bold('De Graaf-Fidler')}")

    def test_the_day_follows_the_feeds_london_date_not_helsinkis(self):
        # 00:30 in Helsinki is still 11 December at the venue, where the evening's matches are.
        late = datetime.datetime(2026, 12, 11, 22, 30, tzinfo=UTC)
        assert reply_for("", REPLY, late).startswith(
            f"2026/27 World Championship today (Last 128): {bold('Cullen 3-1 Morris')}")

    def test_no_matches_today_points_at_the_next_day(self):
        day_off = datetime.datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
        assert reply_for("", REPLY, day_off) == (
            f"No 2026/27 World Championship matches today. Next (Sun 03/01) (Final): 22:00 {bold('TBD-TBD')}")

    def test_after_the_last_match_day(self):
        after = datetime.datetime(2027, 2, 1, 12, 0, tzinfo=UTC)
        reply = tournament(("Last 128", OPENING_NIGHT[:2]))
        assert reply_for("", reply, after) == (
            "No 2026/27 World Championship matches today, and none to come."
            " Last results: Fri 11/12 (!darts results)")

    def test_results_shows_only_the_finished_matches_of_the_latest_day(self):
        next_morning = datetime.datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
        assert reply_for("results", REPLY, next_morning) == (
            f"2026/27 World Championship results Fri 11/12 (Last 128): {bold('Cullen 3-1 Morris')}, {bold('Hopp 3-2 Ritchie')}")

    def test_results_today_say_today(self):
        assert reply_for("results", REPLY, DURING_OPENING_NIGHT).startswith(
            f"2026/27 World Championship results today (Last 128): {bold('Cullen 3-1 Morris')}")

    def test_no_results_yet(self):
        before = datetime.datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        pending = [dict(f, status="Fixture") for f in OPENING_NIGHT]
        assert reply_for("results", tournament(("Last 128", pending)), before) == (
            "No 2026/27 World Championship results yet.")

    def test_next_is_the_following_match_day(self):
        assert reply_for("next", REPLY, DURING_OPENING_NIGHT) == (
            f"2026/27 World Championship next (tomorrow) (Last 128): 14:45 {bold('Williams-De Zwaan')}")

    def test_nothing_after_the_final(self):
        after = datetime.datetime(2027, 1, 4, 12, 0, tzinfo=UTC)
        assert reply_for("next", REPLY, after) == "No more 2026/27 World Championship matches after today."

    def test_a_result_without_scores_is_not_a_result(self):
        broken = dict(OPENING_NIGHT[0], participant1Score=None)
        line = reply_for("", tournament(("Last 128", [broken])), DURING_OPENING_NIGHT)
        assert line == f"2026/27 World Championship today (Last 128): 21:19 {bold('Cullen-Morris')}"

    def test_a_player_without_a_last_name_falls_back_to_the_first(self):
        odd = dict(OPENING_NIGHT[0], participant2={"firstName": "Morris", "lastName": " "})
        assert bold("Cullen 3-1 Morris") in reply_for("", tournament(("Last 128", [odd])), DURING_OPENING_NIGHT)

    def test_a_long_day_is_cut_between_matches(self):
        many = [fixture(str(i), ("Firstname", f"Longsurname{i:02d}"), ("Other", f"Opponentname{i:02d}"),
                        "2026-12-11", f"{12 + i // 2:02d}:{(i % 2) * 30:02d}", "Result", (3, 2), "x")
                for i in range(16)]
        line = reply_for("", tournament(("Last 128", many)), DURING_OPENING_NIGHT)
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.endswith("more)")
        assert f", {bold('Longsurname00 3-2 Opponentname00')}" not in line  # no item is cut in half
        assert bold("Longsurname00 3-2 Opponentname00") in line

    def test_a_day_the_feed_dated_oddly_is_shown_as_given(self):
        odd = dict(OPENING_NIGHT[4], startDate="2026-12-99")
        assert reply_for("next", tournament(("Last 128", [odd])), DURING_OPENING_NIGHT) == (
            f"2026/27 World Championship next (2026-12-99) (Last 128): {bold('Williams-De Zwaan')}")

    def test_a_lone_surrogate_in_a_name_costs_only_that_character(self):
        # JSON allows "\udXXX" on its own; measuring the line would raise and fail every reply.
        odd = dict(OPENING_NIGHT[0], participant2=player("Tommy", "Mor\udc80ris"))
        reply = tournament(("Last\ud800 128", [odd]), name="World\udfff Championship")
        assert reply_for("", reply, DURING_OPENING_NIGHT) == (
            f"World? Championship today (Last? 128): {bold('Cullen 3-1 Mor?ris')}")

    def test_a_date_at_the_end_of_the_calendar_loses_only_its_time(self):
        last = fixture("1", ("A", "Alpha"), ("B", "Beta"), "9999-12-31", "23:30")
        assert local_start(last) is None
        assert reply_for("next", tournament(("Last 128", [last])), DURING_OPENING_NIGHT) == (
            f"2026/27 World Championship next (Fri 31/12) (Last 128): {bold('Alpha-Beta')}")

    def test_oversized_feed_names_keep_the_line_short_and_the_matches_in_it(self):
        long_name = "Ä" * 400
        reply = tournament(("Stage " * 100, OPENING_NIGHT[:2]), name=long_name)
        for arg in ("", "results"):
            line = reply_for(arg, reply, DURING_OPENING_NIGHT)
            assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
            assert "Cullen 3-1 Morris" in line
        empty = reply_for("", tournament(name=long_name), DURING_OPENING_NIGHT)
        assert len(empty.encode("utf-8")) <= MAX_LINE_BYTES

    def test_no_fixtures_at_all(self):
        assert reply_for("", tournament(), DURING_OPENING_NIGHT) == "No 2026/27 World Championship matches found."

    def test_a_missing_name_still_reads(self):
        reply = {"data": {"attributes": {"stages": [{"stage": {"name": "Last 128"}, "fixtures": OPENING_NIGHT}]}}}
        assert reply_for("", reply, DURING_OPENING_NIGHT).startswith("World Championship today")


LISTING_REPLY = {"data": [{"id": "10873", "attributes": {"startDate": "2026-12-11"}}]}


@pytest.fixture
def darts(monkeypatch):
    class Frozen(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return DURING_OPENING_NIGHT.astimezone(tz) if tz else DURING_OPENING_NIGHT.replace(tzinfo=None)

    monkeypatch.setattr(darts_command.datetime, "datetime", Frozen)
    command = DartsCommand()
    command.session = MagicMock()
    command.session.get.side_effect = lambda url, **kw: make_json_response(
        LISTING_REPLY if url == darts_command.FEED_URL else REPLY)
    return command


class TestCommand:
    def test_bare_call_answers_with_today(self, darts):
        assert darts.execute("").startswith("2026/27 World Championship today")

    def test_reads_the_listing_then_the_tournament(self, darts):
        darts.execute("")
        urls = [c.args[0] for c in darts.session.get.call_args_list]
        assert urls == [darts_command.FEED_URL, f"{darts_command.FEED_URL}/10873"]
        assert darts.session.get.call_args_list[0].kwargs["params"]["filter"] == "tournamentTypeID:eq:1"

    def test_a_repeat_within_the_cache_time_makes_no_request(self, darts):
        darts.execute("")
        darts.execute("results")
        assert darts.session.get.call_count == 2

    def test_after_the_cache_time_only_the_tournament_is_read_again(self, darts):
        darts.execute("")
        darts._reply_cache = (darts._reply_cache[0] - DartsCommand.CACHE_SECONDS - 1, darts._reply_cache[1])
        darts.execute("next")
        assert darts.session.get.call_count == 3
        assert darts.session.get.call_args_list[-1].args[0].endswith("/10873")

    @pytest.mark.parametrize("args", ["live", "littler", "results now"])
    def test_anything_else_gets_usage(self, darts, args):
        assert darts.execute(args) == DartsCommand.USAGE
        darts.session.get.assert_not_called()

    def test_subcommands_ignore_case_and_spaces(self, darts):
        assert darts.execute("  RESULTS ").startswith("2026/27 World Championship results today")

    def test_feed_error_is_a_message(self, darts):
        darts.session.get.side_effect = lambda url, **kw: make_json_response({}, status_code=503,
                                                                               reason="Service Unavailable")
        assert darts.execute("") == "Error: PDC returned HTTP 503 Service Unavailable."

    def test_timeout_is_a_message(self, darts):
        darts.session.get.side_effect = requests.exceptions.Timeout()
        assert darts.execute("") == "Error: PDC request timed out."

    def test_no_world_championship_listed(self, darts):
        darts.session.get.side_effect = lambda url, **kw: make_json_response({"data": []})
        assert darts.execute("") == "No PDC World Championship found."
        darts.session.get.side_effect = lambda url, **kw: make_json_response(["unexpected"])
        assert darts.execute("") == "No PDC World Championship found."

    def test_a_failed_listing_is_not_remembered(self, darts):
        darts.session.get.side_effect = requests.exceptions.ConnectionError()
        darts.execute("")
        assert darts._tournament_id is None

    def test_a_formatting_failure_is_a_message(self, darts, monkeypatch):
        monkeypatch.setattr(darts_command, "reply_for", MagicMock(side_effect=TypeError("boom")))
        assert darts.execute("") == "Error: Unexpected PDC response format."
