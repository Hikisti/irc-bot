import os
from dotenv import load_dotenv

from base_command import BaseCommand
from http_session import DEFAULT_TIMEOUT_SECONDS, make_session
from request_errors import format_request_error
import user_settings

class WeatherCommand(BaseCommand):
    """Fetches current weather for a given city, or for the city the asking nick saved in the channel."""

    ALIASES = ("!weather", "!w")
    HELP = "!weather <city> or set <city>"
    needs_nick = True  # the saved city is the nick's own, in that channel

    USAGE = ("Usage: !weather <city> or !weather <city>,<country> (e.g., !weather austin); "
             "!weather set <city> saves yours for a bare !weather, !weather unset forgets it")
    MAX_PLACE_CHARS = 100  # far longer than any place name; the value is stored and sent on as given
    NOT_FOUND = "Error: the weather service found no place by that name."
    NO_MATCHING_LOCATION = 1006  # the service's error code, sent with HTTP 400, for a place it does not know

    def __init__(self):
        load_dotenv()  # Load environment variables from .env
        self.api_key = os.getenv("WEATHER_API_KEY")
        self.base_url = "https://api.weatherapi.com/v1/current.json"
        self.session = make_session("KukistiBot-Weather/1.0")

    def execute(self, args, channel=None, nick=None):
        words = (args or "").split(maxsplit=1)
        if not words:
            saved = user_settings.get(channel, nick, user_settings.WEATHER) if channel and nick else None
            return self._lookup(saved)[0] if saved else self.USAGE
        if channel and nick and words[0].lower() == "set":
            return self._save(channel, nick, words[1] if len(words) > 1 else "")
        if channel and nick and words[0].lower() == "unset" and len(words) == 1:
            return self._forget(channel, nick)
        return self._lookup(args)[0]

    def _save(self, channel, nick, place):
        place = place.strip()
        if not place:
            return "Usage: !weather set <city> or !weather set <city>,<country>"
        if len(place) > self.MAX_PLACE_CHARS:
            return f"Error: a place name can be at most {self.MAX_PLACE_CHARS} characters."
        reply, found = self._lookup(place)
        if not found:  # only a place the weather service knows is saved, so a typo shows now and not later
            return f"{reply} Nothing was saved."
        if not user_settings.save(channel, nick, user_settings.WEATHER, place):
            return f"{reply} (Error: your city could not be saved.)"
        return f"Saved. {reply}"

    def _forget(self, channel, nick):
        deleted = user_settings.delete(channel, nick, user_settings.WEATHER)
        if deleted is None:
            return "Error: your saved city could not be removed."
        return "Your saved city was removed." if deleted else "You had no saved city."

    def _lookup(self, args):
        """(the reply, whether it is the weather of a place found) for a city or `city,country`."""
        if not self.api_key:
            return "Error: WEATHER_API_KEY is not set in environment.", False

        try:
            # Parse city and optional country
            location_parts = args.split(",", 1)
            city = location_parts[0].strip()
            country = location_parts[1].strip() if len(location_parts) > 1 else ""

            # Construct API request
            query = f"{city},{country}" if country else city
            params = {"key": self.api_key, "q": query, "aqi": "no"}

            response = self.session.get(self.base_url, params=params, timeout=DEFAULT_TIMEOUT_SECONDS)
            if self._is_unknown_place(response):
                return self.NOT_FOUND, False
            response.raise_for_status()  # Raises error for HTTP 4xx and 5xx responses
            data = response.json()

            # Validate response structure
            if "location" not in data or "current" not in data:
                return "Error: Unexpected response from weather API.", False

            location = data["location"].get("name", "Unknown location")
            country = data["location"].get("country", "Unknown country")
            condition = data["current"].get("condition", {}).get("text", "Unknown condition")
            temp_c = data["current"].get("temp_c", "?")
            temp_f = data["current"].get("temp_f", "?")
            feels_like_c = data["current"].get("feelslike_c", "?")
            feels_like_f = data["current"].get("feelslike_f", "?")
            wind_kph = data["current"].get("wind_kph", 0)
            wind_dir = data["current"].get("wind_dir", "?")
            humidity = data["current"].get("humidity", "?")

            return (
                f"Current weather in {location}, {country}: {condition}, "
                f"{temp_c}°C ({temp_f}°F) (feels like {feels_like_c}°C/{feels_like_f}°F). "
                f"Wind: {wind_dir} {wind_kph / 3.6:.1f} m/s. Humidity: {humidity}%."
            ), True

        except Exception as e:
            return format_request_error(e, "Weather API"), False

    @classmethod
    def _is_unknown_place(cls, response):
        """Whether the service answered that it knows no place by the name asked for."""
        if response.status_code != 400:
            return False
        try:
            body = response.json()
        except ValueError:
            return False
        error = body.get("error") if isinstance(body, dict) else None
        return isinstance(error, dict) and error.get("code") == cls.NO_MATCHING_LOCATION
