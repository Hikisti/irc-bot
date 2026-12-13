from unittest.mock import patch

import pytest
import requests

import database
import user_settings
from weather import WeatherCommand
from tests.conftest import make_json_response as make_response


@pytest.fixture
def weather_command(monkeypatch):
    monkeypatch.setenv("WEATHER_API_KEY", "test-key")
    return WeatherCommand()


class TestWeatherCommand:
    def test_missing_api_key_returns_error_without_crashing(self, monkeypatch):
        monkeypatch.delenv("WEATHER_API_KEY", raising=False)
        with patch("weather.load_dotenv"):
            wc = WeatherCommand()
        assert "WEATHER_API_KEY is not set" in wc.execute("austin")

    def test_no_args_returns_usage_error(self, weather_command):
        assert "Usage:" in weather_command.execute("")

    def test_happy_path_includes_humidity(self, weather_command):
        data = {
            "location": {"name": "Austin", "country": "United States of America"},
            "current": {
                "condition": {"text": "Sunny"},
                "temp_c": 32,
                "temp_f": 90,
                "feelslike_c": 34,
                "feelslike_f": 93,
                "wind_kph": 11.2,
                "wind_dir": "NE",
                "humidity": 45,
            },
        }
        with patch.object(weather_command.session, "get", return_value=make_response(data)):
            result = weather_command.execute("austin")

        assert result == (
            "Current weather in Austin, United States of America: Sunny, "
            "32°C (90°F) (feels like 34°C/93°F). Wind: NE 3.1 m/s. Humidity: 45%."
        )

    def test_city_and_country_are_parsed(self, weather_command):
        data = {
            "location": {"name": "Paris", "country": "France"},
            "current": {
                "condition": {"text": "Cloudy"},
                "temp_c": 18,
                "temp_f": 64,
                "feelslike_c": 17,
                "feelslike_f": 63,
                "wind_kph": 7.2,
                "wind_dir": "W",
                "humidity": 60,
            },
        }
        with patch.object(weather_command.session, "get", return_value=make_response(data)) as mock_get:
            weather_command.execute("paris, france")

        params = mock_get.call_args.kwargs["params"]
        assert params["q"] == "paris,france"

    def test_missing_humidity_falls_back_to_placeholder(self, weather_command):
        data = {
            "location": {"name": "Austin", "country": "United States of America"},
            "current": {
                "condition": {"text": "Sunny"},
                "temp_c": 32,
                "temp_f": 90,
                "feelslike_c": 34,
                "feelslike_f": 93,
                "wind_kph": 11.2,
                "wind_dir": "NE",
            },
        }
        with patch.object(weather_command.session, "get", return_value=make_response(data)):
            result = weather_command.execute("austin")

        assert "Humidity: ?%." in result

    def test_unexpected_payload_returns_error(self, weather_command):
        with patch.object(weather_command.session, "get", return_value=make_response({"foo": "bar"})):
            result = weather_command.execute("austin")
        assert result.startswith("Error:")

    def test_invalid_json_returns_friendly_error_not_a_contact_failure(self, weather_command):
        # Regression test: requests.exceptions.JSONDecodeError (raised by
        # response.json() on a non-JSON body) is also a RequestException,
        # so without format_request_error's dedicated branch this used to
        # be misreported as "Failed to contact Weather API" even though
        # the server did respond.
        resp = make_response({})
        resp.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "not json", 0)
        with patch.object(weather_command.session, "get", return_value=resp):
            result = weather_command.execute("austin")
        assert result == "Error: Invalid response from Weather API."

    def test_timeout_returns_friendly_error(self, weather_command):
        with patch.object(weather_command.session, "get", side_effect=requests.exceptions.Timeout):
            result = weather_command.execute("austin")
        assert "timed out" in result

    def test_connection_error_returns_friendly_error(self, weather_command):
        with patch.object(weather_command.session, "get", side_effect=requests.exceptions.ConnectionError):
            result = weather_command.execute("austin")
        assert "Could not connect" in result

    def test_http_error_returns_status_in_message(self, weather_command):
        error_response = make_response({}, status_code=404)
        with patch.object(weather_command.session, "get", return_value=error_response):
            result = weather_command.execute("nonexistent-city")
        assert "404" in result

    def test_an_unknown_place_says_so_instead_of_the_http_status(self, weather_command):
        # The service's answer for an unknown place, checked live 2026-12-13: HTTP 400 with code 1006.
        resp = make_response(NO_MATCHING_LOCATION, status_code=400, reason="Bad Request")
        with patch.object(weather_command.session, "get", return_value=resp):
            assert weather_command.execute("xqzvbnm") == "Error: the weather service found no place by that name."

    @pytest.mark.parametrize("body", [
        {"error": {"code": 1003, "message": "Parameter q is missing."}},
        {"error": "no matching location"},
        ["not", "an", "object"],
        {},
    ])
    def test_any_other_400_keeps_the_http_status(self, weather_command, body):
        resp = make_response(body, status_code=400, reason="Bad Request")
        with patch.object(weather_command.session, "get", return_value=resp):
            assert weather_command.execute("x") == "Error: Weather API returned HTTP 400 Bad Request."

    def test_a_400_without_json_keeps_the_http_status(self, weather_command):
        resp = make_response({}, status_code=400, reason="Bad Request")
        resp.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
        with patch.object(weather_command.session, "get", return_value=resp):
            assert weather_command.execute("x") == "Error: Weather API returned HTTP 400 Bad Request."

    def test_the_not_found_code_on_another_status_keeps_the_http_status(self, weather_command):
        resp = make_response(NO_MATCHING_LOCATION, status_code=500, reason="Internal Server Error")
        with patch.object(weather_command.session, "get", return_value=resp):
            assert weather_command.execute("x") == "Error: Weather API returned HTTP 500 Internal Server Error."


