"""Instant answers for "ask": math, unit conversions, the time in a place,
today's date, days until or since a date, the weekday of a date, the moon
phase, the next holidays, radio math (line of sight, Fresnel zone, wavelength,
grid squares, dBm), coins, dice, jokes and the magic 8-ball. Worked out here, no LLM and no web, so they
are quick and never count toward the daily ask caps.

:func:`local_answer` returns the reply text, or None when the question is not
one of these (it then goes to the model as usual).
"""

from __future__ import annotations

import ast
import math
import operator
import random
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.othex.bot.lookup import COINS, METALS, is_mesh_question, quote_ask

_LEAD = re.compile(
    r"^(?:(?:what|whats|what's|how\s+much)\s+(?:is|are|'s)?\s*|calculate\s+|calc\s+|compute\s+|"
    r"solve\s+|convert\s+|tell\s+me\s+)",
    re.I,
)
_TAIL = re.compile(r"(?:[\s?=.]|(?<!\d)!)*$")  # "5!" keeps its "!"


def _plain(question: str) -> str:
    q = " ".join((question or "").split())
    q = _TAIL.sub("", q)
    for _ in range(2):
        q = _LEAD.sub("", q)
    return q.strip()


def _num(value: float) -> str:
    """A number for a reply: whole numbers with commas, others to 6
    significant digits (no trailing zeros, no scientific notation for
    everyday sizes)."""
    if isinstance(value, int):
        return f"{value:,}" if abs(value) < 10**15 else str(value)
    if math.isnan(value) or math.isinf(value):
        raise ValueError("not a number")
    if value == int(value) and abs(value) < 10**15:
        return f"{int(value):,}"
    if abs(value) >= 1e15 or abs(value) < 1e-6:
        return f"{value:.6g}"
    digits = max(0, 6 - len(str(int(abs(value)))))
    text = f"{value:,.{digits}f}".rstrip("0").rstrip(".")
    return text if text not in ("0", "-0") else f"{value:.3g}"


# ---------------------------------------------------------------- math
_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_FUNCS = {
    "sqrt": math.sqrt,
    "cbrt": lambda x: math.copysign(abs(x) ** (1 / 3), x),
    "factorial": None,  # checked below
    "abs": abs,
    "sin": lambda x: math.sin(math.radians(x)),
    "cos": lambda x: math.cos(math.radians(x)),
    "tan": lambda x: math.tan(math.radians(x)),
    "log": math.log10,
    "ln": math.log,
    "exp": math.exp,
    "round": round,
}
_NAMES = {"pi": math.pi, "e": math.e}
MAX_POW = 1000
MAX_FACTORIAL = 100


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value  # pyright: ignore[reportReturnType]
    if isinstance(node, ast.Name) and node.id in _NAMES:
        return _NAMES[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _eval(node.operand)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > MAX_POW or abs(left) > 10**6):
            raise ValueError("too big")
        return _OPS[type(node.op)](left, right)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCS
        and len(node.args) == 1
        and not node.keywords
    ):
        arg = _eval(node.args[0])
        if node.func.id == "factorial":
            if arg != int(arg) or not 0 <= arg <= MAX_FACTORIAL:
                raise ValueError("factorial")
            return math.factorial(int(arg))
        return _FUNCS[node.func.id](arg)
    raise ValueError("not math")


_WORDS = [
    (re.compile(r"\bsquare\s+root\s+of\s+"), "sqrt "),
    (re.compile(r"\bcube\s+root\s+of\s+"), "cbrt "),
    (re.compile(r"\bto\s+the\s+power\s+of\b|\braised\s+to\b|\^"), "**"),
    (re.compile(r"\bmultiplied\s+by\b|\btimes\b|[×x](?=\s*[\d(.])"), "*"),
    (re.compile(r"\bdivided\s+by\b|\bover\b|÷"), "/"),
    (re.compile(r"\bplus\b"), "+"),
    (re.compile(r"\bminus\b"), "-"),
    (re.compile(r"\bmod(?:ulo)?\b"), "%"),
    (re.compile(r"\bsquared\b"), "**2"),
    (re.compile(r"\bcubed\b"), "**3"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*!"), r"factorial(\1)"),
    (re.compile(r"\b(\d+)\s+factorial\b"), r"factorial(\1)"),
    (re.compile(r"\bfactorial\s+(?:of\s+)?(\d+)"), r"factorial(\1)"),
    (
        re.compile(r"\b(sqrt|cbrt|sin|cos|tan|log|ln|exp|abs)\s+(?:of\s+)?(-?\d+(?:\.\d+)?)"),
        r"\1(\2)",
    ),
    (re.compile(r"\s+as\s+a\s+decimal$|\s+in\s+decimal$"), ""),
]
_MATHY = re.compile(r"^[\d\s.+\-*/%()]*$|\b(?:sqrt|cbrt|factorial|sin|cos|tan|log|ln|exp|abs|pi)\b")
_HAS_OP = re.compile(
    r"\d\s*(?:\*\*|[+\-*/%])\s*[\d(.-]|\b(?:sqrt|cbrt|factorial|sin|cos|tan|log|ln|exp|abs)\s*\("
)
# A phone number, a ZIP+4 or a date ("813-555-1234", "33602-1234", "12/25/2026"):
# not a sum to work out.
_NOT_MATH = re.compile(r"^\d+(?:[-/.]\d+){2,}$|^\d{5}-\d{4}$|^\d{1,2}/\d{1,2}$")
_THOUSANDS = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{3})+)(?![\d,])")


def _math(q: str) -> str | None:
    text = q.lower().replace("−", "-")
    if _NOT_MATH.match(text):
        return None
    text = _THOUSANDS.sub(lambda m: m.group(1).replace(",", ""), text)
    for pattern, repl in _WORDS:
        text = pattern.sub(repl, text)
    text = " ".join(text.split())
    if not text or len(text) > 120 or not _MATHY.search(text) or not _HAS_OP.search(text):
        return None
    if re.search(
        r"[a-z_]",
        re.sub(r"\b(?:sqrt|cbrt|factorial|sin|cos|tan|log|ln|exp|abs|round|pi|e)\b", "", text),
    ):
        return None
    try:
        value = _eval(ast.parse(text, mode="eval"))
    except ZeroDivisionError:
        return f"{q} is undefined (divide by zero)"
    except (ValueError, SyntaxError, OverflowError, TypeError, RecursionError):
        return None
    try:
        out = _num(value)
    except (ValueError, OverflowError):
        return None
    return f"{q} = {out}" if len(q) <= 40 else out


_PERCENT_OF = re.compile(r"^(?P<p>-?[\d.,]+)\s*(?:%|percent|pct)\s+of\s+\$?(?P<n>-?[\d.,]+)$", re.I)
_TIP = re.compile(
    r"^(?:a\s+)?(?P<p>[\d.]+)\s*(?:%|percent)\s+tip\s+(?:on|for)\s+(?:a\s+)?\$?(?P<n>[\d.,]+)"
    r"(?:\s+(?:bill|check|tab))?$|^tip\s+(?:on|for)\s+\$?(?P<n2>[\d.,]+)(?:\s+at\s+(?P<p2>[\d.]+)\s*%)?$",
    re.I,
)
_PRIME = re.compile(r"^is\s+(?P<n>\d{1,15})\s+(?:a\s+)?prime(?:\s+number)?$", re.I)


def _f(text: str) -> float:
    return float(text.replace(",", ""))


