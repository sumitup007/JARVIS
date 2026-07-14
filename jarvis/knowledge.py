"""Information tools: Wikipedia lookup, news headlines, calculator, and unit
conversion (PRD-2 workstream A: F4, F5, F7).

All public functions are brain tools following the house pattern (see
system_control.py): they return short spoken-English sentences, they never
raise, and output is kept ASCII-friendly because it goes straight to TTS.

Design notes:
- Unit conversion is a SEPARATE tool (convert_units) rather than folded into
  calculate() via a units regex: a dedicated schema with value/from/to fields
  is far easier for small local models to call correctly than free-text
  parsing inside an expression string.
- The calculator NEVER calls eval/exec. Expressions are parsed with ast.parse
  and evaluated by walking the tree, allowing only numeric literals, the
  arithmetic operators + - * / // % **, parentheses, unary +/-, and a tiny
  whitelist of functions and constants (sqrt, abs, round, min, max, pi, e).
  Anything else (names, attributes, calls outside the whitelist, strings) is
  rejected with a spoken sentence.
- Wikipedia results are cached in a single in-session dict (per PRD F4).
"""

import ast
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
from itertools import zip_longest
from urllib.parse import quote, urlparse

import httpx

from . import config

_HTTP_HEADERS = {"User-Agent": "JARVIS-voice-assistant/0.3 (hobby project)"}

# -- shared: ASCII-friendly text for TTS --------------------------------------

_PUNCT_MAP = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": " - ", " ": " ", "…": "...",
})
# A parenthetical containing non-ASCII is almost always pronunciation/native
# script ("Nikola Tesla (Serbian Cyrillic: ...)") — drop it whole rather than
# leave mangled leftovers after the ASCII squeeze.
_NON_ASCII_PAREN = re.compile(r"\s*\(([^()]*[^\x00-\x7f][^()]*)\)")


def _asciiify(text: str) -> str:
    text = str(text or "")
    text = _NON_ASCII_PAREN.sub("", text)
    text = text.translate(_PUNCT_MAP)
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    return " ".join(text.split())


# -- F4: Wikipedia knowledge lookup --------------------------------------------

WIKI_TIMEOUT_SEC = 8.0
WIKI_MAX_SENTENCES = 3
WIKI_MAX_CHARS = 1200

_WIKI_SEARCH_URL = "https://en.wikipedia.org/w/rest.php/v1/search/page"
_WIKI_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/"
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

_wiki_cache: dict[str, str] = {}  # query.lower() -> spoken answer (session only)


def _wiki_search(query: str, limit: int = 1) -> list[dict]:
    response = httpx.get(
        _WIKI_SEARCH_URL,
        params={"q": query, "limit": limit},
        headers=_HTTP_HEADERS,
        timeout=WIKI_TIMEOUT_SEC,
        follow_redirects=True,
    )
    response.raise_for_status()
    return response.json().get("pages") or []


def _wiki_summary(title_key: str) -> dict:
    response = httpx.get(
        _WIKI_SUMMARY_URL + quote(title_key, safe=""),
        headers=_HTTP_HEADERS,
        timeout=WIKI_TIMEOUT_SEC,
        follow_redirects=True,
    )
    response.raise_for_status()
    return response.json()


def lookup_wikipedia(query: str) -> str:
    """Spoken 2-3 sentence summary of a topic, grounded in Wikipedia."""
    query = " ".join(str(query or "").split())
    if not query:
        return "What would you like me to look up?"
    cached = _wiki_cache.get(query.lower())
    if cached:
        return cached
    try:
        pages = _wiki_search(query, limit=1)
        if not pages:
            return f"I couldn't find anything on Wikipedia about {query}."
        page = pages[0]
        title = page.get("title") or query
        summary = _wiki_summary(page.get("key") or title)

        if summary.get("type") == "disambiguation":
            options = [
                p["title"] for p in _wiki_search(query, limit=5)
                if p.get("id") != page.get("id") and p.get("title")
            ][:3]
            if not options:
                return f"{title} could mean several things — could you be more specific?"
            if len(options) == 1:
                choice = options[0]
            else:
                choice = ", ".join(options[:-1]) + f", or {options[-1]}"
            return f"{title} could mean a few things — did you mean {choice}?"

        extract = _asciiify(summary.get("extract") or "")
        if not extract:
            return f"Wikipedia has a page on {title}, but no summary I can read aloud."
        text = " ".join(_SENTENCE_SPLIT.split(extract)[:WIKI_MAX_SENTENCES])
        text = text[:WIKI_MAX_CHARS].strip()
        result = f"According to Wikipedia: {text}"
        _wiki_cache[query.lower()] = result
        return result
    except Exception as exc:  # noqa: BLE001
        print(f"[knowledge] Wikipedia lookup failed: {exc}")
        return "I couldn't reach Wikipedia right now — check the connection and try again."


