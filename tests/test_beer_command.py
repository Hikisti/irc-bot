from unittest.mock import patch

import pytest
import requests

import beer_command as beer_module
from irc_format import BOLD
from beer_command import (MAX_LINE_BYTES, CallBudget, cut_to_bytes, remaining_calls, BeerCommand, BreweryCommand, TrendingCommand, format_abv, format_beer, format_brewery,
                          format_count, format_trending)
from tests.conftest import make_json_response


@pytest.fixture(autouse=True)
def fresh_budget(monkeypatch):
    """The call budget is shared by the whole bot, so each test starts with a fresh one."""
    budget = CallBudget()
    monkeypatch.setattr(beer_module, "BUDGET", budget)
    return budget


def search_reply(bid=3839, **beer):
    return {"meta": {"code": 200}, "response": {"found": 96, "beers": {"items": [
        {"checkin_count": 1, "beer": {"bid": bid, "beer_name": "KBS", **beer}}]}}}


def info_reply(**overrides):
    beer = {
        "bid": 3839,
        "beer_name": "KBS",
        "beer_style": "Stout - Imperial / Double",
        "beer_abv": 12,
        "beer_slug": "founders-brewing-co-kbs",
        "rating_score": 4.36727,
        "brewery": {"brewery_name": "Founders Brewing Co."},
        "stats": {"total_count": 382718},
    }
    beer.update(overrides)
    return {"meta": {"code": 200}, "response": {"beer": beer}}


EXPECTED = (f"Beer: {BOLD}KBS{BOLD} (Stout - Imperial / Double, 12%, Founders Brewing Co.) - 4.37/5 from 382k check-ins - "
            "https://untappd.com/b/founders-brewing-co-kbs/3839 (via Untappd)")


@pytest.fixture
def beer_command(monkeypatch):
    monkeypatch.setenv("UNTAPPD_CLIENT_ID", "test-id")
    monkeypatch.setenv("UNTAPPD_CLIENT_SECRET", "test-secret")
    return BeerCommand()


def untappd_response(body, **kwargs):
    """A fake reply with real headers: a mock's would claim one call left (int() of a mock is 1)."""
    response = make_json_response(body, **kwargs)
    response.headers = {}
    return response


def replies(*bodies):
    return [untappd_response(body) if isinstance(body, (dict, list)) else body for body in bodies]


class TestFormatting:
    @pytest.mark.parametrize("abv, expected", [(12, "12%"), (12.0, "12%"), (4.2, "4.2%"), (0, "0%"),
                                               (None, None), ("5", None), (True, None)])
    def test_abv_comes_as_int_or_float(self, abv, expected):
        assert format_abv(abv) == expected

    @pytest.mark.parametrize("count, expected", [(950, "950"), (1000, "1k"), (382718, "382k"),
                                                 (1234567, "1.2M"), (2000000, "2M")])
    def test_counts_are_shortened(self, count, expected):
        assert format_count(count) == expected

    def test_full_line(self):
        assert format_beer(info_reply()["response"]["beer"]) == EXPECTED

    def test_missing_fields_are_left_out_not_an_error(self):
        line = format_beer({"bid": 5, "beer_name": "Mystery", "beer_abv": None, "brewery": None,
                            "stats": "?", "rating_score": None})
        assert line == f"Beer: {BOLD}Mystery{BOLD} - no rating yet - https://untappd.com/b/beer/5 (via Untappd)"

    def test_unrated_beer_says_so(self):
        line = format_beer({**info_reply()["response"]["beer"], "rating_score": 0})
        assert " - no rating yet - " in line

    def test_rating_without_checkins_has_no_count(self):
        line = format_beer({**info_reply()["response"]["beer"], "stats": {"total_count": 0}})
        assert " - 4.37/5 - " in line

    @pytest.mark.parametrize("slug", ["../../evil", "a b", "FOO", None, 7, ""])
    def test_an_odd_slug_never_reaches_the_link(self, slug):
        line = format_beer({**info_reply()["response"]["beer"], "beer_slug": slug})
        assert "https://untappd.com/b/beer/3839 " in line

    @pytest.mark.parametrize("beer", [{}, {"beer_name": "X"}, {"bid": 1}, {"bid": "1", "beer_name": "X"},
                                      {"bid": 1, "beer_name": "  "}, {"bid": True, "beer_name": "X"}])
    def test_no_name_or_id_gives_none(self, beer):
        assert format_beer(beer) is None