def _percent(q: str) -> str | None:
    m = _PERCENT_OF.match(q)
    if m:
        return f"{m['p']}% of {m['n']} = {_num(_f(m['p']) * _f(m['n']) / 100)}"
    m = _TIP.match(q)
    if m:
        pct = _f(m["p"] or m["p2"] or "20")
        bill = _f(m["n"] or m["n2"])
        tip = round(bill * pct / 100, 2)
        return f"{_num(pct)}% tip on ${bill:,.2f}: ${tip:,.2f}, total ${bill + tip:,.2f}"
    m = _PRIME.match(q)
    if m:
        n = int(m["n"])
        if n < 2:
            return f"No, {n} is not prime."
        for d in [2, 3, *range(5, math.isqrt(n) + 1, 2)]:
            if d * d > n:
                break
            if n % d == 0 and n != d:
                return f"No, {n:,} = {d:,} x {n // d:,}."
        return f"Yes, {n:,} is prime."
    return None


# ---------------------------------------------------------------- units
_TEMP = {
    "f": "F",
    "°f": "F",
    "fahrenheit": "F",
    "degrees f": "F",
    "deg f": "F",
    "degrees fahrenheit": "F",
    "c": "C",
    "°c": "C",
    "celsius": "C",
    "centigrade": "C",
    "degrees c": "C",
    "deg c": "C",
    "degrees celsius": "C",
    "k": "K",
    "kelvin": "K",
}
# name -> (dimension, factor to the base unit, short name for the reply)
_UNITS: dict[str, tuple[str, float, str]] = {}


def _unit(dim: str, factor: float, short: str, *names: str) -> None:
    for name in (short, *names):
        _UNITS[name] = (dim, factor, short)


_unit("len", 0.001, "mm", "millimeter", "millimeters", "millimetre", "millimetres")
_unit("len", 0.01, "cm", "centimeter", "centimeters", "centimetre", "centimetres")
_unit("len", 1.0, "m", "meter", "meters", "metre", "metres")
_unit("len", 1000.0, "km", "kilometer", "kilometers", "kilometre", "kilometres", "kms")
_unit("len", 0.0254, "in", "inch", "inches", '"')
_unit("len", 0.3048, "ft", "foot", "feet", "'")
_unit("len", 0.9144, "yd", "yard", "yards", "yds")
_unit("len", 1609.344, "mi", "mile", "miles")
_unit("len", 1852.0, "nmi", "nautical mile", "nautical miles", "nm")
_unit("mass", 1e-6, "mg", "milligram", "milligrams")
_unit("mass", 0.001, "g", "gram", "grams", "gr")
_unit("mass", 1.0, "kg", "kilo", "kilos", "kilogram", "kilograms", "kgs")
_unit("mass", 0.028349523125, "oz", "ounce", "ounces")
_unit("mass", 0.45359237, "lb", "lbs", "pound", "pounds")
_unit("mass", 6.35029318, "st", "stone", "stones")
_unit("mass", 907.18474, "ton", "tons", "short ton", "short tons")
_unit("mass", 1000.0, "t", "tonne", "tonnes", "metric ton", "metric tons")
_unit("vol", 0.001, "ml", "milliliter", "milliliters", "millilitre", "millilitres")
_unit("vol", 1.0, "l", "liter", "liters", "litre", "litres")
_unit("vol", 3.785411784, "gal", "gallon", "gallons", "gals")
_unit("vol", 0.946352946, "qt", "quart", "quarts")
_unit("vol", 0.473176473, "pt", "pint", "pints")
_unit("vol", 0.2365882365, "cup", "cups")
_unit("vol", 0.0295735295625, "fl oz", "floz", "fluid ounce", "fluid ounces")
_unit("vol", 0.01478676478125, "tbsp", "tablespoon", "tablespoons")
_unit("vol", 0.00492892159375, "tsp", "teaspoon", "teaspoons")
_unit("speed", 0.44704, "mph", "miles per hour")
_unit("speed", 1 / 3.6, "km/h", "kph", "kmh", "kmph", "kilometers per hour", "km per hour")
_unit("speed", 0.514444, "knots", "knot", "kt", "kts", "kn")
_unit("speed", 1.0, "m/s", "meters per second")
_unit("area", 4046.8564224, "acres", "acre")
_unit("area", 10000.0, "ha", "hectare", "hectares")
_unit("area", 0.09290304, "sq ft", "square foot", "square feet", "sqft")
_unit("area", 1.0, "sq m", "square meter", "square meters", "m2")
_unit("area", 2589988.110336, "sq mi", "square mile", "square miles")
_unit("area", 1e6, "sq km", "square kilometer", "square kilometers", "km2")

_UNIT_NAMES = sorted({*_UNITS, *_TEMP}, key=len, reverse=True)
_UNIT_RE = "|".join(re.escape(u) for u in _UNIT_NAMES)
_CONVERT = re.compile(
    rf"^(?P<n>-?[\d.,]+)\s*(?:degrees?\s+)?(?P<a>{_UNIT_RE})\s+(?:in|to|into|as|in\s+to)\s+"
    rf"(?:degrees?\s+)?(?P<b>{_UNIT_RE})$",
    re.I,
)
_HOW_MANY = re.compile(
    rf"^how\s+many\s+(?P<b>{_UNIT_RE})\s+(?:in|is|are\s+in|are)\s+(?:an?\s+|one\s+)?"
    rf"(?P<n>-?[\d.,]+)?\s*(?P<a>{_UNIT_RE})$",
    re.I,
)


def _to_c(v: float, u: str) -> float:
    return v if u == "C" else (v - 32) * 5 / 9 if u == "F" else v - 273.15


def _from_c(v: float, u: str) -> float:
    return v if u == "C" else v * 9 / 5 + 32 if u == "F" else v + 273.15


def _convert(q: str) -> str | None:
    m = _CONVERT.match(q) or _HOW_MANY.match(q)
    if not m:
        return None
    try:
        n = _f(m["n"] or "1")
    except ValueError:
        return None
    a, b = m["a"].lower(), m["b"].lower()
    if a in _TEMP and b in _TEMP:
        ua, ub = _TEMP[a], _TEMP[b]
        return f"{_num(n)}{ua} = {_num(round(_from_c(_to_c(n, ua), ub), 1))}{ub}"
    if a not in _UNITS or b not in _UNITS:
        return None
    da, fa, sa = _UNITS[a]
    db, fb, sb = _UNITS[b]
    if da != db and {sa, sb} & {"oz"}:
        # "3 cups in oz": fluid ounces
        if sa == "oz":
            da, fa, sa = _UNITS["fl oz"]
        else:
            db, fb, sb = _UNITS["fl oz"]
    if da != db:
        return None
    value = n * fa / fb
    return f"{_num(n)} {_plural(sa, n)} = {_num(value)} {_plural(sb, value)}"


def _plural(short: str, n: float) -> str:
    if short == "l":
        return "L"
    return short + "s" if short in ("cup", "ton", "tonne") and n != 1 else short