# -- F5: news headlines from RSS/Atom feeds ------------------------------------

FEED_TIMEOUT_SEC = 6.0
NEWS_HEADLINE_COUNT = 5

# Default feeds, overridable with JARVIS_NEWS_FEEDS in .env. BBC News top
# stories plus Ars Technica — both plain RSS 2.0, reliable and keyless.
# (Reuters discontinued its public RSS feeds, so a tech feed stands in as the
# second source per the PRD.)
DEFAULT_NEWS_FEEDS = (
    "http://feeds.bbci.co.uk/news/rss.xml",
    "https://feeds.arstechnica.com/arstechnica/index",
)

_ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}


def _news_feeds() -> tuple[str, ...]:
    return config.NEWS_FEEDS or DEFAULT_NEWS_FEEDS


def _fetch_feed(url: str) -> tuple[str, list[str]]:
    """(source name, headline titles) for one RSS or Atom feed. May raise."""
    response = httpx.get(
        url, headers=_HTTP_HEADERS, timeout=FEED_TIMEOUT_SEC, follow_redirects=True
    )
    response.raise_for_status()
    root = ET.fromstring(response.content)

    source = None
    titles: list[str] = []
    channel = root.find("channel")
    if channel is not None:  # RSS 2.0
        source = channel.findtext("title")
        for item in channel.findall("item"):
            title = _asciiify(item.findtext("title"))
            if title:
                titles.append(title)
    else:  # Atom
        source = root.findtext("a:title", namespaces=_ATOM_NS)
        for entry in root.findall("a:entry", _ATOM_NS):
            title = _asciiify(entry.findtext("a:title", namespaces=_ATOM_NS))
            if title:
                titles.append(title)

    if not titles:
        raise ValueError("no headlines found in feed")
    source = _asciiify(source).split(" - ")[0] if source else ""
    return source or (urlparse(url).hostname or "the feed"), titles


def get_news(topic: str | None = None) -> str:
    """Top headlines as one flowing spoken sentence, optionally topic-filtered."""
    try:
        topic = " ".join(str(topic or "").split())
        per_feed: list[tuple[str, list[str]]] = []
        for url in _news_feeds():
            try:
                per_feed.append(_fetch_feed(url))
            except Exception as exc:  # noqa: BLE001 — a dead feed is skipped, not fatal
                print(f"[knowledge] news feed failed: {url} ({exc})")
        if not per_feed:
            return "I couldn't reach the news right now — the feeds seem to be unavailable."

        if topic:
            needle = topic.lower()
            per_feed = [
                (source, [t for t in titles if needle in t.lower()])
                for source, titles in per_feed
            ]

        # Round-robin across feeds so one source can't crowd out the other,
        # de-duplicated case-insensitively across feeds.
        chosen: list[tuple[str, str]] = []  # (source, title)
        seen: set[str] = set()
        for rank in zip_longest(*(titles for _source, titles in per_feed)):
            for (source, _titles), title in zip(per_feed, rank):
                if title and title.lower() not in seen:
                    seen.add(title.lower())
                    chosen.append((source, title))
            if len(chosen) >= NEWS_HEADLINE_COUNT:
                break
        chosen = chosen[:NEWS_HEADLINE_COUNT]

        if not chosen:
            return f"I didn't spot any recent headlines about {topic}." if topic else \
                "I couldn't find any headlines right now."

        sources = " and ".join(dict.fromkeys(source for source, _t in chosen))
        about = f" about {topic}" if topic else ""
        headlines = ". ".join(title.rstrip(".") for _s, title in chosen)
        return f"Here are the top headlines{about} from {sources}: {headlines}."
    except Exception as exc:  # noqa: BLE001
        print(f"[knowledge] get_news failed: {exc}")
        return "I couldn't reach the news right now."


def get_top_headline() -> str | None:
    """First headline from the first reachable feed, for the daily briefing.
    Returns None on total failure; never raises."""
    for url in _news_feeds():
        try:
            _source, titles = _fetch_feed(url)
            if titles:
                return titles[0]
        except Exception as exc:  # noqa: BLE001
            print(f"[knowledge] news feed failed: {url} ({exc})")
    return None


# -- F7: safe calculator ---------------------------------------------------------

MAX_EXPRESSION_CHARS = 200
_MAX_POW_EXPONENT = 1000
_MAX_POW_BASE = 1e12