class TestBeerCommand:
    def test_no_args_returns_usage(self, beer_command):
        assert beer_command.execute("").startswith("Usage: !beer <name>")
        assert beer_command.execute("   ").startswith("Usage:")

    def test_missing_keys_return_an_error_without_crashing(self, monkeypatch):
        monkeypatch.delenv("UNTAPPD_CLIENT_ID", raising=False)
        monkeypatch.delenv("UNTAPPD_CLIENT_SECRET", raising=False)
        with patch("beer_command.load_dotenv"):
            command = BeerCommand()
        assert "UNTAPPD_CLIENT_ID" in command.execute("kbs")

    def test_search_then_beer_info(self, beer_command):
        with patch.object(beer_command.session, "get",
                          side_effect=replies(search_reply(), info_reply())) as get:
            assert beer_command.execute("founders   kbs") == EXPECTED
        search, info = get.call_args_list
        assert search.args[0] == "https://api.untappd.com/v4/search/beer"
        assert search.kwargs["params"] == {"q": "founders kbs", "limit": 1,
                                           "client_id": "test-id", "client_secret": "test-secret"}
        assert info.args[0] == "https://api.untappd.com/v4/beer/info/3839"
        assert info.kwargs["params"]["compact"] == "true"

    def test_user_agent_names_the_bot_not_the_service(self, beer_command):
        agent = beer_command.session.headers["User-Agent"]
        assert agent.startswith("KukistiBot")
        assert "untappd" not in agent.lower()

    def test_no_hit(self, beer_command):
        empty = {"response": {"found": 0, "beers": {"count": 0, "items": []}}}
        with patch.object(beer_command.session, "get", side_effect=replies(empty)) as get:
            assert beer_command.execute("asdfgh") == "No beer found for 'asdfgh'. (via Untappd)"
        assert get.call_count == 1

    @pytest.mark.parametrize("body", [{}, {"response": None}, [], {"response": {"beers": {"items": [{}]}}},
                                      search_reply(bid="3839"), search_reply(bid=None)])
    def test_odd_search_reply_is_no_hit_not_a_crash(self, beer_command, body):
        with patch.object(beer_command.session, "get", side_effect=replies(body)):
            assert beer_command.execute("kbs").startswith("No beer found")

    @pytest.mark.parametrize("body", [{}, {"response": {}}, {"response": {"beer": []}}, info_reply(beer_name=None)])
    def test_odd_info_reply_is_an_error_line(self, beer_command, body):
        with patch.object(beer_command.session, "get", side_effect=replies(search_reply(), body)):
            assert beer_command.execute("kbs") == "Error: Unexpected reply from Untappd. (via Untappd)"

    def test_rate_limit_reply(self, beer_command):
        with patch.object(beer_command.session, "get",
                          side_effect=replies(untappd_response({}, status_code=429, reason="Too Many Requests"))):
            assert "hourly limit is used up" in beer_command.execute("kbs")

    @pytest.mark.parametrize("status, reason", [
        (500, "Server Error"),
        (401, "Unauthorized"),  # a key revoked or expired while the bot runs
        (403, "Forbidden"),
    ])
    def test_http_error_never_shows_the_key(self, beer_command, status, reason, capsys):
        with patch.object(beer_command.session, "get",
                          side_effect=replies(untappd_response({}, status_code=status, reason=reason))):
            result = beer_command.execute("kbs")
        assert result == f"Error: Untappd returned HTTP {status} {reason}."
        journal = capsys.readouterr().out
        for text in (result, journal):
            assert "test-id" not in text and "test-secret" not in text
        refused = f"Untappd: failed with HTTP {status}: the key was refused"
        assert (refused in journal) is (status in (401, 403))

    @pytest.mark.parametrize("exc", [
        requests.exceptions.ConnectionError("https://api.untappd.com/v4/search/beer?client_secret=test-secret"),
        requests.exceptions.Timeout("https://api.untappd.com/v4/search/beer?client_secret=test-secret"),
    ])
    def test_network_error_never_shows_the_url(self, beer_command, exc):
        with patch.object(beer_command.session, "get", side_effect=exc):
            result = beer_command.execute("kbs")
        assert result.startswith("Error:")
        assert "test-secret" not in result and "test-id" not in result and "http" not in result

    def test_a_repeat_is_answered_from_memory(self, beer_command):
        with patch.object(beer_command.session, "get",
                          side_effect=replies(search_reply(), info_reply())) as get:
            assert beer_command.execute("KBS") == EXPECTED
            assert beer_command.execute("kbs") == EXPECTED
        assert get.call_count == 2

    def test_a_miss_is_remembered_too(self, beer_command):
        empty = {"response": {"beers": {"items": []}}}
        with patch.object(beer_command.session, "get", side_effect=replies(empty)) as get:
            beer_command.execute("asdfgh")
            assert beer_command.execute("asdfgh").startswith("No beer found")
        assert get.call_count == 1

    def test_the_memory_expires(self, beer_command):
        clock = [1000.0]
        with patch("beer_command.time.monotonic", side_effect=lambda: clock[0]), \
             patch.object(beer_command.session, "get",
                          side_effect=replies(search_reply(), info_reply(), search_reply(), info_reply())) as get:
            beer_command.execute("kbs")
            clock[0] += BeerCommand.CACHE_SECONDS + 1
            beer_command.execute("kbs")
            assert get.call_count == 4
            assert len(beer_command._cache) == 2  # the expired entries were dropped

    def test_a_long_query_is_cut(self, beer_command):
        empty = {"response": {"beers": {"items": []}}}
        with patch.object(beer_command.session, "get", side_effect=replies(empty)) as get:
            beer_command.execute("x" * 500)
        assert len(get.call_args.kwargs["params"]["q"]) == BeerCommand.MAX_QUERY_CHARS