# ---------------------------------------------------------------- time
ZONES = {
    "utc": "UTC",
    "gmt": "UTC",
    "zulu": "UTC",
    "z": "UTC",
    "eastern": "America/New_York",
    "est": "America/New_York",
    "edt": "America/New_York",
    "et": "America/New_York",
    "central": "America/Chicago",
    "cst": "America/Chicago",
    "cdt": "America/Chicago",
    "ct": "America/Chicago",
    "mountain": "America/Denver",
    "mst": "America/Denver",
    "mdt": "America/Denver",
    "pacific": "America/Los_Angeles",
    "pst": "America/Los_Angeles",
    "pdt": "America/Los_Angeles",
    "pt": "America/Los_Angeles",
    "new york": "America/New_York",
    "nyc": "America/New_York",
    "miami": "America/New_York",
    "florida": "America/New_York",
    "orlando": "America/New_York",
    "tampa": "America/New_York",
    "atlanta": "America/New_York",
    "boston": "America/New_York",
    "washington dc": "America/New_York",
    "dc": "America/New_York",
    "philadelphia": "America/New_York",
    "detroit": "America/Detroit",
    "chicago": "America/Chicago",
    "texas": "America/Chicago",
    "dallas": "America/Chicago",
    "houston": "America/Chicago",
    "austin": "America/Chicago",
    "nashville": "America/Chicago",
    "new orleans": "America/Chicago",
    "pensacola": "America/Chicago",
    "denver": "America/Denver",
    "phoenix": "America/Phoenix",
    "arizona": "America/Phoenix",
    "las vegas": "America/Los_Angeles",
    "vegas": "America/Los_Angeles",
    "los angeles": "America/Los_Angeles",
    "la": "America/Los_Angeles",
    "california": "America/Los_Angeles",
    "san francisco": "America/Los_Angeles",
    "seattle": "America/Los_Angeles",
    "portland": "America/Los_Angeles",
    "anchorage": "America/Anchorage",
    "alaska": "America/Anchorage",
    "hawaii": "Pacific/Honolulu",
    "honolulu": "Pacific/Honolulu",
    "puerto rico": "America/Puerto_Rico",
    "toronto": "America/Toronto",
    "montreal": "America/Toronto",
    "vancouver": "America/Vancouver",
    "mexico city": "America/Mexico_City",
    "mexico": "America/Mexico_City",
    "cancun": "America/Cancun",
    "havana": "America/Havana",
    "cuba": "America/Havana",
    "jamaica": "America/Jamaica",
    "bahamas": "America/Nassau",
    "nassau": "America/Nassau",
    "bogota": "America/Bogota",
    "colombia": "America/Bogota",
    "lima": "America/Lima",
    "caracas": "America/Caracas",
    "sao paulo": "America/Sao_Paulo",
    "rio": "America/Sao_Paulo",
    "brazil": "America/Sao_Paulo",
    "buenos aires": "America/Argentina/Buenos_Aires",
    "argentina": "America/Argentina/Buenos_Aires",
    "santiago": "America/Santiago",
    "london": "Europe/London",
    "uk": "Europe/London",
    "england": "Europe/London",
    "dublin": "Europe/Dublin",
    "ireland": "Europe/Dublin",
    "lisbon": "Europe/Lisbon",
    "portugal": "Europe/Lisbon",
    "paris": "Europe/Paris",
    "france": "Europe/Paris",
    "madrid": "Europe/Madrid",
    "spain": "Europe/Madrid",
    "berlin": "Europe/Berlin",
    "germany": "Europe/Berlin",
    "rome": "Europe/Rome",
    "italy": "Europe/Rome",
    "amsterdam": "Europe/Amsterdam",
    "brussels": "Europe/Brussels",
    "zurich": "Europe/Zurich",
    "vienna": "Europe/Vienna",
    "stockholm": "Europe/Stockholm",
    "oslo": "Europe/Oslo",
    "copenhagen": "Europe/Copenhagen",
    "warsaw": "Europe/Warsaw",
    "prague": "Europe/Prague",
    "athens": "Europe/Athens",
    "greece": "Europe/Athens",
    "kyiv": "Europe/Kyiv",
    "kiev": "Europe/Kyiv",
    "ukraine": "Europe/Kyiv",
    "moscow": "Europe/Moscow",
    "russia": "Europe/Moscow",
    "istanbul": "Europe/Istanbul",
    "turkey": "Europe/Istanbul",
    "israel": "Asia/Jerusalem",
    "jerusalem": "Asia/Jerusalem",
    "tel aviv": "Asia/Jerusalem",
    "cairo": "Africa/Cairo",
    "egypt": "Africa/Cairo",
    "lagos": "Africa/Lagos",
    "nigeria": "Africa/Lagos",
    "nairobi": "Africa/Nairobi",
    "johannesburg": "Africa/Johannesburg",
    "south africa": "Africa/Johannesburg",
    "dubai": "Asia/Dubai",
    "uae": "Asia/Dubai",
    "riyadh": "Asia/Riyadh",
    "saudi arabia": "Asia/Riyadh",
    "tehran": "Asia/Tehran",
    "iran": "Asia/Tehran",
    "india": "Asia/Kolkata",
    "mumbai": "Asia/Kolkata",
    "delhi": "Asia/Kolkata",
    "new delhi": "Asia/Kolkata",
    "bangalore": "Asia/Kolkata",
    "pakistan": "Asia/Karachi",
    "karachi": "Asia/Karachi",
    "bangkok": "Asia/Bangkok",
    "thailand": "Asia/Bangkok",
    "vietnam": "Asia/Ho_Chi_Minh",
    "singapore": "Asia/Singapore",
    "manila": "Asia/Manila",
    "philippines": "Asia/Manila",
    "jakarta": "Asia/Jakarta",
    "hong kong": "Asia/Hong_Kong",
    "beijing": "Asia/Shanghai",
    "shanghai": "Asia/Shanghai",
    "china": "Asia/Shanghai",
    "taipei": "Asia/Taipei",
    "taiwan": "Asia/Taipei",
    "seoul": "Asia/Seoul",
    "korea": "Asia/Seoul",
    "south korea": "Asia/Seoul",
    "tokyo": "Asia/Tokyo",
    "japan": "Asia/Tokyo",
    "sydney": "Australia/Sydney",
    "australia": "Australia/Sydney",
    "melbourne": "Australia/Melbourne",
    "brisbane": "Australia/Brisbane",
    "perth": "Australia/Perth",
    "auckland": "Pacific/Auckland",
    "new zealand": "Pacific/Auckland",
    "guam": "Pacific/Guam",
}
_TIME_IN = re.compile(
    r"^(?:the\s+)?(?:current\s+|local\s+)?time\s+(?:is\s+it\s+)?(?:now\s+)?(?:in|at|for)\s+(?P<a>.+)$"
    r"|^time\s+is\s+it\s+(?:now\s+)?in\s+(?P<b>.+)$"
    r"|^(?:the\s+)?(?:current\s+|local\s+)?time\s+(?P<c>utc|gmt|zulu)$"
    r"|^(?P<d>.+?)\s+time(?:\s+now)?$"
    r"|^time\s+(?P<e>.+)$",
    re.I,
)


def _time_in(q: str, now: datetime) -> str | None:
    m = _TIME_IN.match(q)
    if not m:
        return None
    place = (m["a"] or m["b"] or m["c"] or m["d"] or m["e"] or "").lower().strip(" ,.")
    place = re.sub(r"^(?:the\s+)|,?\s+(?:right\s+)?now$", "", place).strip()
    zone = ZONES.get(place)
    if zone is None:
        return None
    there = now.astimezone(ZoneInfo(zone))
    if zone == "UTC":
        return f"{there:%H:%M} UTC, {there:%a %b} {there.day}"
    name = place.title() if len(place) > 3 else place.upper()
    clock = f"{there:%I:%M %p}".lstrip("0")
    return f"{name}: {clock} {there:%a %b} {there.day} ({there.tzname()})"


# ---------------------------------------------------------------- dates
_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}


def _thanksgiving(year: int) -> date:
    first = date(year, 11, 1)
    return first + timedelta(days=(3 - first.weekday()) % 7 + 21)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The ``n``th ``weekday`` (Monday 0) of a month; ``n`` -1 is the last."""
    if n < 0:
        last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        return last - timedelta(days=(last.weekday() - weekday) % 7)
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def easter(year: int) -> date:
    """Western Easter Sunday (the anonymous Gregorian computus)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(year, month, day + 1)