_FUNCTIONS = {"sqrt": math.sqrt, "abs": abs, "round": round, "min": min, "max": max}
_CONSTANTS = {"pi": math.pi, "e": math.e}

_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)
_ALLOWED_UNARY = (ast.UAdd, ast.USub)


class _Rejected(Exception):
    """Expression uses syntax outside the whitelist."""


class _TooBig(Exception):
    """Expression would produce an absurdly large number."""


_NUM = r"(\d+(?:\.\d+)?)"


def _normalize_expression(text: str) -> str:
    """Light cleanup so spoken/percent phrasings become plain arithmetic."""
    text = text.lower()
    text = text.replace("×", "*").replace("÷", "/").replace("−", "-")
    text = text.replace("^", "**")
    text = re.sub(r"^\s*(?:what\s+is|what's|whats|calculate|compute)\s+", "", text)
    text = text.rstrip("?!. ")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)  # 2,350 -> 2350
    # Percent forms: "15% off 80", "18% of 2350", bare "50%" (a bare % followed
    # by a number/parenthesis is left alone — that's the modulo operator).
    text = re.sub(_NUM + r"\s*(?:%|percent\b)\s+off\s+" + _NUM, r"(\2*(1-\1/100))", text)
    text = re.sub(_NUM + r"\s*(?:%|percent\b)\s+of\s+", r"(\1/100)*", text)
    text = re.sub(_NUM + r"\s*(?:%(?!\s*[\d(.])|percent\b)", r"(\1/100)", text)
    return text.strip()


def _eval_node(node):
    if isinstance(node, ast.Constant):
        if type(node.value) in (int, float):
            return node.value
        raise _Rejected(f"literal {node.value!r}")
    if isinstance(node, ast.BinOp) and isinstance(node.op, _ALLOWED_BINOPS):
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.FloorDiv):
            return left // right
        if isinstance(node.op, ast.Mod):
            return left % right
        # Pow: guard against "9**9**9"-style bombs before computing.
        if abs(right) > _MAX_POW_EXPONENT or abs(left) > _MAX_POW_BASE:
            raise _TooBig()
        return left ** right
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, _ALLOWED_UNARY):
        operand = _eval_node(node.operand)
        return -operand if isinstance(node.op, ast.USub) else +operand
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS
            and not node.keywords
        ):
            args = [_eval_node(arg) for arg in node.args]
            return _FUNCTIONS[node.func.id](*args)
        raise _Rejected("call outside whitelist")
    if isinstance(node, ast.Name):
        if node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        raise _Rejected(f"name {node.id!r}")
    raise _Rejected(type(node).__name__)


def _format_number(value) -> str:
    if isinstance(value, float):
        if abs(value) >= 1e15:
            return f"about {value:.3g}"
        if value == int(value):
            return str(int(value))
        return f"{round(value, 4):.4f}".rstrip("0").rstrip(".")
    if abs(value) >= 1e15:  # huge int — give the magnitude, not 300 digits
        try:
            return f"about {float(value):.3g}"
        except OverflowError:
            return f"a {len(str(abs(value)))}-digit number"
    return str(value)


def calculate(expression: str) -> str:
    """Safely evaluate an arithmetic expression and speak the result."""
    raw = " ".join(str(expression or "").split())
    if not raw:
        return "What should I calculate?"
    if len(raw) > MAX_EXPRESSION_CHARS:
        return "That expression is too long for me."
    try:
        tree = ast.parse(_normalize_expression(raw), mode="eval")
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return "I can't compute that — give me a plain arithmetic expression."
    try:
        result = _eval_node(tree.body)
    except _Rejected:
        return ("I can't compute that — I only do plain arithmetic with "
                "sqrt, abs, round, min, and max.")
    except _TooBig:
        return "That result would be far too large — try smaller numbers."
    except ZeroDivisionError:
        return "That would mean dividing by zero, which I must respectfully decline."
    except OverflowError:
        return "That result is too large for me to compute."
    except ValueError:
        return "That isn't mathematically valid — check the expression."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't compute that: {exc}"
    if isinstance(result, complex):
        return "That doesn't come out to a real number."
    if isinstance(result, float) and not math.isfinite(result):
        return "That doesn't come out to a finite number."
    return f"That comes out to {_format_number(result)}."


# -- F7: unit conversion -----------------------------------------------------------