def trending_item(count, name, brewery="Brewery", bid=None):
    return {"total_count": count, "your_count": 0,
            "beer": {"bid": bid if bid is not None else count, "beer_name": name, "beer_style": "IPA", "beer_abv": 6},
            "brewery": {"brewery_name": brewery}}


def trending_reply(macro=(), micro=()):
    return {"meta": {"code": 200}, "response": {
        "macro": {"count": len(macro), "items": list(macro)},
        "micro": {"count": len(micro), "items": list(micro)}}}


@pytest.fixture
def trending_command(monkeypatch):
    monkeypatch.setenv("UNTAPPD_CLIENT_ID", "test-id")
    monkeypatch.setenv("UNTAPPD_CLIENT_SECRET", "test-secret")
    return TrendingCommand()


class TestFormatTrending:
    def test_both_lists_merged_most_checkins_first_top_three_with_links(self):
        reply = trending_reply(
            macro=[trending_item(379, "Radar Screen", "Moersleutel"), trending_item(340, "Guinness Draught", "Guinness"),
                   trending_item(10, "Last")],
            micro=[trending_item(624, "Light the Lamp", "Mason Ale Works"), trending_item(419, "Hollows", "The Hollows"),
                   trending_item(320, "Ein Pale Ale", "Einbecker")])["response"]
        assert format_trending(reply) == (
            f"Trending: {BOLD}Light the Lamp{BOLD} (Mason Ale Works) 624 check-ins https://untappd.com/b/beer/624, "
            f"{BOLD}Hollows{BOLD} (The Hollows) 419 check-ins https://untappd.com/b/beer/419, "
            f"{BOLD}Radar Screen{BOLD} (Moersleutel) 379 check-ins https://untappd.com/b/beer/379 (via Untappd)")

    def test_more_can_be_asked_for_within_the_cap(self):
        reply = trending_reply(micro=[trending_item(10 - i, f"B{i}") for i in range(5)])["response"]
        assert format_trending(reply, limit=5).count("https://untappd.com/b/beer/") == 5

    def test_a_beer_in_both_lists_is_shown_once(self):
        reply = trending_reply(macro=[trending_item(5, "Same", bid=1)], micro=[trending_item(5, "Same", bid=1)])
        assert format_trending(reply["response"]) == (
            f"Trending: {BOLD}Same{BOLD} (Brewery) 5 check-ins https://untappd.com/b/beer/1 (via Untappd)")

    def test_odd_entries_are_skipped(self):
        reply = trending_reply(macro=["x", {"beer": None}, {"total_count": "5", "beer": {"beer_name": "A"}},
                                      {"total_count": True, "beer": {"beer_name": "B"}},
                                      {"total_count": 3, "beer": {"beer_name": "C", "bid": [1]}, "brewery": None},
                                      {"total_count": 2, "beer": {"beer_name": " "}}])
        assert format_trending(reply["response"]) == f"Trending: {BOLD}C{BOLD} 3 check-ins (via Untappd)"  # no id, no link

    @pytest.mark.parametrize("rating, shown", [(4.36727, "4.37/5, "), (3, "3.00/5, "), (0, ""), (-1, ""),
                                               (True, ""), ("4.1", ""), (None, "")])
    def test_a_rating_is_shown_only_when_it_is_a_real_one(self, rating, shown):
        reply = trending_reply(micro=[trending_item(5, "A", bid=1)])["response"]
        assert format_trending(reply, ratings={1: rating}) == (
            f"Trending: {BOLD}A{BOLD} (Brewery) {shown}5 check-ins https://untappd.com/b/beer/1 (via Untappd)")

    def test_an_overlong_first_entry_keeps_its_rating_count_and_link(self):
        reply = trending_reply(micro=[trending_item(4321, "N" * 500)])["response"]
        line = format_trending(reply, ratings={4321: 3.9})
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.endswith(f"...{BOLD} 3.90/5, 4321 check-ins https://untappd.com/b/beer/4321 (via Untappd)")

    def test_a_true_or_text_id_gets_no_link(self):
        reply = trending_reply(micro=[trending_item(5, "A", bid=True), trending_item(4, "B", bid="7")])
        assert format_trending(reply["response"]) == (
            f"Trending: {BOLD}A{BOLD} (Brewery) 5 check-ins, {BOLD}B{BOLD} (Brewery) 4 check-ins (via Untappd)")

    @pytest.mark.parametrize("reply", [None, [], {}, {"macro": None, "micro": {"items": "x"}}, trending_reply()["response"]])
    def test_nothing_to_show_gives_none(self, reply):
        assert format_trending(reply) is None

    def test_the_line_stops_before_it_gets_too_long(self):
        reply = trending_reply(micro=[trending_item(100 - i, "N" * 120) for i in range(5)])["response"]
        line = format_trending(reply)
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.count("N" * 120) == 2

    def test_one_overlong_entry_is_cut_but_keeps_its_count(self):
        reply = trending_reply(micro=[trending_item(4321, "N" * 500)])["response"]
        line = format_trending(reply)
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.startswith(f"Trending: {BOLD}NNN")
        assert line.endswith(f"...{BOLD} 4321 check-ins https://untappd.com/b/beer/4321 (via Untappd)")

    def test_the_cap_counts_bytes_not_characters(self):
        reply = trending_reply(micro=[trending_item(100 - i, "Ä" * 80) for i in range(5)])["response"]
        line = format_trending(reply)
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.count("Ä" * 80) == 1