# The holidays "ask holidays" lists, in name order of the year.
HOLIDAY_LIST = (
    ("New Year's Day", lambda y: date(y, 1, 1)),
    ("MLK Day", lambda y: _nth_weekday(y, 1, 0, 3)),
    ("Valentine's Day", lambda y: date(y, 2, 14)),
    ("Presidents Day", lambda y: _nth_weekday(y, 2, 0, 3)),
    ("St. Patrick's Day", lambda y: date(y, 3, 17)),
    ("Easter", easter),
    ("Mother's Day", lambda y: _nth_weekday(y, 5, 6, 2)),
    ("Memorial Day", lambda y: _nth_weekday(y, 5, 0, -1)),
    ("Juneteenth", lambda y: date(y, 6, 19)),
    ("Father's Day", lambda y: _nth_weekday(y, 6, 6, 3)),
    ("Independence Day", lambda y: date(y, 7, 4)),
    ("Labor Day", lambda y: _nth_weekday(y, 9, 0, 1)),
    ("Columbus Day", lambda y: _nth_weekday(y, 10, 0, 2)),
    ("Halloween", lambda y: date(y, 10, 31)),
    ("Veterans Day", lambda y: date(y, 11, 11)),
    ("Thanksgiving", lambda y: _thanksgiving(y)),
    ("Christmas", lambda y: date(y, 12, 25)),
)
_HOLIDAY_NAMES = {
    "mlk day": "MLK Day",
    "martin luther king day": "MLK Day",
    "presidents day": "Presidents Day",
    "easter": "Easter",
    "mothers day": "Mother's Day",
    "mother's day": "Mother's Day",
    "memorial day": "Memorial Day",
    "juneteenth": "Juneteenth",
    "fathers day": "Father's Day",
    "father's day": "Father's Day",
    "labor day": "Labor Day",
    "columbus day": "Columbus Day",
}


def next_holidays(today: date, count: int = 3) -> list[tuple[str, date]]:
    """The next ``count`` holidays from ``today`` on (today's included)."""
    found = [
        (when, name)
        for year in (today.year, today.year + 1)
        for name, rule in HOLIDAY_LIST
        if (when := rule(year)) >= today
    ]
    return [(name, when) for when, name in sorted(found)[:count]]


_HOLIDAYS_ASK = re.compile(
    r"^(?:the\s+)?(?:next\s+|upcoming\s+)?(?:us\s+|u\.s\.\s+)?holidays?"
    r"(?:\s+(?:coming\s+up|this\s+year|next|soon))?$",
    re.I,
)


def _holidays(q: str, today: date) -> str | None:
    if not _HOLIDAYS_ASK.match(q):
        return None
    parts = []
    for i, (name, when) in enumerate(next_holidays(today)):
        days = (when - today).days
        if days == 0:
            gap = "today"
        elif i == 0:
            gap = f"{days} day{'s' if days != 1 else ''}"
        else:
            gap = str(days)
        parts.append(f"{name} {when:%a %b} {when.day} ({gap})")
    return "Next: " + ", ".join(parts) + "."


_HOLIDAYS = {
    "christmas": lambda y: date(y, 12, 25),
    "xmas": lambda y: date(y, 12, 25),
    "christmas eve": lambda y: date(y, 12, 24),
    "new year": lambda y: date(y, 1, 1),
    "new years": lambda y: date(y, 1, 1),
    "new year's": lambda y: date(y, 1, 1),
    "new years day": lambda y: date(y, 1, 1),
    "new year's day": lambda y: date(y, 1, 1),
    "valentines": lambda y: date(y, 2, 14),
    "valentine's": lambda y: date(y, 2, 14),
    "valentines day": lambda y: date(y, 2, 14),
    "valentine's day": lambda y: date(y, 2, 14),
    "st patricks day": lambda y: date(y, 3, 17),
    "st. patrick's day": lambda y: date(y, 3, 17),
    "july 4th": lambda y: date(y, 7, 4),
    "the 4th of july": lambda y: date(y, 7, 4),
    "4th of july": lambda y: date(y, 7, 4),
    "independence day": lambda y: date(y, 7, 4),
    "halloween": lambda y: date(y, 10, 31),
    "veterans day": lambda y: date(y, 11, 11),
    "thanksgiving": _thanksgiving,
    "mlk day": lambda y: _nth_weekday(y, 1, 0, 3),
    "martin luther king day": lambda y: _nth_weekday(y, 1, 0, 3),
    "presidents day": lambda y: _nth_weekday(y, 2, 0, 3),
    "easter": lambda y: easter(y),
    "mothers day": lambda y: _nth_weekday(y, 5, 6, 2),
    "mother's day": lambda y: _nth_weekday(y, 5, 6, 2),
    "memorial day": lambda y: _nth_weekday(y, 5, 0, -1),
    "juneteenth": lambda y: date(y, 6, 19),
    "fathers day": lambda y: _nth_weekday(y, 6, 6, 3),
    "father's day": lambda y: _nth_weekday(y, 6, 6, 3),
    "labor day": lambda y: _nth_weekday(y, 9, 0, 1),
    "columbus day": lambda y: _nth_weekday(y, 10, 0, 2),
}
_UNTIL = re.compile(
    r"^(?:how\s+many\s+)?(?:days?|sleeps)\s+(?:left\s+)?(?:until|till|til|to|before)\s+(?P<what>.+)$"
    r"|^how\s+long\s+(?:until|till|til)\s+(?P<what2>.+)$",
    re.I,
)
_MONTH_DAY = re.compile(
    r"^(?P<m>[a-z]+)\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(?P<y>\d{4}))?$", re.I
)


def _until(q: str, today: date) -> str | None:
    m = _UNTIL.match(q)
    if not m:
        return None
    what = (m["what"] or m["what2"] or "").lower().strip(" ?.")
    what = re.sub(r"^(?:the\s+)?(?:next\s+)?", "", what)
    label = what
    if what in _HOLIDAYS:
        when = _HOLIDAYS[what](today.year)
        if when < today:
            when = _HOLIDAYS[what](today.year + 1)
        label = _HOLIDAY_NAMES.get(what) or what.title().replace("'S", "'s")
    else:
        md = _MONTH_DAY.match(what)
        if not md or md["m"].lower() not in _MONTHS:
            return None
        try:
            year = int(md["y"]) if md["y"] else today.year
            when = date(year, _MONTHS[md["m"].lower()], int(md["d"]))
            if not md["y"] and when < today:
                when = date(year + 1, when.month, when.day)
        except ValueError:
            return None
        label = f"{when:%b} {when.day}"
    days = (when - today).days
    if days < 0:
        return None
    day_name = f"{when:%a %b} {when.day}, {when.year}"
    if days == 0:
        return f"{label} is today, {day_name}."
    return f"{days:,} day{'s' if days != 1 else ''} until {label} ({day_name})."


# ---------------------------------------------------------------- radio math
_FT = 0.3048
_HEIGHT = r"(?P<{0}>\d+(?:\.\d+)?)\s*(?P<u{0}>ft|feet|foot|'|m|meters?|metres?)?"
_LOS = re.compile(
    r"^(?:los|line\s+of\s+sight|radio\s+horizon)\s+"
    + _HEIGHT.format("a")
    + r"(?:\s+(?:and\s+|to\s+|,\s*)?"
    + _HEIGHT.format("b")
    + r")?(?:\s+(?:in\s+)?(?P<u>ft|feet|m|meters?|metres?))?$",
    re.I,
)


def _metric(unit: str | None) -> bool:
    return bool(unit) and unit.lower().startswith("m")


