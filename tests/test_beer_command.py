from unittest.mock import patch

import pytest
import requests

from beer_command import BeerCommand, format_abv, format_beer, format_count
from tests.conftest import make_json_response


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


EXPECTED = ("KBS (Stout - Imperial / Double, 12%, Founders Brewing Co.) - 4.37/5 from 382k check-ins - "
            "https://untappd.com/b/founders-brewing-co-kbs/3839 (via Untappd)")


@pytest.fixture
def beer_command(monkeypatch):
    monkeypatch.setenv("UNTAPPD_CLIENT_ID", "test-id")
    monkeypatch.setenv("UNTAPPD_CLIENT_SECRET", "test-secret")
    return BeerCommand()


def replies(*bodies):
    return [make_json_response(body) if isinstance(body, (dict, list)) else body for body in bodies]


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
        assert line == "Mystery - no rating yet - https://untappd.com/b/beer/5 (via Untappd)"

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
                          side_effect=replies(make_json_response({}, status_code=429, reason="Too Many Requests"))):
            assert "hourly limit is used up" in beer_command.execute("kbs")

    def test_http_error_never_shows_the_key(self, beer_command):
        with patch.object(beer_command.session, "get",
                          side_effect=replies(make_json_response({}, status_code=500, reason="Server Error"))):
            result = beer_command.execute("kbs")
        assert result == "Error: Untappd returned HTTP 500 Server Error."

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