class TestTrendingCommand:
    def test_takes_no_arguments_and_has_help(self):
        assert TrendingCommand.ALLOW_ARGS is False
        assert TrendingCommand.HELP == "!trending"

    def test_the_list_then_each_beers_rating_then_from_memory(self, trending_command):
        body = trending_reply(micro=[trending_item(7, "Beer")])
        with patch.object(trending_command.session, "get", side_effect=replies(body, info_reply(bid=7))) as get:
            line = (f"Trending: {BOLD}Beer{BOLD} (Brewery) 4.37/5, 7 check-ins https://untappd.com/b/beer/7"
                    " (via Untappd)")
            assert trending_command.execute() == line
            assert trending_command.execute() == line
        assert get.call_count == 2
        first, second = get.call_args_list
        assert first.args[0] == "https://api.untappd.com/v4/beer/trending"
        assert first.kwargs["params"] == {"client_id": "test-id", "client_secret": "test-secret"}
        assert second.args[0] == "https://api.untappd.com/v4/beer/info/7"

    def test_each_of_the_three_beers_shown_gets_its_own_rating(self, trending_command):
        body = trending_reply(micro=[trending_item(9, "A"), trending_item(8, "B"), trending_item(7, "C"),
                                     trending_item(6, "D")])
        infos = [info_reply(bid=9, rating_score=4.1), info_reply(bid=8, rating_score=3.456),
                 info_reply(bid=7, rating_score=0)]
        with patch.object(trending_command.session, "get", side_effect=replies(body, *infos)) as get:
            line = trending_command.execute()
        assert get.call_count == 4  # not the fourth beer, which isn't shown
        assert f"{BOLD}A{BOLD} (Brewery) 4.10/5, 9 check-ins" in line
        assert f"{BOLD}B{BOLD} (Brewery) 3.46/5, 8 check-ins" in line
        assert f"{BOLD}C{BOLD} (Brewery) 7 check-ins" in line  # 0: nobody has rated it yet
        assert "D" not in line.replace("(via Untappd)", "")

    def test_a_failed_rating_lookup_leaves_the_rest_without_one_and_the_line_still_goes_out(self, trending_command):
        body = trending_reply(micro=[trending_item(9, "A"), trending_item(8, "B"), trending_item(7, "C")])
        failing = untappd_response({}, status_code=503, reason="Unavailable")
        with patch.object(trending_command.session, "get",
                          side_effect=replies(body, info_reply(bid=9), failing)) as get:
            line = trending_command.execute()
        assert get.call_count == 3  # no call for C after B's failed
        assert f"{BOLD}A{BOLD} (Brewery) 4.37/5, 9 check-ins" in line
        assert f"{BOLD}B{BOLD} (Brewery) 8 check-ins" in line and f"{BOLD}C{BOLD} (Brewery) 7 check-ins" in line

    @pytest.mark.parametrize("spare, calls", [(0, 4), (-1, 1)])
    def test_ratings_are_asked_for_only_while_the_reserve_stays_whole(self, trending_command, fresh_budget,
                                                                       spare, calls):
        # After the list's own call, the three ratings need RATINGS_RESERVE + 3 calls still available.
        for _ in range(fresh_budget.max_calls - 1 - beer_module.RATINGS_RESERVE - 3 - spare):
            fresh_budget.take()
        body = trending_reply(micro=[trending_item(9, "A"), trending_item(8, "B"), trending_item(7, "C")])
        infos = [info_reply(bid=bid) for bid in (9, 8, 7)]
        with patch.object(trending_command.session, "get", side_effect=replies(body, *infos)) as get:
            line = trending_command.execute()
        assert get.call_count == calls
        rated = f"Trending: {BOLD}A{BOLD} (Brewery) 4.37/5, 9 check-ins"
        assert line.startswith(rated if calls == 4 else f"Trending: {BOLD}A{BOLD} (Brewery) 9 check-ins")

    def test_beers_without_an_id_get_no_rating_lookup(self, trending_command):
        body = trending_reply(micro=[trending_item(9, "A", bid="x")])
        with patch.object(trending_command.session, "get", side_effect=replies(body)) as get:
            assert trending_command.execute() == f"Trending: {BOLD}A{BOLD} (Brewery) 9 check-ins (via Untappd)"
        assert get.call_count == 1

    def test_an_empty_or_odd_reply_is_an_error_line_and_not_remembered(self, trending_command):
        with patch.object(trending_command.session, "get", side_effect=replies({}, {"response": {}})) as get:
            assert trending_command.execute() == "Error: Unexpected reply from Untappd. (via Untappd)"
            assert trending_command.execute() == "Error: Unexpected reply from Untappd. (via Untappd)"
        assert get.call_count == 2

    def test_rate_limit_and_errors(self, trending_command, monkeypatch):
        with patch.object(trending_command.session, "get", side_effect=replies(untappd_response({}, status_code=429))):
            assert "hourly limit is used up" in trending_command.execute()
        monkeypatch.setattr(beer_module, "BUDGET", CallBudget())
        with patch.object(trending_command.session, "get",
                          side_effect=replies(untappd_response({}, status_code=503, reason="Unavailable"))):
            assert trending_command.execute() == "Error: Untappd returned HTTP 503 Unavailable."

    def test_missing_keys(self, monkeypatch):
        monkeypatch.delenv("UNTAPPD_CLIENT_ID", raising=False)
        monkeypatch.delenv("UNTAPPD_CLIENT_SECRET", raising=False)
        with patch("beer_command.load_dotenv"):
            assert "UNTAPPD_CLIENT_ID" in TrendingCommand().execute()