def _los(q: str) -> str | None:
    """Radio line of sight between two antenna heights over smooth earth
    (k = 4/3): d_km = 4.12 (sqrt h1 + sqrt h2), heights in meters."""
    m = _LOS.match(q)
    if not m:
        return None
    heights = []
    for key, other in (("a", "b"), ("b", "a")):
        if m[key] is None:
            continue
        # "los 30 20 m": a unit given once is for both heights.
        meters = _metric(m[f"u{key}"] or m["u"] or m[f"u{other}"])
        value = float(m[key])
        heights.append((value, "m" if meters else "ft", value if meters else value * _FT))
    if any(h[2] > 100_000 for h in heights):
        return None
    km = 4.12 * sum(math.sqrt(h[2]) for h in heights)
    shown = " and ".join(f"{_num(h[0])} {h[1]}" for h in heights)
    what = "antennas" if len(heights) > 1 else "antenna (to the ground)"
    return (
        f"Line of sight, {shown} {what}: about {_num(round(km / 1.609344, 1))} mi "
        f"({_num(round(km, 1))} km) over smooth earth, k=4/3."
    )


_FREQ = r"(?P<f>\d+(?:\.\d+)?)\s*(?P<fu>mhz|ghz|khz)?"
_FRESNEL = re.compile(
    r"^fresnel(?:\s+zone)?\s+(?P<d>\d+(?:\.\d+)?)\s*(?P<du>mi|miles?|km|kilometers?|kilometres?)?"
    r"(?:\s+(?:at\s+)?" + _FREQ + r")?$",
    re.I,
)
DEFAULT_MHZ = 910.525  # the US MeshCore preset


def _mhz(value: float, unit: str | None, *, ghz_under: float = 0) -> float:
    """A frequency in MHz: "915", "915 mhz", "2.4 ghz"; a bare number under
    ``ghz_under`` is GHz ("fresnel 5 2.4")."""
    unit = (unit or "").lower()
    if unit == "ghz" or (not unit and value < ghz_under):
        return value * 1000
    if unit == "khz":
        return value / 1000
    return value


def _fresnel(q: str) -> str | None:
    """The first Fresnel zone radius mid-path, r_m = 8.657 sqrt(d_km / f_GHz),
    the 60% to keep clear and the earth bulge mid-path (k = 4/3)."""
    m = _FRESNEL.match(q)
    if not m:
        return None
    dist = float(m["d"])
    metric = (m["du"] or "").lower().startswith("k")
    km = dist if metric else dist * 1.609344
    mhz = _mhz(float(m["f"]), m["fu"], ghz_under=10) if m["f"] else DEFAULT_MHZ
    if not (0 < km <= 1000 and 1 <= mhz <= 100_000):
        return None
    r = 8.657 * math.sqrt(km / (mhz / 1000))
    bulge = km * km / (8 * 1.333 * 6.371)
    if metric:
        size = f"{_num(round(r, 1))} m; keep 60% ({_num(round(0.6 * r, 1))} m)"
        bump = f"{_num(round(bulge, 1))} m"
    else:
        size = f"{_num(round(r / _FT))} ft; keep 60% ({_num(round(0.6 * r / _FT))} ft)"
        bump = f"{_num(round(bulge / _FT, 1))} ft"
    return (
        f"Fresnel, {_num(dist)} {'km' if metric else 'mi'} at {_num(mhz)} MHz: "
        f"radius {size} clear, plus {bump} earth bulge mid-path."
    )


_WAVE = re.compile(
    r"^(?:wavelength|wave\s+length|antenna)(?:\s+(?:for|of|at))?\s+" + _FREQ + "$", re.I
)


def _length(meters: float) -> str:
    if meters >= 2:
        return f"{_num(round(meters, 2))} m ({_num(round(meters / _FT, 1))} ft)"
    return f"{_num(round(meters * 100, 1))} cm ({_num(round(meters / 0.0254, 1))} in)"


def _wavelength(q: str) -> str | None:
    m = _WAVE.match(q)
    if not m:
        return None
    mhz = _mhz(float(m["f"]), m["fu"])
    if not 0.01 <= mhz <= 300_000:
        return None
    wave = 299.792458 / mhz
    return (
        f"{_num(mhz)} MHz: wavelength {_length(wave)}; 1/4 wave {_length(wave / 4)}, "
        f"1/2 wave {_length(wave / 2)} (free space)."
    )


_GRID_LL = re.compile(
    r"^(?:grid|grid\s+square|maidenhead|locator)\s+(?:for\s+)?"
    r"(?P<lat>-?\d{1,2}(?:\.\d+)?)\s*,?\s+(?P<lon>-?\d{1,3}(?:\.\d+)?)$",
    re.I,
)
_GRID_LOC = re.compile(
    r"^(?:grid|grid\s+square|maidenhead|locator)\s+(?P<g>[a-r]{2}\d{2}(?:[a-x]{2})?)$", re.I
)