NO_MATCHING_LOCATION = {"error": {"code": 1006, "message": "No matching location found."}}

TAMPERE = {
    "location": {"name": "Tampere", "country": "Finland"},
    "current": {
        "condition": {"text": "Light snow"},
        "temp_c": -3,
        "temp_f": 27,
        "feelslike_c": -8,
        "feelslike_f": 18,
        "wind_kph": 18,
        "wind_dir": "N",
        "humidity": 90,
    },
}
TAMPERE_REPLY = (
    "Current weather in Tampere, Finland: Light snow, -3°C (27°F) (feels like -8°C/18°F). "
    "Wind: N 5.0 m/s. Humidity: 90%."
)


class TestSavedCity:
    """`!w set`, `!w unset` and a bare `!w`, as CommandHandler calls them (with channel and nick)."""

    @pytest.fixture
    def w(self, weather_command):
        return lambda args, channel="#c", nick="matti": weather_command.execute(args, channel=channel, nick=nick)

    def test_set_saves_a_place_the_service_found_and_shows_its_weather(self, weather_command, w):
        with patch.object(weather_command.session, "get", return_value=make_response(TAMPERE)) as mock_get:
            assert w("set Tampere") == f"Saved. {TAMPERE_REPLY}"
        assert mock_get.call_args.kwargs["params"]["q"] == "Tampere"
        assert user_settings.get("#c", "matti", user_settings.WEATHER) == "Tampere"

    def test_a_bare_call_shows_the_saved_city(self, weather_command, w):
        user_settings.save("#c", "matti", user_settings.WEATHER, "tampere, finland")
        with patch.object(weather_command.session, "get", return_value=make_response(TAMPERE)) as mock_get:
            assert w("") == TAMPERE_REPLY
        assert mock_get.call_args.kwargs["params"]["q"] == "tampere,finland"

    def test_the_saved_city_is_the_nicks_own_in_that_channel(self, weather_command, w):
        user_settings.save("#c", "matti", user_settings.WEATHER, "Tampere")
        with patch.object(weather_command.session, "get") as mock_get:
            assert w("", nick="maija") == WeatherCommand.USAGE
            assert w("", channel="#other") == WeatherCommand.USAGE
        mock_get.assert_not_called()

    def test_a_bare_call_with_nothing_saved_gives_usage(self, w):
        assert w("   ") == WeatherCommand.USAGE

    def test_a_city_given_is_used_even_with_one_saved(self, weather_command, w):
        user_settings.save("#c", "matti", user_settings.WEATHER, "Oulu")
        with patch.object(weather_command.session, "get", return_value=make_response(TAMPERE)) as mock_get:
            assert w("tampere") == TAMPERE_REPLY
        assert mock_get.call_args.kwargs["params"]["q"] == "tampere"
        assert user_settings.get("#c", "matti", user_settings.WEATHER) == "Oulu"

    def test_a_place_the_service_does_not_find_is_not_saved(self, weather_command, w):
        user_settings.save("#c", "matti", user_settings.WEATHER, "Oulu")
        with patch.object(weather_command.session, "get", return_value=make_response(NO_MATCHING_LOCATION,
                                                                                     status_code=400,
                                                                                     reason="Bad Request")):
            reply = w("set Tampree")
        assert reply == "Error: the weather service found no place by that name. Nothing was saved."
        assert user_settings.get("#c", "matti", user_settings.WEATHER) == "Oulu"

    def test_set_without_a_place_gives_its_usage(self, weather_command, w):
        with patch.object(weather_command.session, "get") as mock_get:
            assert w("set").startswith("Usage: !weather set <city>")
            assert w("SET   ").startswith("Usage: !weather set <city>")
        mock_get.assert_not_called()

    def test_a_place_name_too_long_is_refused_before_any_lookup(self, weather_command, w):
        with patch.object(weather_command.session, "get") as mock_get:
            assert w("set " + "a" * 101).startswith("Error: a place name can be at most 100 characters")
        mock_get.assert_not_called()
        assert user_settings.get("#c", "matti", user_settings.WEATHER) is None

    def test_unset_forgets_the_saved_city(self, w):
        user_settings.save("#c", "matti", user_settings.WEATHER, "Oulu")
        assert w("unset") == "Your saved city was removed."
        assert user_settings.get("#c", "matti", user_settings.WEATHER) is None
        assert w("unset") == "You had no saved city."

    def test_without_a_nick_set_is_an_ordinary_lookup(self, weather_command):
        with patch.object(weather_command.session, "get", return_value=make_response(TAMPERE)) as mock_get:
            weather_command.execute("set tampere")
        assert mock_get.call_args.kwargs["params"]["q"] == "set tampere"


class TestSavedCityUnreachableDatabase:
    @pytest.fixture
    def w(self, weather_command, monkeypatch, tmp_path):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))
        return lambda args: weather_command.execute(args, channel="#c", nick="matti")

    def test_a_bare_call_gives_usage(self, w):
        assert w("") == WeatherCommand.USAGE

    def test_set_still_shows_the_weather_and_says_it_was_not_saved(self, weather_command, w):
        with patch.object(weather_command.session, "get", return_value=make_response(TAMPERE)):
            assert w("set Tampere") == f"{TAMPERE_REPLY} (Error: your city could not be saved.)"

    def test_unset_says_it_failed(self, w):
        assert w("unset") == "Error: your saved city could not be removed."


def test_the_api_is_called_over_https(weather_command):
    # The key is a query parameter: over plain http it went out unencrypted with every lookup.
    with patch.object(weather_command.session, "get", return_value=make_response({})) as mock_get:
        weather_command.execute("austin")
    assert mock_get.call_args.args[0].startswith("https://")
