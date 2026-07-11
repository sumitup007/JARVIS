"""Real weather via free, keyless APIs: ip-api.com for rough location (from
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


def _get_location() -> dict:
    """IP-based location, cached for the process lifetime (it won't change)."""
    global _location_cache
    if _location_cache is None:
        response = httpx.get("http://ip-api.com/json/", timeout=10.0)
        response.raise_for_status()
        data = response.json()
        if data.get("status") != "success":
            raise RuntimeError(data.get("message", "IP geolocation failed"))
        _location_cache = data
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