def brewery_search_reply(brewery_id=58973):
    return {"response": {"found": 1, "brewery": {"count": 1, "items": [
        {"brewery": {"brewery_id": brewery_id, "brewery_name": "Sori Brewing", "beer_count": 0}}]}}}


def brewery_info_reply(**overrides):
    brewery = {
        "brewery_id": 58973,
        "brewery_name": "Sori Brewing",
        "brewery_type": "Micro Brewery",
        "country_name": "Estonia",
        "beer_count": 0,
        "location": {"brewery_city": "Tallinn", "brewery_state": "Harju maakond"},
        "rating": {"count": 398268, "rating_score": 3.763},
        "stats": {"total_count": 453375, "monthly_count": 80},
    }
    brewery.update(overrides)
    return {"response": {"brewery": brewery}}


BREWERY_LINE = (f"Brewery: {BOLD}Sori Brewing{BOLD} (Micro Brewery, Tallinn, Estonia) - 3.76/5 from 453k check-ins - "
                "https://untappd.com/brewery/58973 (via Untappd)")


@pytest.fixture
def brewery_command(monkeypatch):
    monkeypatch.setenv("UNTAPPD_CLIENT_ID", "test-id")
    monkeypatch.setenv("UNTAPPD_CLIENT_SECRET", "test-secret")
    return BreweryCommand()


