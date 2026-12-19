"""Real weather via free, keyless APIs: ipapi.co (HTTPS) for rough location (from
your public IP) and Open-Meteo for the current conditions there.
"""

import httpx

from . import config

WMO_CONDITIONS = {
    0: ("Clear sky", "☀️"),
    1: ("Mainly clear", "🌤️"),
    2: ("Partly cloudy", "⛅"),
    3: ("Overcast", "☁️"),
    45: ("Fog", "🌫️"),
    48: ("Rime fog", "🌫️"),
    51: ("Light drizzle", "🌦️"),
    53: ("Drizzle", "🌦️"),
    55: ("Dense drizzle", "🌦️"),
    56: ("Freezing drizzle", "🌦️"),
    57: ("Freezing drizzle", "🌦️"),
    61: ("Slight rain", "🌧️"),
    63: ("Rain", "🌧️"),
    65: ("Heavy rain", "🌧️"),
    66: ("Freezing rain", "🌧️"),
    67: ("Freezing rain", "🌧️"),
    71: ("Slight snow", "🌨️"),
    73: ("Snow", "🌨️"),
    75: ("Heavy snow", "🌨️"),
    77: ("Snow grains", "🌨️"),
    80: ("Rain showers", "🌦️"),
    81: ("Rain showers", "🌦️"),
    82: ("Violent showers", "🌧️"),
    85: ("Snow showers", "🌨️"),
    86: ("Snow showers", "🌨️"),
    95: ("Thunderstorm", "⛈️"),
    96: ("Thunderstorm, hail", "⛈️"),
    99: ("Thunderstorm, hail", "⛈️"),
}

_location_cache: dict | None = None

# HTTPS only: the city name is shown on the dashboard, so the response must
# not be something a network attacker can rewrite (ip-api.com's free tier is
# plain HTTP, which is why it was replaced).
_GEOLOCATION_URL = "https://ipapi.co/json/"


def _get_location() -> dict:
    """IP-based location, cached for the process lifetime (it won't change).

    Returns {"lat", "lon", "city", "regionName"} whatever the provider calls them.
    """
    global _location_cache
    if _location_cache is None:
        response = httpx.get(
            _GEOLOCATION_URL, timeout=10.0, headers={"User-Agent": "JARVIS-assistant"}
        )
        response.raise_for_status()
        data = response.json()
        if data.get("error") or data.get("latitude") is None or data.get("longitude") is None:
            raise RuntimeError(data.get("reason", "IP geolocation failed"))
        _location_cache = {
            "lat": float(data["latitude"]),
            "lon": float(data["longitude"]),
            "city": str(data.get("city") or "Unknown"),
            "regionName": str(data.get("region") or ""),
        }
    return _location_cache


def fetch_weather() -> dict:
    try:
        loc = _get_location()
        response = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": loc["lat"],
                "longitude": loc["lon"],
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "temperature_unit": config.WEATHER_UNITS,
            },
            timeout=10.0,
        )
        response.raise_for_status()
        current = response.json()["current"]

        code = current.get("weather_code", 0)
        condition, icon = WMO_CONDITIONS.get(code, ("Unknown", "🌡️"))
        unit_symbol = "°F" if config.WEATHER_UNITS == "fahrenheit" else "°C"

        return {
            "available": True,
            "city": loc.get("city", "Unknown"),
            "region": loc.get("regionName", ""),
            "temp": current["temperature_2m"],
            "unit_symbol": unit_symbol,
            "condition": condition,
            "icon": icon,
            "humidity": current.get("relative_humidity_2m"),
            "wind_kmh": current.get("wind_speed_10m"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "note": f"Weather unavailable: {exc}"}


# -- Daily forecast (PRD-2 F6) --------------------------------------------------

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _resolve_forecast_day(day: str | None) -> tuple[int, str] | None:
    """(offset in days from today, spoken label) for 'today'/'tomorrow'/a weekday.

    Open-Meteo's daily API covers 7 days from today; a weekday name means the
    NEXT occurrence of that weekday (today counts as offset 0). None if the
    phrase isn't understood.
    """
    import datetime

    text = " ".join(str(day or "today").lower().split())
    text = text.removeprefix("on ").removeprefix("next ").strip()
    if text in ("", "today", "now"):
        return 0, "today"
    if text == "tomorrow":
        return 1, "tomorrow"
    if text in _WEEKDAYS:
        today_idx = datetime.date.today().weekday()
        offset = (_WEEKDAYS.index(text) - today_idx) % 7
        label = "today" if offset == 0 else f"on {text.capitalize()}"
        return offset, label
    return None


def get_weather_forecast(day: str | None = None) -> str:
    """Brain tool: spoken one-sentence forecast for today/tomorrow/a weekday."""
    resolved = _resolve_forecast_day(day)
    if resolved is None:
        return (f"I can give you a forecast for today, tomorrow, or a weekday "
                f"within the next week — not '{day}'.")
    offset, label = resolved
    try:
        loc = _get_location()
        response = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": loc["lat"],
                "longitude": loc["lon"],
                "daily": "temperature_2m_max,temperature_2m_min,"
                         "precipitation_probability_max,weather_code",
                "forecast_days": 7,
                "temperature_unit": config.WEATHER_UNITS,
                "timezone": "auto",
            },
            timeout=10.0,
        )
        response.raise_for_status()
        daily = response.json()["daily"]

        condition, _icon = WMO_CONDITIONS.get(daily["weather_code"][offset], ("mixed weather", ""))
        high = round(daily["temperature_2m_max"][offset])
        low = round(daily["temperature_2m_min"][offset])
        rain = daily.get("precipitation_probability_max", [None] * 7)[offset]
        unit = "degrees" if config.WEATHER_UNITS == "fahrenheit" else "degrees Celsius"

        sentence = (f"{label.capitalize()} in {loc.get('city', 'your area')} expect "
                    f"{condition.lower()}, with a high of {high} and a low of {low} {unit}")
        if rain is not None:
            sentence += f", and a {round(rain)} percent chance of precipitation"
        return sentence + "."
    except Exception as exc:  # noqa: BLE001
        print(f"[weather] forecast failed: {exc}")
        return "I couldn't reach the weather service for a forecast right now."