# canonical -> (category, factor to the category's base unit, singular, plural)
# Bases: mass=grams, length=meters, volume=liters, speed=km/h.
_UNITS: dict[str, tuple[str, float, str, str]] = {
    "lb": ("mass", 453.59237, "pound", "pounds"),
    "kg": ("mass", 1000.0, "kilogram", "kilograms"),
    "g": ("mass", 1.0, "gram", "grams"),
    "oz": ("mass", 28.349523125, "ounce", "ounces"),
    "stone": ("mass", 6350.29318, "stone", "stone"),
    "mi": ("length", 1609.344, "mile", "miles"),
    "km": ("length", 1000.0, "kilometer", "kilometers"),
    "m": ("length", 1.0, "meter", "meters"),
    "cm": ("length", 0.01, "centimeter", "centimeters"),
    "ft": ("length", 0.3048, "foot", "feet"),
    "in": ("length", 0.0254, "inch", "inches"),
    "gal": ("volume", 3.785411784, "gallon", "gallons"),
    "l": ("volume", 1.0, "liter", "liters"),
    "ml": ("volume", 0.001, "milliliter", "milliliters"),
    "mph": ("speed", 1.609344, "mile per hour", "miles per hour"),
    "kmh": ("speed", 1.0, "kilometer per hour", "kilometers per hour"),
}

_TEMPERATURE_NAMES = {"f": "degrees Fahrenheit", "c": "degrees Celsius"}

_UNIT_ALIASES: dict[str, str] = {}
for _canon, _extra in {
    "lb": ("lbs", "pound", "pounds"),
    "kg": ("kilogram", "kilograms", "kilo", "kilos", "kgs"),
    "g": ("gram", "grams"),
    "oz": ("ounce", "ounces"),
    "stone": ("stones", "st"),
    "mi": ("mile", "miles"),
    "km": ("kilometer", "kilometers", "kilometre", "kilometres", "kms"),
    "m": ("meter", "meters", "metre", "metres"),
    "cm": ("centimeter", "centimeters", "centimetre", "centimetres"),
    "ft": ("foot", "feet"),
    "in": ("inch", "inches"),
    "gal": ("gallon", "gallons"),
    "l": ("liter", "liters", "litre", "litres"),
    "ml": ("milliliter", "milliliters", "millilitre", "millilitres"),
    "mph": ("miles per hour",),
    "kmh": ("km/h", "kph", "kilometers per hour", "kilometres per hour"),
    "f": ("fahrenheit", "degrees fahrenheit", "deg f"),
    "c": ("celsius", "centigrade", "degrees celsius", "deg c"),
}.items():
    _UNIT_ALIASES[_canon] = _canon
    for _alias in _extra:
        _UNIT_ALIASES[_alias] = _canon


def _resolve_unit(unit: str) -> str | None:
    text = " ".join(str(unit or "").replace("°", " ").lower().split())
    text = text.rstrip(".")
    if text.startswith("degrees "):
        text = text[len("degrees "):]
    return _UNIT_ALIASES.get(text)


def _format_quantity(value: float) -> str:
    if value == int(value):
        return str(int(value))
    rounded = round(value, 2 if abs(value) < 10 else 1)
    return f"{rounded:.2f}".rstrip("0").rstrip(".")


def _unit_name(canon: str, value: float) -> str:
    _category, _factor, singular, plural = _UNITS[canon]
    return singular if abs(value) == 1 else plural


def convert_units(value, from_unit: str, to_unit: str) -> str:
    """Convert between everyday units and speak the result."""
    try:
        try:
            val = float(value)
        except (TypeError, ValueError):
            return "I need a numeric value to convert."
        src = _resolve_unit(from_unit)
        dst = _resolve_unit(to_unit)
        if src is None:
            return f"I don't know the unit '{from_unit}'."
        if dst is None:
            return f"I don't know the unit '{to_unit}'."

        if src in _TEMPERATURE_NAMES or dst in _TEMPERATURE_NAMES:
            if not (src in _TEMPERATURE_NAMES and dst in _TEMPERATURE_NAMES):
                return "I can only convert temperatures into other temperatures."
            if src == dst:
                result = val
            elif src == "f":
                result = (val - 32.0) * 5.0 / 9.0
            else:
                result = val * 9.0 / 5.0 + 32.0
            return (f"{_format_quantity(val)} {_TEMPERATURE_NAMES[src]} is "
                    f"{round(result, 1):g} {_TEMPERATURE_NAMES[dst]}.")

        src_cat = _UNITS[src][0]
        dst_cat = _UNITS[dst][0]
        if src_cat != dst_cat:
            return (f"I can't convert {_UNITS[src][3]} into {_UNITS[dst][3]} — "
                    "they measure different things.")
        result = val * _UNITS[src][1] / _UNITS[dst][1]
        return (f"{_format_quantity(val)} {_unit_name(src, val)} is about "
                f"{_format_quantity(result)} {_unit_name(dst, result)}.")
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't do that conversion: {exc}"