class TestFormatBrewery:
    def test_full_line_without_the_unreliable_beer_count(self):
        assert format_brewery(brewery_info_reply()["response"]["brewery"]) == BREWERY_LINE

    def test_missing_fields_are_left_out(self):
        line = format_brewery({"brewery_id": 1, "brewery_name": "Tiny", "location": None, "rating": [],
                               "stats": None, "country_name": 5})
        assert line == f"Brewery: {BOLD}Tiny{BOLD} - no rating yet - https://untappd.com/brewery/1 (via Untappd)"

    @pytest.mark.parametrize("brewery", [{}, {"brewery_name": "X"}, {"brewery_id": 1},
                                         {"brewery_id": "1", "brewery_name": "X"}, {"brewery_id": 1, "brewery_name": ""}])
    def test_no_name_or_id_gives_none(self, brewery):
        assert format_brewery(brewery) is None


class TestBreweryCommand:
    def test_no_args_returns_usage(self, brewery_command):
        assert brewery_command.execute("").startswith("Usage: !brewery <name>")

    def test_search_then_brewery_info(self, brewery_command):
        with patch.object(brewery_command.session, "get",
                          side_effect=replies(brewery_search_reply(), brewery_info_reply())) as get:
            assert brewery_command.execute("sori  brewing") == BREWERY_LINE
            assert brewery_command.execute("SORI BREWING") == BREWERY_LINE
        search, info = get.call_args_list
        assert search.args[0] == "https://api.untappd.com/v4/search/brewery"
        assert search.kwargs["params"]["q"] == "sori brewing"
        assert info.args[0] == "https://api.untappd.com/v4/brewery/info/58973"
        assert info.kwargs["params"]["compact"] == "true"

    def test_no_hit(self, brewery_command):
        empty = {"response": {"found": 0, "brewery": {"count": 0, "items": []}}}
        with patch.object(brewery_command.session, "get", side_effect=replies(empty)):
            assert brewery_command.execute("zzzq") == "No brewery found for 'zzzq'. (via Untappd)"

    @pytest.mark.parametrize("body", [{}, {"response": {"brewery": []}}, brewery_search_reply(brewery_id="58973")])
    def test_odd_search_reply_is_no_hit(self, brewery_command, body):
        with patch.object(brewery_command.session, "get", side_effect=replies(body)):
            assert brewery_command.execute("sori").startswith("No brewery found")

    def test_odd_info_reply_is_an_error_line(self, brewery_command):
        with patch.object(brewery_command.session, "get",
                          side_effect=replies(brewery_search_reply(), {"response": {"brewery": None}})):
            assert brewery_command.execute("sori") == "Error: Unexpected reply from Untappd. (via Untappd)"

    def test_rate_limit_and_missing_keys(self, brewery_command, monkeypatch):
        with patch.object(brewery_command.session, "get", side_effect=replies(untappd_response({}, status_code=429))):
            assert "hourly limit is used up" in brewery_command.execute("sori")
        monkeypatch.delenv("UNTAPPD_CLIENT_ID")
        with patch("beer_command.load_dotenv"):
            assert "UNTAPPD_CLIENT_ID" in BreweryCommand().execute("sori")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TestCallBudget:
    def test_at_most_max_calls_in_the_window(self):
        clock = FakeClock()
        budget = CallBudget(max_calls=3, window=3600, clock=clock)
        taken = []
        for _ in range(4):
            taken.append(budget.take())
            clock.now += 10
        assert taken == [True, True, True, False]
        clock.now = 1000 + 3599
        assert budget.take() is False
        clock.now = 1000 + 3600  # the first call has left the window, the second hasn't
        assert budget.take() is True
        assert budget.take() is False

    def test_spent_pauses_every_call_until_the_pause_is_over(self):
        clock = FakeClock()
        budget = CallBudget(max_calls=90, pause=600, clock=clock)
        budget.spent()
        assert budget.take() is False
        clock.now += 599
        assert budget.take() is False
        clock.now += 1
        assert budget.take() is True

    def test_a_refused_call_is_not_counted(self):
        clock = FakeClock()
        budget = CallBudget(max_calls=1, clock=clock)
        budget.spent()
        assert budget.take() is False
        clock.now += budget.pause
        assert budget.take() is True

    @pytest.mark.parametrize("headers, expected", [({"X-Ratelimit-Remaining": "42"}, 42), ({"X-Ratelimit-Remaining": "0"}, 0),
                                                   ({}, None), ({"X-Ratelimit-Remaining": "lots"}, None)])
    def test_remaining_calls(self, headers, expected):
        assert remaining_calls(headers) == expected