def maidenhead(lat: float, lon: float) -> str:
    """The 6-character Maidenhead locator of a point."""
    lon, lat = lon + 180, lat + 90
    out = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    lon, lat = lon % 20, lat % 10
    out += str(int(lon // 2)) + str(int(lat // 1))
    lon, lat = lon % 2, lat % 1
    return out + chr(97 + int(lon * 12)) + chr(97 + int(lat * 24))


def grid_center(grid: str) -> tuple[float, float]:
    """The center (lat, lon) of a 4- or 6-character locator."""
    g = grid.upper()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6:
        lon += (ord(g[4]) - 65) / 12 + 1 / 24
        lat += (ord(g[5]) - 65) / 24 + 1 / 48
    else:
        lon, lat = lon + 1, lat + 0.5
    return lat, lon


def _grid(q: str) -> str | None:
    m = _GRID_LL.match(q)
    if m:
        lat, lon = float(m["lat"]), float(m["lon"])
        if not (-90 <= lat < 90 and -180 <= lon < 180):
            return None
        return f"Grid for {_num(lat)}, {_num(lon)}: {maidenhead(lat, lon)}."
    m = _GRID_LOC.match(q)
    if not m:
        return None
    g = m["g"]
    grid = g[:2].upper() + g[2:4] + g[4:].lower()
    lat, lon = grid_center(grid)
    ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    return f"{grid} center: {abs(lat):.4f}{ns} {abs(lon):.4f}{ew}."


_POWER_UNIT = r"(?P<u>w|watts?|mw|milliwatts?|kw|kilowatts?)"
_TO_WATTS = re.compile(
    r"^(?P<n>-?\d+(?:\.\d+)?)\s*dbm(?:\s+(?:to|in|as)\s+(?:watts?|w|mw|milliwatts?))?$"
    r"|^(?:dbm|watts?)\s+(?P<n2>-?\d+(?:\.\d+)?)(?:\s*dbm)?$",
    re.I,
)
_TO_DBM = re.compile(
    r"^(?P<n>\d+(?:\.\d+)?)\s*" + _POWER_UNIT + r"\s+(?:to|in|as)\s+dbm$"
    r"|^dbm\s+(?:of\s+)?(?P<n2>\d+(?:\.\d+)?)\s*(?P<u2>w|watts?|mw|milliwatts?|kw|kilowatts?)$",
    re.I,
)


def _watts(w: float) -> str:
    if w >= 1000:
        return f"{_num(round(w / 1000, 3))} kW"
    if w >= 1:
        return f"{_num(round(w, 3))} W"
    if w >= 0.001:
        return f"{_num(round(w * 1000, 3))} mW"
    return f"{w * 1e6:.3g} uW"


def _dbm(q: str) -> str | None:
    m = _TO_WATTS.match(q)
    if m:
        dbm = float(m["n"] or m["n2"])
        if not -200 <= dbm <= 120:
            return None
        return f"{_num(dbm)} dBm = {_watts(10 ** ((dbm - 30) / 10))}."
    m = _TO_DBM.match(q)
    if not m:
        return None
    value = float(m["n"] or m["n2"])
    unit = (m["u"] or m["u2"]).lower()
    mw = value * (1 if unit.startswith("m") else 1e6 if unit.startswith("k") else 1000)
    if mw <= 0:
        return None
    return f"{_watts(mw / 1000)} = {_num(round(10 * math.log10(mw), 1))} dBm."


_BARE_TEMP = re.compile(
    r"^(?P<n>-?\d+(?:\.\d+)?)\s*(?:degrees?\s+|deg\s+)?"
    r"(?P<a>°?[cf]|celsius|centigrade|fahrenheit)$",
    re.I,
)


def _bare_temp(q: str) -> str | None:
    """ "convert 30 c": the other scale."""
    m = _BARE_TEMP.match(q)
    if not m:
        return None
    n, a = _f(m["n"]), _TEMP[m["a"].lower()]
    b = "F" if a == "C" else "C"
    return f"{_num(n)}{a} = {_num(round(_from_c(_to_c(n, a), b), 1))}{b}"


# ---------------------------------------------------------------- fun
_COIN = re.compile(
    r"^(?:flip|toss)\s+(?:a\s+)?coin$|^coin\s+(?:flip|toss)$|^heads\s+or\s+tails$", re.I
)
_DICE = re.compile(
    r"^roll\s+(?:a\s+|an\s+|the\s+)?(?:(?P<n>\d{1,2})\s*)?d(?P<s>\d{1,4})$"
    r"|^roll\s+(?:a\s+|the\s+|(?P<n2>\d{1,2})\s+)?(?:die|dice)$",
    re.I,
)
_PICK = re.compile(
    r"^(?:pick|choose|give\s+me)\s+a\s+(?:random\s+)?number\s+(?:between|from)\s+"
    r"(?P<a>-?\d{1,9})\s+(?:and|to|-)\s+(?P<b>-?\d{1,9})$",
    re.I,
)


def _fun(q: str, rng: random.Random) -> str | None:
    if _COIN.match(q):
        return f"{rng.choice(['Heads', 'Tails'])}!"
    m = _DICE.match(q)
    if m:
        n = int(m["n"] or m["n2"] or 1)
        sides = int(m["s"] or 6)
        if not 1 <= n <= 20 or not 2 <= sides <= 1000:
            return None
        rolls = [rng.randint(1, sides) for _ in range(n)]
        if n == 1:
            return f"d{sides}: {rolls[0]}"
        return f"{n}d{sides}: {' + '.join(map(str, rolls))} = {sum(rolls)}"
    m = _PICK.match(q)
    if m:
        a, b = sorted((int(m["a"]), int(m["b"])))
        return f"{rng.randint(a, b):,}"
    return None


# ---------------------------------------------------------------- today
_TODAY = re.compile(
    r"^(?:(?:what|which)\s+)?(?:is\s+)?(?:the\s+)?(?:"
    r"(?:current\s+)?(?:time|date|day|year)(?:\s+(?:is\s+it|today|now|right\s+now|is\s+today))?"
    r"|today'?s\s+date|today|time\s+and\s+date|date\s+and\s+time)$",
    re.I,
)


def _today(q: str, now: datetime) -> str | None:
    if not _TODAY.match(q):
        return None
    return f"{now:%I:%M %p %Z}, {now:%a %b} {now.day}, {now.year}.".lstrip("0")


# ---------------------------------------------------------------- dates
_NUM_DATE = re.compile(r"^(?P<m>\d{1,2})/(?P<d>\d{1,2})(?:/(?P<y>\d{4}))?$")


def _a_date(what: str, today: date, *, ahead: bool) -> tuple[date, str] | None:
    """A holiday or month/day (with an optional year) as a date and a label:
    the next one when ``ahead``, else the last one (today counts both ways)."""
    what = re.sub(r"^(?:the\s+)?(?:next\s+|last\s+|this\s+)?", "", what.lower().strip(" ?.,"))
    held = re.fullmatch(r"(?P<h>.+?),?\s+(?P<y>\d{4})", what)
    if held and held["h"] in _HOLIDAYS:  # "thanksgiving 2027"
        when = _HOLIDAYS[held["h"]](int(held["y"]))
        return when, f"{held['h'].title().replace(chr(39) + 'S', chr(39) + 's')} {when.year}"
    if what in _HOLIDAYS:
        when = _HOLIDAYS[what](today.year)
        if ahead and when < today:
            when = _HOLIDAYS[what](today.year + 1)
        if not ahead and when > today:
            when = _HOLIDAYS[what](today.year - 1)
        return when, f"{what.title().replace(chr(39) + 'S', chr(39) + 's')} {when.year}"
    md = _MONTH_DAY.match(what) or _NUM_DATE.match(what)
    if not md:
        return None
    month = _MONTHS.get(md["m"].lower()) if not md["m"].isdigit() else int(md["m"])
    if not month:
        return None
    try:
        year = int(md["y"]) if md["y"] else today.year
        when = date(year, month, int(md["d"]))
        if not md["y"] and ahead and when < today:
            when = date(year + 1, month, when.day)
        if not md["y"] and not ahead and when > today:
            when = date(year - 1, month, when.day)
    except ValueError:
        return None
    return when, f"{when:%b} {when.day}, {when.year}"


_WEEKDAY = re.compile(
    r"^(?:(?:(?:what|which)\s+)?day\s+(?:of\s+the\s+week\s+)?(?:is|was|will|does|did|falls?)"
    r"|when\s+(?:is|was))\s+(?:be\s+)?(?P<what>.+?)(?:\s+(?:fall|falls|land|lands|be|on|this\s+year))*$",
    re.I,
)


def _weekday(q: str, today: date) -> str | None:
    m = _WEEKDAY.match(q)
    if not m:
        return None
    found = _a_date(m["what"], today, ahead=True)
    if not found:
        return None
    when, label = found
    verb = "is" if when >= today else "was"
    if not label.startswith(f"{when:%b} "):  # a holiday: say its date too
        return f"{label} {verb} a {when:%A} ({when:%b} {when.day})."
    return f"{label} {verb} a {when:%A}."


_SINCE = re.compile(
    r"^(?:how\s+(?:many\s+|long\s+)?)?(?P<unit>days?|weeks?|years?)?\s*(?:has\s+it\s+been\s+)?"
    r"(?:since|from)\s+(?P<what>.+)$",
    re.I,
)


def _since(q: str, today: date) -> str | None:
    m = _SINCE.match(q)
    if not m or not (m["unit"] or q.lower().startswith("how long")):
        return None
    found = _a_date(m["what"], today, ahead=False)
    if not found:
        return None
    when, label = found
    days = (today - when).days
    unit = (m["unit"] or "days").lower().rstrip("s")
    if unit == "week":
        return f"{days / 7:,.1f} weeks since {label} ({days:,} days)."
    if unit == "year":
        return f"{_num(round(days / 365.2425, 2))} years since {label} ({days:,} days)."
    return f"{days:,} day{'s' if days != 1 else ''} since {label} ({when:%a})."


# ---------------------------------------------------------------- moon
SYNODIC_DAYS = 29.530588853
_UNIX_JD = 2440587.5  # the Julian day of 1970-01-01 00:00 UTC
# Meeus, Astronomical Algorithms ch. 49: the main periodic terms of a true
# new (0) or full (0.5) moon, good to a few minutes.
_PHASE_TERMS = {
    0.0: (-0.40720, 0.17241, 0.01608, 0.01039, 0.00739, -0.00514, 0.00208),
    0.5: (-0.40614, 0.17302, 0.01614, 0.01043, 0.00734, -0.00515, 0.00209),
}


def moon_phase_at(k: float) -> datetime:
    """The true new moon (whole ``k``) or full moon (``k`` + 0.5), counted in
    lunations from the new moon of Jan 6, 2000, as a UTC time."""
    t = k / 1236.85
    jde = 2451550.09766 + SYNODIC_DAYS * k + 0.00015437 * t * t
    e = 1 - 0.002516 * t - 0.0000074 * t * t
    rad = math.radians
    m = rad(2.5534 + 29.10535670 * k - 0.0000014 * t * t)
    mp = rad(201.5643 + 385.81693528 * k + 0.0107582 * t * t)
    f = rad(160.7108 + 390.67050284 * k - 0.0016118 * t * t)
    om = rad(124.7746 - 1.56375588 * k + 0.0020672 * t * t)
    a, b, c, d, g, h, i = _PHASE_TERMS[k % 1]
    jde += (
        a * math.sin(mp)
        + b * e * math.sin(m)
        + c * math.sin(2 * mp)
        + d * math.sin(2 * f)
        + g * e * math.sin(mp - m)
        + h * e * math.sin(mp + m)
        + i * e * e * math.sin(2 * m)
        - 0.00111 * math.sin(mp - 2 * f)
        - 0.00057 * math.sin(mp + 2 * f)
        + 0.00056 * e * math.sin(2 * mp + m)
        - 0.00042 * math.sin(3 * mp)
        + 0.00042 * e * math.sin(m + 2 * f)
        + 0.00038 * e * math.sin(m - 2 * f)
        - 0.00024 * e * math.sin(2 * mp - m)
        - 0.00017 * math.sin(om)
    )
    return datetime.fromtimestamp((jde - _UNIX_JD) * 86400, ZoneInfo("UTC"))


def _lunation(now: datetime) -> float:
    """The lunation number of the last new moon at or before ``now``."""
    k = math.floor((now - moon_phase_at(0)).total_seconds() / 86400 / SYNODIC_DAYS)
    while moon_phase_at(k + 1) <= now:
        k += 1
    while moon_phase_at(k) > now:
        k -= 1
    return k


_MOON = re.compile(
    r"^(?:the\s+)?(?:moon(?:\s+phase)?(?:\s+(?:tonight|today|now))?|phase\s+of\s+the\s+moon"
    r"|(?:the\s+)?moon'?s?\s+phase|(?:what\s+|which\s+)?phase\s+is\s+the\s+moon(?:\s+in)?"
    r"|(?:when\s+is\s+)?(?:the\s+)?next\s+(?P<next>full|new)\s+moon"
    r"|is\s+it\s+a\s+full\s+moon(?:\s+tonight)?)$",
    re.I,
)
_PHASES = (  # (share of the cycle, name)
    (0.0625, "new moon"),
    (0.1875, "waxing crescent"),
    (0.3125, "first quarter"),
    (0.4375, "waxing gibbous"),
    (0.5625, "full moon"),
    (0.6875, "waning gibbous"),
    (0.8125, "last quarter"),
    (0.9375, "waning crescent"),
    (1.0, "new moon"),
)


def _moon(q: str, now: datetime) -> str | None:
    m = _MOON.match(q)
    if not m:
        return None
    k = _lunation(now)
    last_new, full, next_new = (moon_phase_at(k + x) for x in (0, 0.5, 1))
    if full <= now:
        full = moon_phase_at(k + 1.5)
    share = (now - last_new) / (next_new - last_new)
    lit = round((1 - math.cos(2 * math.pi * share)) / 2 * 100)
    phase = next(name for end, name in _PHASES if share < end)

    def day(when: datetime) -> str:
        local = when.astimezone(now.tzinfo)
        return f"{local:%a %b} {local.day}"

    if m["next"]:
        kind = m["next"].lower()
        return f"Next {kind} moon: {day(full if kind == 'full' else next_new)}."
    return f"Moon: {phase}, {lit}% lit. Next full moon {day(full)}, new moon {day(next_new)}."


# ---------------------------------------------------------------- jokes
_JOKE = re.compile(
    r"^(?:(?:can|could|would)\s+you\s+|please\s+|hey\s+)?(?:(?:tell|give|send)\s+(?:me|us)?\s*"
    r"|(?:do\s+you\s+)?(?:know|got|have)\s+|another\s+|one\s+more\s+)?"
    r"(?:a\s+|an\s+|another\s+|any\s+|some\s+|one\s+more\s+)?"
    r"(?:good\s+|funny\s+|dad\s+|corny\s+|nerdy?\s+|ham\s+(?:radio\s+)?|radio\s+|mesh\s+|clean\s+)?"
    r"jokes?(?:\s+please)?$|^make\s+(?:me|us)\s+laugh$|^say\s+something\s+funny$",
    re.I,
)
JOKES = (
    "Why did the antenna go to the party? It heard the reception would be great.",
    "I'd tell you a UDP joke, but you might not get it.",
    "I'd tell you a LoRa joke, but it might take a few hops to reach you.",
    "Why do mesh nodes make good friends? They always pass the message along.",
    "I told my radio a joke. It didn't laugh, but it picked up on it.",
    "There are 10 kinds of people: those who know binary and those who don't.",
    "Why was the computer cold? It left its Windows open.",
    "I'm reading a book on anti-gravity. It's impossible to put down.",
    "Why don't skeletons fight each other? They don't have the guts.",
    "What do you call a fake noodle? An impasta.",
    "Why did the scarecrow win an award? He was outstanding in his field.",
    "What did the ocean say to the beach? Nothing, it just waved.",
    "Why can't a bicycle stand on its own? It's two tired.",
    "Parallel lines have so much in common. Shame they'll never meet.",
    "Why did the math book look sad? It had too many problems.",
    "What do you call a bear with no teeth? A gummy bear.",
    "I used to hate facial hair, but then it grew on me.",
    "How does a penguin build its house? Igloos it together.",
    "Why don't eggs tell jokes? They'd crack each other up.",
    "What do you call an alligator in a vest? An investigator.",
    "What do you call a sleeping bull? A bulldozer.",
    "Why are ghosts bad liars? You can see right through them.",
    "Why did the coffee file a police report? It got mugged.",
    "What did one wall say to the other? Meet you at the corner.",
    "Why did the repeater get promoted? It always passed things along.",
    "What's a ham's favorite snack? Anything with a good signal-to-crunch ratio.",
)


# ---------------------------------------------------------------- 8-ball
_EIGHT_BALL = re.compile(r"^(?:magic\s+)?8[\s-]?ball\b[\s,:]*(?P<q>.*)$|^yes\s+or\s+no\b.*$", re.I)
EIGHT_BALL = (
    "It is certain.",
    "Without a doubt.",
    "Yes, definitely.",
    "You may rely on it.",
    "As I see it, yes.",
    "Most likely.",
    "Outlook good.",
    "Yes.",
    "Signs point to yes.",
    "Reply hazy, try again.",
    "Ask again later.",
    "Better not tell you now.",
    "Cannot predict now.",
    "Concentrate and ask again.",
    "Don't count on it.",
    "My reply is no.",
    "My sources say no.",
    "Outlook not so good.",
    "Very doubtful.",
)


def _laughs(q: str, rng: random.Random) -> str | None:
    if _JOKE.match(q):
        return rng.choice(JOKES)
    if _EIGHT_BALL.match(q):
        return f"8-ball: {rng.choice(EIGHT_BALL)}"
    return None


# ---------------------------------------------------------------- hints
# A bare ask keyword that needs something after it gets its usage, with no
# lookup and no LLM call: "ask flight" -> "flight: add a flight number, ...".
# Each hint starts "<word>: ", which is never a command (only "ask:" is).
ASK_HINTS = {
    "flight": "flight: add a flight number, e.g. ask flight AA100",
    "call": "call: add a US callsign, e.g. ask call W1AW",
    "define": "define: add a word, e.g. ask define ephemeral",
    "wiki": "wiki: add a topic, e.g. ask wiki Ada Lovelace",
    "score": "score: add a US team or league, e.g. ask score Dolphins",
    "distance": "distance: add two places, e.g. ask distance Tampa to Ocala",
    "los": "los: add antenna heights in feet, e.g. ask los 30 6",
    "fresnel": "fresnel: add a path in miles, e.g. ask fresnel 10",
    "wavelength": "wavelength: add a frequency in MHz, e.g. ask wavelength 915",
    "grid": "grid: add a locator or lat lon, e.g. ask grid EL87",
    "dbm": "dbm: add dBm or watts, e.g. ask dbm 30, ask 5 w to dbm",
    "convert": "convert: add a value and units, e.g. ask convert 72f to c",
}
_HINT_ALIASES = {
    "flights": "flight",
    "callsign": "call",
    "call sign": "call",
    "definition": "define",
    "wikipedia": "wiki",
    "scores": "score",
    "line of sight": "los",
    "radio horizon": "los",
    "wave length": "wavelength",
    "grid square": "grid",
    "maidenhead": "grid",
    "locator": "grid",
}


def ask_hint(question: str) -> str | None:
    """The usage hint for a bare keyword that needs an argument, else None."""
    key = " ".join((question or "").lower().split()).strip(" ?!.")
    return ASK_HINTS.get(_HINT_ALIASES.get(key, key))


# ---------------------------------------------------------------- about
# Questions about the bot itself, answered the same way every time: who made
# it, and whether it is an AI. The name is the operator's (the bot settings'
# operator name, else the bot's label).
_ABOUT_LEAD = re.compile(r"^(?:(?:hey|hi|yo)\s+)?(?:(?:bot|robot)\s*[,:]?\s+)?", re.I)
_WHO_MADE = re.compile(
    r"^(?:who|whom)\s+(?:made|created|built|programmed|coded|wrote|designed|invented|owns|runs)"
    r"\s+(?:you|u|this\s+bot|the\s+bot|this\s+thing)$"
    r"|^(?:who|what)(?:'s|s|\s+is|\s+are)?\s+(?:your|ur)\s+"
    r"(?:creator|maker|owner|dev|developer|programmer|author|builder|inventor|master|boss|daddy)s?$"
    r"|^(?:who\s+)?(?:is\s+)?(?:your|ur)\s+(?:creator|maker|owner)$"
    r"|^who\s+are\s+you\s+(?:made|created|built)\s+by$",
    re.I,
)
_ARE_YOU = re.compile(
    r"^(?:are|r)\s+(?:you|u|ya)\s+(?:an?\s+)?(?P<what>"
    r"ai|a\.?i\.?|artificial\s+intelligence|bot|robot|chat\s*bot|llm|machine|computer|program"
    r"|human|a\s+human|a?\s*real\s+person|person|alive|a\s+person)$"
    r"|^is\s+(?:this|that|it)\s+(?:an?\s+)?(?P<what2>ai|a\.?i\.?|bot|robot|chat\s*bot|a\s+person|a\s+human|human)$",
    re.I,
)
_HUMAN = re.compile(r"human|person|alive", re.I)


def _about_text(question: str) -> str:
    q = " ".join((question or "").replace("\u2019", "'").split()).strip(" ?!.,")
    return _ABOUT_LEAD.sub("", q, count=1).strip(" ?!.,")


def is_about(question: str) -> bool:
    """True for "who made you" and "are you an AI" style questions."""
    q = _about_text(question)
    return bool(q) and bool(_WHO_MADE.match(q) or _ARE_YOU.match(q))


def about_answer(question: str, creator: str) -> str | None:
    """The fixed answer about the bot itself, or None when ``question`` is not
    one or there is no creator name to give."""
    name = " ".join((creator or "").split())
    q = _about_text(question)
    if not name or not q:
        return None
    if _WHO_MADE.match(q):
        return f"{name} is my creator."
    m = _ARE_YOU.match(q)
    if m:
        what = m["what"] or m["what2"] or ""
        if _HUMAN.search(what):
            return f"No, I'm an AI, created by {name} for you."
        return f"Yes, I'm an AI, created by {name} for you."
    return None


# ---------------------------------------------------------------- entry
def local_answer(question: str, now: datetime, rng: random.Random | None = None) -> str | None:
    """The instant answer to ``question`` at ``now`` (an aware local time),
    or None when it is not math, a conversion, a time or date, a countdown,
    the moon, a coin, dice, a joke, the 8-ball or a bare keyword's hint."""
    hint = ask_hint(question)
    if hint:
        return hint
    q = _plain(question)
    if not q or len(q) > 160:
        return None
    if re.match(r"(?i)^\s*convert\s", question or ""):
        out = _bare_temp(q)
        if out:
            return out
    for step in (
        _percent,
        _convert,
        lambda x: _holidays(x, now.date()),
        _los,
        _fresnel,
        _wavelength,
        _grid,
        _dbm,
        lambda x: _time_in(x, now),
        lambda x: _until(x, now.date()),
        lambda x: _today(x, now),
        lambda x: _weekday(x, now.date()),
        lambda x: _since(x, now.date()),
        lambda x: _moon(x, now),
        lambda x: _fun(x, rng or random.Random()),
        lambda x: _laughs(x, rng or random.Random()),
        _math,
    ):
        try:
            out = step(q)
        except (ValueError, OverflowError, ArithmeticError):
            out = None
        if out:
            return out
    return None


def is_instant(question: str) -> bool:
    """True when :func:`local_answer` answers ``question`` (any time of day)."""
    return local_answer(question, datetime.now().astimezone()) is not None


# ---------------------------------------------------------------- direct
_PRICE_NAMES = "|".join(sorted((re.escape(k) for k in {**METALS, **COINS}), key=len, reverse=True))
# "gold price", "what is the price of bitcoin", "btc to usd", "how much is a bitcoin"
_SIMPLE_PRICE = re.compile(
    r"^(?:(?:what\s+is|what's|whats|how\s+much\s+is|how\s+much\s+are|check|get)\s+)?"
    r"(?:the\s+|an?\s+|one\s+)?(?:current\s+|live\s+|today'?s\s+|latest\s+)?"
    r"(?:(?:spot\s+)?prices?\s+(?:of\s+|for\s+|on\s+)?(?:an?\s+|one\s+)?)?"
    rf"(?P<name>{_PRICE_NAMES})"
    r"(?:\s+(?:spot\s+price|spot|prices?|value|rate|worth|price\s+now))?"
    r"(?:\s+(?:today|now|right\s+now|in\s+usd|in\s+dollars|usd|to\s+usd|in\s+us\s+dollars))?$",
    re.I,
)


def direct_kind(question: str) -> str:
    """How an ask is answered without the LLM: "about" (who made the bot, is
    it an AI), "instant" (worked out here),
    "keyword" (an ask keyword's one lookup, keywords.py), "prices" (a metal or
    coin spot price), "quote" (a stock, index, commodity or currency rate), or
    "" (the LLM answers it)."""
    from app.othex.bot.keywords import keyword_ask

    raw = " ".join((question or "").replace("’", "'").split())
    q = raw.strip(" ?!.")
    if not q:
        return ""
    if is_about(raw):
        return "about"
    if is_instant(raw):  # "5!" keeps its "!"
        return "instant"
    if is_mesh_question(q):  # "wiki Hill on the mesh": no site is asked for it
        return ""
    kw = keyword_ask(q)
    if kw is not None:
        return kw[0] if kw[0] in ("prices", "quote") else "keyword"
    if _SIMPLE_PRICE.match(q):
        return "prices"
    if quote_ask(q) is not None:
        return "quote"
    return ""