def with_headers(response, **headers):
    response.headers = {key.replace("_", "-"): value for key, value in headers.items()}
    return response


class TestTheBudgetInTheCommands:
    def test_one_user_cannot_spend_more_than_the_budget(self, beer_command, monkeypatch):
        monkeypatch.setattr(beer_module, "BUDGET", CallBudget(max_calls=5))
        empty = {"response": {"beers": {"items": []}}}
        with patch.object(beer_command.session, "get", side_effect=replies(*[empty] * 5)) as get:
            results = [beer_command.execute(f"xq{i}") for i in range(10)]
        assert get.call_count == 5
        assert all(r.startswith("No beer found") for r in results[:5])
        assert all("hourly limit is used up" in r for r in results[5:])

    def test_the_three_commands_share_one_budget(self, beer_command, brewery_command, trending_command, monkeypatch):
        monkeypatch.setattr(beer_module, "BUDGET", CallBudget(max_calls=2))
        with patch.object(beer_command.session, "get", side_effect=replies({"response": {"beers": {"items": []}}})), \
             patch.object(brewery_command.session, "get", side_effect=replies({"response": {"brewery": {"items": []}}})), \
             patch.object(trending_command.session, "get") as trending_get:
            beer_command.execute("a")
            brewery_command.execute("b")
            assert "hourly limit is used up" in trending_command.execute()
        trending_get.assert_not_called()

    def test_after_a_429_no_call_is_made_until_the_pause_is_over(self, beer_command, fresh_budget):
        clock = FakeClock()
        fresh_budget.clock = clock
        limited = untappd_response({}, status_code=429, reason="Too Many Requests")
        with patch.object(beer_command.session, "get", side_effect=replies(limited, search_reply(), info_reply())) as get:
            assert "hourly limit is used up" in beer_command.execute("kbs")
            assert "hourly limit is used up" in beer_command.execute("other")
            assert get.call_count == 1
            clock.now += fresh_budget.pause
            assert beer_command.execute("kbs") == EXPECTED
        assert get.call_count == 3

    @pytest.mark.parametrize("last", ["10", "0"])
    def test_a_reply_with_few_calls_left_is_shown_then_calls_pause(self, beer_command, fresh_budget, last):
        clock = FakeClock()
        fresh_budget.clock = clock
        search = with_headers(untappd_response(search_reply()), X_Ratelimit_Remaining="11")
        info = with_headers(untappd_response(info_reply()), X_Ratelimit_Remaining=last)
        with patch.object(beer_command.session, "get", side_effect=[search, info]) as get:
            assert beer_command.execute("kbs") == EXPECTED
            assert "hourly limit is used up" in beer_command.execute("guinness")
        assert get.call_count == 2

    def test_a_search_with_few_calls_left_pauses_before_the_info_call(self, beer_command):
        search = with_headers(untappd_response(search_reply()), X_Ratelimit_Remaining="10")
        with patch.object(beer_command.session, "get", side_effect=[search]) as get:
            assert "hourly limit is used up" in beer_command.execute("kbs")
        assert get.call_count == 1

    def test_a_cached_answer_needs_no_budget(self, beer_command, fresh_budget):
        with patch.object(beer_command.session, "get", side_effect=replies(search_reply(), info_reply())):
            beer_command.execute("kbs")
        fresh_budget.spent()
        with patch.object(beer_command.session, "get") as get:
            assert beer_command.execute("kbs") == EXPECTED
        get.assert_not_called()


class TestTheLineNeverStartsWithCatalogueText:
    """Anyone can add to Untappd's catalogue, so a name must never lead the line (it could pass for a
    tracker line such as FINAL:)."""

    def test_a_beer_named_like_a_tracker_line(self):
        line = format_beer({**info_reply()["response"]["beer"], "beer_name": "FINAL: Kärpät 3-2 Tappara"})
        assert line.startswith(f"Beer: {BOLD}FINAL: Kärpät 3-2 Tappara{BOLD} (")

    def test_a_brewery_named_like_a_tracker_line(self):
        line = format_brewery({**brewery_info_reply()["response"]["brewery"], "brewery_name": "GOAL: Tappara 1-0"})
        assert line.startswith(f"Brewery: {BOLD}GOAL: Tappara 1-0{BOLD} (")


class TestTheLineFitsInOneIrcLine:
    @pytest.mark.parametrize("text, max_bytes, expected", [("short", 10, "short"), ("abcdefghij", 10, "abcdefghij"),
                                                           ("abcdefghijk", 10, "abcdefg..."), ("ääääää", 8, "ää..."),
                                                           ("ab   cdefgh", 8, "ab...")])
    def test_cut_to_bytes(self, text, max_bytes, expected):
        assert cut_to_bytes(text, max_bytes) == expected
        assert len(cut_to_bytes(text, max_bytes).encode("utf-8")) <= max_bytes

    def test_a_long_beer_name_is_cut_and_the_tail_kept(self):
        line = format_beer({**info_reply()["response"]["beer"], "beer_name": "Pastry Ä" * 80})
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.startswith(f"Beer: {BOLD}Pastry Ä")
        assert line.endswith(f"...{BOLD} - 4.37/5 from 382k check-ins - https://untappd.com/b/founders-brewing-co-kbs/3839 (via Untappd)")

    def test_a_long_brewery_name_is_cut_and_the_tail_kept(self):
        line = format_brewery({**brewery_info_reply()["response"]["brewery"], "brewery_name": "Ö" * 300})
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.endswith(f"...{BOLD} - 3.76/5 from 453k check-ins - https://untappd.com/brewery/58973 (via Untappd)")

    def test_a_cut_in_the_details_keeps_the_whole_name_in_bold(self):
        line = format_beer({**info_reply()["response"]["beer"], "beer_style": "Ö" * 300})
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES
        assert line.startswith(f"Beer: {BOLD}KBS{BOLD} (ÖÖ")
        assert line.endswith("... - 4.37/5 from 382k check-ins - https://untappd.com/b/founders-brewing-co-kbs/3839 (via Untappd)")

    @pytest.mark.parametrize("line", [
        format_beer({**info_reply()["response"]["beer"], "beer_name": "Ä" * 400}),
        format_beer({**info_reply()["response"]["beer"], "beer_style": "Ä" * 400}),
        format_brewery({**brewery_info_reply()["response"]["brewery"], "brewery_name": "Ö" * 400}),
        format_trending(trending_reply(micro=[trending_item(1, "N" * 500)])["response"]),
        format_trending(trending_reply(micro=[trending_item(1, "N", "B" * 500)])["response"]),
        format_trending(trending_reply(micro=[trending_item(9 - i, "N" * 90) for i in range(3)])["response"]),
    ])
    def test_a_cut_never_leaves_bold_on_for_the_rest_of_the_line(self, line):
        # Bold is a toggle: an odd count would leave everything after the last one in bold.
        assert line.count(BOLD) % 2 == 0 and line.count(BOLD) >= 2
        assert len(line.encode("utf-8")) <= MAX_LINE_BYTES

    def test_a_long_slug_becomes_the_placeholder(self):
        line = format_beer({**info_reply()["response"]["beer"], "beer_slug": "a" * 101})
        assert "https://untappd.com/b/beer/3839 " in line
        line = format_beer({**info_reply()["response"]["beer"], "beer_slug": "a" * 100})
        assert f"https://untappd.com/b/{'a' * 100}/3839 " in line

    def test_a_normal_line_is_unchanged(self):
        assert format_beer(info_reply()["response"]["beer"]) == EXPECTED


class TestNoRedirects:
    def test_requests_never_follow_a_redirect(self, beer_command):
        with patch.object(beer_command.session, "get", side_effect=replies(search_reply(), info_reply())) as get:
            beer_command.execute("kbs")
        assert all(call.kwargs["allow_redirects"] is False for call in get.call_args_list)

    @pytest.mark.parametrize("status", [301, 302, 307, 308])
    def test_a_redirect_is_an_unexpected_reply(self, beer_command, status):
        moved = untappd_response({}, status_code=status, reason="Moved")
        with patch.object(beer_command.session, "get", side_effect=[moved]) as get:
            assert beer_command.execute("kbs") == "Error: Unexpected reply from Untappd. (via Untappd)"
        assert get.call_count == 1

    def test_trending_refuses_a_redirect_too(self, trending_command):
        with patch.object(trending_command.session, "get", side_effect=[untappd_response({}, status_code=302)]) as get:
            assert trending_command.execute() == "Error: Unexpected reply from Untappd. (via Untappd)"
        assert get.call_args.kwargs["allow_redirects"] is False

