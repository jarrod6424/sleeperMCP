"""
Game-day weather for one NFL week: the conditions, where each number came
from, and an explicit reason wherever there is no number.

It reports conditions. It does not grade players and it changes no
projection. What a condition has historically been worth is measured by
tools/weather_backtest.py and quoted, with its uncertainty, in
WEATHER_EFFECTS, so a reader can weigh it rather than take it on trust.

Sources
-------
  schedule  nflverse games.csv: kickoff (always US Eastern, wherever the game
            is played), roof, stadium, location, and for played games the
            recorded kickoff temperature and wind.
  forecast  National Weather Service gridpoint forecast: free, keyless,
            US-only, about seven days ahead, in metric units.

The game window
---------------
A forecast is aggregated from kickoff to kickoff + GAME_WINDOW_HOURS:

  wind_mph         mean sustained wind (time-weighted)
  gust_mph         highest gust
  temp_f           mean temperature
  precip_prob_pct  highest chance of precipitation in the window
  precip_mm        expected liquid precipitation over the window
  snow_mm          expected snowfall over the window
  conditions       NWS weather phrases in the window ("likely light rain")

A precipitation chance is not an amount: 74% of a passing shower and 96% of
a downpour are different games, which is why both are reported. How far ahead
NWS forecasts amounts depends on the forecast office. In December 2026
Cleveland, Nashville and Seattle published amounts seven days out while
Chicago and New York stopped at under three, so a Sunday game checked on
Thursday can have wind_mph and a null precip_mm. That is the per-field
provenance doing its job, not a bug.

Provenance, per field
---------------------
  forecast:nws                     NWS forecast over the game window
  measured:nflverse_game_record    recorded at kickoff for a played game
  not_applicable:indoor            dome, or retractable roof recorded closed
  missing:roof_status_unknown      retractable roof, decided on game day
  missing:neutral_site             nflverse files many neutral-site games
                                   under the HOME team's stadium (Sao Paulo
                                   as SoFi, Berlin as Lucas Oil), so there is
                                   no trustworthy location
  missing:unknown_venue            stadium_id not in venues.VENUES
  missing:no_kickoff_time          schedule row has no date or time
  missing:beyond_forecast_horizon  the window ends after the forecast does
  missing:forecast_window_passed   the window started before the forecast did
  missing:incomplete_forecast      the forecast has a hole inside the window
  missing:forecast_unavailable     the NWS request failed
  missing:unexpected_unit          a layer came in a unit this code does not
                                   convert
  missing:not_recorded             played, but the schedule has no value

missing:not_recorded is common and not a fault here: nflverse stopped filling
temperature and wind after week 4 of 2026.

Flags
-----
Two thresholds, chosen because tools/weather_backtest.py found them worth
reporting, and named for the measurement, not for a verdict:

  wind_15plus    wind_mph >= 15
  precip_likely  precip_prob_pct >= 60 (NWS's own "likely") and at least
                 1 mm expected in the window. Where NWS has not forecast an
                 amount yet (precip_mm null), the chance alone decides it:
                 a 96% chance of moderate rain should not go unflagged
                 because one office publishes amounts later than another.

There is no temperature flag. The backtest found none: the largest of 18
position-by-temperature cells was z -1.9 (WRs at 33-49F), about what 18
tries produce by chance, and the colder bucket showed nothing at all.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .config import (
    CACHE_DIR,
    NFLVERSE_CACHE_TTL,
    NFLVERSE_SOURCE,
    NWS_POINTS_TTL,
    NWS_SOURCE,
    SPORT,
    WEATHER_CACHE_TTL,
)
from .http import get_json, nflverse_csv, nws_get
from .stats import to_nflverse_team
from .venues import VENUES

GAME_WINDOW_HOURS = 3.0
# Skip the request entirely for kickoffs further out than any NWS forecast.
FORECAST_HORIZON = timedelta(days=8)

WIND_FLAG_MPH = 15.0
PRECIP_FLAG_PROB = 60.0
PRECIP_FLAG_MM = 1.0

FIELDS = ("wind_mph", "gust_mph", "temp_f", "precip_prob_pct", "precip_mm", "snow_mm", "conditions")

PROV_FORECAST = "forecast:nws"
PROV_RECORD = "measured:nflverse_game_record"
PROV_INDOOR = "not_applicable:indoor"
PROV_ROOF_UNKNOWN = "missing:roof_status_unknown"
PROV_NEUTRAL = "missing:neutral_site"
PROV_UNKNOWN_VENUE = "missing:unknown_venue"
PROV_NO_KICKOFF = "missing:no_kickoff_time"
PROV_HORIZON = "missing:beyond_forecast_horizon"
PROV_PASSED = "missing:forecast_window_passed"
PROV_GAP = "missing:incomplete_forecast"
PROV_UNAVAILABLE = "missing:forecast_unavailable"
PROV_UNIT = "missing:unexpected_unit"
PROV_NOT_RECORDED = "missing:not_recorded"

# Measured by tools/weather_backtest.py: 2018-2025 regular seasons, league
# 1312218810614300672 (PPR) scoring, top-N players by projection, actual
# minus the projection start_sit_advice ranks on. Each pair is (effect in
# points per player-game, z with SE clustered by game).
#
#   pooled       against calm, dry outdoor games
#   within_week  against games played the same weekend only, which removes
#                the late-season tilt of windy games
#   halves       pooled, 2018-2021 and 2022-2025 run separately
#
# A cell is quoted as an effect only when pooled and within_week agree in
# sign and either reaches |z| 1. It is called consistent only when each
# half on its own points the same way with |z| of at least 1; otherwise the
# note says so and gives both halves. Rain at kickoff (wind under 15 mph) is
# the measured condition behind precip_likely. Snow had 16 outdoor games in
# eight seasons, too few to quote on its own. Re-run the backtest before
# changing any number here. See docs/WEATHER_BACKTEST.md.
Cell = dict[str, tuple]
WEATHER_EFFECTS: dict[str, dict[str, Cell]] = {
    "wind_15plus": {
        "QB": {"pooled": (-1.65, -2.9), "within_week": (-1.11, -1.8), "halves": ((-1.08, -1.3), (-2.27, -3.0))},
        "RB": {"pooled": (-0.21, -0.7), "within_week": (-0.24, -0.7), "halves": ((0.30, 0.7), (-0.81, -2.0))},
        "WR": {"pooled": (-0.79, -2.4), "within_week": (-0.67, -2.0), "halves": ((-0.68, -1.5), (-0.95, -2.1))},
        "TE": {"pooled": (-0.94, -1.8), "within_week": (-0.40, -0.7), "halves": ((-0.92, -1.3), (-0.86, -1.1))},
        "K": {"pooled": (-0.78, -2.4), "within_week": (-0.74, -2.3), "halves": ((-0.45, -1.1), (-1.08, -2.2))},
        "DEF": {"pooled": (1.35, 2.6), "within_week": (1.61, 3.1), "halves": ((0.63, 0.9), (2.55, 3.3))},
    },
    "precip_likely": {
        "QB": {"pooled": (-1.63, -2.5), "within_week": (-1.62, -2.4), "halves": ((-1.16, -1.3), (-2.10, -2.1))},
        "RB": {"pooled": (-0.76, -2.4), "within_week": (-0.89, -2.3), "halves": ((-0.15, -0.3), (-1.44, -3.5))},
        "WR": {"pooled": (-1.07, -2.8), "within_week": (-1.28, -3.0), "halves": ((-0.66, -1.3), (-1.51, -2.6))},
        "TE": {"pooled": (-1.01, -2.0), "within_week": (-0.42, -0.8), "halves": ((-1.01, -1.6), (-0.94, -1.1))},
        "K": {"pooled": (0.12, 0.3), "within_week": (0.12, 0.3), "halves": ((0.28, 0.4), (-0.08, -0.1))},
        "DEF": {"pooled": (1.10, 1.8), "within_week": (0.98, 1.5), "halves": ((1.02, 1.3), (1.25, 1.3))},
    },
}

_FLAG_WORDS = {"wind_15plus": "15+ mph wind", "precip_likely": "rain at kickoff"}
_POS_PLURAL = {"QB": "QBs", "RB": "RBs", "WR": "WRs", "TE": "TEs", "K": "kickers", "DEF": "DEFs"}


def effect_note(flag: str, position: str | None) -> str | None:
    """One or two sentences quoting the backtest for this flag and position."""
    pos = (position or "").upper()
    cell = WEATHER_EFFECTS.get(flag, {}).get(pos)
    if not cell:
        return None
    (p, zp), (w, zw) = cell["pooled"], cell["within_week"]
    who = _POS_PLURAL.get(pos, pos)
    cond = _FLAG_WORDS.get(flag, flag)
    if max(abs(zp), abs(zw)) < 1.0 or p * w < 0:
        return f"2018-2025 backtest: no measurable effect on {who} in {cond} ({p:+.1f}, z {zp:+.1f})."
    lo, hi = sorted((abs(p), abs(w)))
    zlo, zhi = sorted((zp, zw), key=abs)
    direction = "below" if p < 0 else "above"
    size = f"{lo:.1f}" if round(lo, 1) == round(hi, 1) else f"{lo:.1f} to {hi:.1f}"
    note = (f"2018-2025 backtest: {who} in {cond} finished {size} pts {direction} "
            f"projection (z {zlo:+.1f} to {zhi:+.1f}).")
    (e1, z1), (e2, z2) = cell["halves"]
    if not all(e * p > 0 and abs(z) >= 1.0 for e, z in ((e1, z1), (e2, z2))):
        note += (f" Not consistent across the sample: 2018-2021 {e1:+.1f} (z {z1:+.1f}), "
                 f"2022-2025 {e2:+.1f} (z {z2:+.1f}).")
    return note


# --------------------------------------------------------------------------
# Time
# --------------------------------------------------------------------------


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    first = datetime(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def _eastern_dst(local: datetime) -> bool:
    """US rule since 2007: 2 AM on the second Sunday of March to 2 AM on the
    first Sunday of November. Written out rather than taken from zoneinfo so
    there is no tzdata dependency to forget on Windows."""
    start = _nth_sunday(local.year, 3, 2).replace(hour=2)
    end = _nth_sunday(local.year, 11, 1).replace(hour=2)
    return start <= local < end


def eastern_to_utc(gameday: str | None, gametime: str | None) -> datetime | None:
    """nflverse kickoff, which is US Eastern for every game, as UTC."""
    try:
        local = datetime.strptime(f"{gameday} {gametime}", "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None
    hours = 4 if _eastern_dst(local) else 5
    return (local + timedelta(hours=hours)).replace(tzinfo=timezone.utc)


_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def parse_valid_time(text: str | None) -> tuple[datetime, datetime] | None:
    """NWS validTime "2026-12-06T18:00:00+00:00/PT6H" -> (start, end) in UTC."""
    if not text or "/" not in text:
        return None
    start_s, dur_s = text.split("/", 1)
    m = _DURATION.match(dur_s)
    if not m:
        return None
    try:
        start = datetime.fromisoformat(start_s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    end = start + timedelta(days=d, hours=h, minutes=mi, seconds=s)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


# --------------------------------------------------------------------------
# Gridpoint layers
# --------------------------------------------------------------------------


def _to_mph(value: float, uom: str) -> float | None:
    if uom.endswith("km_h-1"):
        return value * 0.621371
    if uom.endswith("m_s-1"):
        return value * 2.23694
    if uom.endswith("mph") or uom.endswith("mi_h-1"):
        return value
    return None


def _to_f(value: float, uom: str) -> float | None:
    if uom.endswith("degC"):
        return value * 9 / 5 + 32
    if uom.endswith("degF"):
        return value
    return None


def _to_mm(value: float, uom: str) -> float | None:
    if uom.endswith(":mm"):
        return value
    if uom.endswith(":cm"):
        return value * 10
    if uom.endswith(":in"):
        return value * 25.4
    return None


def _as_is(value: float, uom: str) -> float | None:
    return value if uom.endswith("percent") else None


def window_stat(layer: dict | None, w0: datetime, w1: datetime, how: str,
                convert: Callable[[float, str], float | None]) -> tuple[Any, str | None]:
    """Aggregate one layer over [w0, w1). Returns (value, provenance-if-missing).

    mean  time-weighted mean (wind, temperature)
    max   highest value touching the window (gusts, precipitation chance)
    sum   amount spread evenly over each interval, summed over the overlap
          (a 6-hour 3 mm block overlapping the window by 3 hours adds 1.5 mm)

    A layer that does not reach across the whole window returns None, not a
    partial average: half a window of calm is not a forecast of calm.
    """
    if not layer:
        return None, PROV_HORIZON
    uom = layer.get("uom") or ""
    values = layer.get("values") or []
    need = (w1 - w0).total_seconds() / 3600
    covered = acc = 0.0
    best = None
    earliest = latest = None
    for item in values:
        span = parse_valid_time(item.get("validTime"))
        if span is None or item.get("value") is None:
            continue
        s, e = span
        earliest = s if earliest is None else min(earliest, s)
        latest = e if latest is None else max(latest, e)
        lo, hi = max(s, w0), min(e, w1)
        if hi <= lo:
            continue
        v = convert(float(item["value"]), uom)
        if v is None:
            return None, PROV_UNIT
        overlap = (hi - lo).total_seconds() / 3600
        covered += overlap
        if how == "mean":
            acc += v * overlap
        elif how == "sum":
            acc += v * overlap / ((e - s).total_seconds() / 3600)
        else:
            best = v if best is None else max(best, v)
    if covered < need - 1e-6:
        return None, _coverage_gap(earliest, latest, w0, w1)
    if how == "mean":
        return acc / covered, None
    if how == "sum":
        return acc, None
    return best, None


def _coverage_gap(earliest, latest, w0: datetime, w1: datetime) -> str:
    """Why a layer does not cover the whole window."""
    if latest is None or latest < w1:
        return PROV_HORIZON
    if earliest > w0:
        return PROV_PASSED
    return PROV_GAP


def window_conditions(layer: dict | None, w0: datetime, w1: datetime) -> tuple[list[str] | None, str | None]:
    """NWS weather phrases touching the window, in time order, deduplicated.
    [] means the forecast covers the window and calls for no weather."""
    if not layer:
        return None, PROV_HORIZON
    phrases: list[str] = []
    covered = 0.0
    earliest = latest = None
    for item in layer.get("values") or []:
        span = parse_valid_time(item.get("validTime"))
        if span is None:
            continue
        earliest = span[0] if earliest is None else min(earliest, span[0])
        latest = span[1] if latest is None else max(latest, span[1])
        lo, hi = max(span[0], w0), min(span[1], w1)
        if hi <= lo:
            continue
        covered += (hi - lo).total_seconds() / 3600
        for w in item.get("value") or []:
            if not isinstance(w, dict) or not w.get("weather"):
                continue
            words = (w.get("coverage"), w.get("intensity"), w.get("weather"))
            text = " ".join(str(x).replace("_", " ") for x in words if x)
            if text not in phrases:
                phrases.append(text)
    if covered < (w1 - w0).total_seconds() / 3600 - 1e-6:
        return None, _coverage_gap(earliest, latest, w0, w1)
    return phrases, None


_LAYERS = (
    # field, NWS layer, aggregation, converter, decimals
    ("wind_mph", "windSpeed", "mean", _to_mph, 1),
    ("gust_mph", "windGust", "max", _to_mph, 1),
    ("temp_f", "temperature", "mean", _to_f, 0),
    ("precip_prob_pct", "probabilityOfPrecipitation", "max", _as_is, 0),
    ("precip_mm", "quantitativePrecipitation", "sum", _to_mm, 1),
    ("snow_mm", "snowfallAmount", "sum", _to_mm, 1),
)


def forecast_window(props: dict, kickoff: datetime) -> tuple[dict, dict]:
    """(values, provenance) for every field, from one gridpoint response."""
    w0, w1 = kickoff, kickoff + timedelta(hours=GAME_WINDOW_HOURS)
    values: dict[str, Any] = {}
    prov: dict[str, str] = {}
    for field, layer, how, convert, nd in _LAYERS:
        v, missing = window_stat(props.get(layer), w0, w1, how, convert)
        if v is None:
            values[field], prov[field] = None, missing or PROV_HORIZON
        else:
            values[field] = int(round(v)) if nd == 0 else round(v, nd)
            prov[field] = PROV_FORECAST
    cond, missing = window_conditions(props.get("weather"), w0, w1)
    values["conditions"], prov["conditions"] = cond, (missing or PROV_FORECAST)
    return values, prov


# --------------------------------------------------------------------------
# NWS lookups
# --------------------------------------------------------------------------

_POINTS_FILE = CACHE_DIR / "nws_points.json"


def _read_points() -> dict:
    try:
        return json.loads(_POINTS_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def grid_path(stadium_id: str) -> str | None:
    """NWS gridpoint path for a venue ("/gridpoints/CLE/83,65").

    The point -> grid answer is geography, so it is cached on disk for a
    month. The entry is keyed on the coordinates too: if VENUES ever moves a
    stadium, the stale grid is not reused.
    """
    venue = VENUES[stadium_id]
    point = f"{venue['lat']:.4f},{venue['lon']:.4f}"
    cache = _read_points()
    hit = cache.get(stadium_id)
    if hit and hit.get("point") == point and time.time() - hit.get("ts", 0) < NWS_POINTS_TTL:
        return hit["path"]
    data = nws_get(f"/points/{point}")
    props = (data or {}).get("properties") or {}
    if not props.get("gridId"):
        return None
    path = f"/gridpoints/{props['gridId']}/{props['gridX']},{props['gridY']}"
    cache[stadium_id] = {"point": point, "path": path, "ts": time.time()}
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _POINTS_FILE.write_text(json.dumps(cache, indent=0, sort_keys=True))
    except OSError:
        pass
    return path


def gridpoint_forecast(stadium_id: str) -> dict | None:
    """The gridpoint properties for a venue, cached in-process for an hour."""
    path = grid_path(stadium_id)
    if not path:
        return None
    data = nws_get(path, ttl=WEATHER_CACHE_TTL)
    return (data or {}).get("properties")


# --------------------------------------------------------------------------
# Schedule and per-game assembly
# --------------------------------------------------------------------------


def _num(value) -> float | None:
    if value in (None, "", "NA", "NULL", "None"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def week_games(season: str, week: int) -> list[dict]:
    """nflverse schedule rows for one season-week, every game type."""
    season_s, week_s = str(season), str(week)

    def keep(row: dict) -> bool:
        return row.get("season") == season_s and row.get("week") == week_s

    return nflverse_csv("schedules", "games.csv", row_filter=keep, ttl=NFLVERSE_CACHE_TTL)


def _blank(prov: str) -> tuple[dict, dict]:
    return {f: None for f in FIELDS}, {f: prov for f in FIELDS}


def flags_for(values: dict) -> list[str]:
    flags = []
    if (values.get("wind_mph") or 0) >= WIND_FLAG_MPH:
        flags.append("wind_15plus")
    prob, amount = values.get("precip_prob_pct"), values.get("precip_mm")
    if prob is not None and prob >= PRECIP_FLAG_PROB and (amount is None or amount >= PRECIP_FLAG_MM):
        flags.append("precip_likely")
    return flags


def summarize(game: dict) -> str:
    """One readable line, so an answer can quote it without re-deriving it."""
    status = game["weather_status"]
    v = game
    if status in ("forecast", "recorded"):
        parts = []
        if v["temp_f"] is not None:
            parts.append(f"{v['temp_f']}°F")
        if v["wind_mph"] is not None:
            wind = f"wind {v['wind_mph']:.0f} mph"
            if v["gust_mph"] is not None:
                wind += f" (gusts {v['gust_mph']:.0f})"
            parts.append(wind)
        if v["precip_prob_pct"] is not None:
            p = f"{v['precip_prob_pct']}% chance of precipitation"
            if v["precip_mm"] is not None:
                p += f", {v['precip_mm']:.1f} mm expected"
            else:
                p += " (amount not forecast yet)"
            parts.append(p)
        if v["snow_mm"]:
            parts.append(f"{v['snow_mm']:.0f} mm snow")
        if v["conditions"]:
            parts.append("; ".join(v["conditions"]))
        lead = "Forecast over the game window: " if status == "forecast" else "Recorded at kickoff: "
        return lead + (", ".join(parts) if parts else "no values")
    return {
        "indoor": f"Indoor ({game['roof']}): weather does not reach the field.",
        "roof_unknown": "Retractable roof; open or closed is decided on game day. "
                        "Teams usually close it in bad weather.",
        "neutral_site": "Neutral-site game. The schedule's stadium fields are unreliable for "
                        "these (often the home team's own stadium), so no venue or forecast "
                        "is given.",
        "unknown_venue": "Stadium not in the venue table; no forecast attempted.",
        "no_kickoff_time": "No kickoff time in the schedule yet.",
        "beyond_forecast_horizon": "Kickoff is beyond the NWS forecast (about seven days).",
        "forecast_window_passed": "The game window is already behind the latest forecast.",
        "incomplete_forecast": "The NWS forecast has gaps inside the game window.",
        "forecast_unavailable": "The NWS forecast request failed; try again later.",
        "not_recorded": "Played, but the schedule data has no recorded conditions.",
    }.get(status, status)


def game_conditions(row: dict, now: datetime, fetch: Callable[[str], dict | None] = gridpoint_forecast) -> dict:
    """Everything about one schedule row's weather, gaps included."""
    location = row.get("location") or "Home"
    neutral = location == "Neutral"
    # A neutral-site row's stadium fields are not evidence of where the game
    # is (2025_10_ATL_IND, played in Berlin, says Lucas Oil Stadium, roof
    # closed), so they are withheld rather than displayed.
    stadium_id = "" if neutral else (row.get("stadium_id") or "")
    venue = VENUES.get(stadium_id)
    roof_rec = None if neutral else ((row.get("roof") or "").strip() or None)
    played = _num(row.get("home_score")) is not None
    kickoff = eastern_to_utc(row.get("gameday"), row.get("gametime"))

    if roof_rec:
        roof = roof_rec
    elif venue:
        roof = venue["roof"]
    else:
        roof = None

    out = {
        "game_id": row.get("game_id"),
        "away_team": row.get("away_team"),
        "home_team": row.get("home_team"),
        "kickoff_et": f"{row.get('gameday')} {row.get('gametime')}" if kickoff else None,
        "kickoff_utc": kickoff.strftime("%Y-%m-%dT%H:%MZ") if kickoff else None,
        # nflverse keeps old names (2026 rows still say "Reliant Stadium"),
        # so a known venue shows its current name.
        "stadium": None if neutral else ((venue or {}).get("name") or row.get("stadium") or None),
        "stadium_id": stadium_id or None,
        "location": location,
        "roof": roof,
        "played": played,
        "hours_to_kickoff": (round((kickoff - now).total_seconds() / 3600, 1)
                             if kickoff and not played else None),
        "exposed_to_weather": None,
        "forecast_issued_at": None,
    }

    def finish(status: str, values: dict, prov: dict) -> dict:
        out.update(values)
        out["provenance"] = prov
        out["weather_status"] = status
        out["flags"] = flags_for(values) if status in ("forecast", "recorded") else []
        out["summary"] = summarize(out)
        return out

    if neutral:
        return finish("neutral_site", *_blank(PROV_NEUTRAL))
    if roof in ("dome", "closed"):
        out["exposed_to_weather"] = False
        return finish("indoor", *_blank(PROV_INDOOR))
    if roof == "retractable":
        if played:
            return finish("not_recorded", *_blank(PROV_NOT_RECORDED))
        return finish("roof_unknown", *_blank(PROV_ROOF_UNKNOWN))
    if roof not in ("outdoors", "open"):
        return finish("unknown_venue", *_blank(PROV_UNKNOWN_VENUE))
    out["exposed_to_weather"] = True

    if played:
        values, prov = _blank(PROV_NOT_RECORDED)
        wind, temp = _num(row.get("wind")), _num(row.get("temp"))
        if wind is not None:
            values["wind_mph"], prov["wind_mph"] = wind, PROV_RECORD
        if temp is not None:
            values["temp_f"], prov["temp_f"] = int(round(temp)), PROV_RECORD
        status = "recorded" if (wind is not None or temp is not None) else "not_recorded"
        return finish(status, values, prov)

    if venue is None:
        return finish("unknown_venue", *_blank(PROV_UNKNOWN_VENUE))
    if kickoff is None:
        return finish("no_kickoff_time", *_blank(PROV_NO_KICKOFF))
    if kickoff - now > FORECAST_HORIZON:
        return finish("beyond_forecast_horizon", *_blank(PROV_HORIZON))
    try:
        props = fetch(stadium_id)
    except Exception:  # noqa: BLE001 - any NWS failure is the same gap
        props = None
    if not props:
        return finish("forecast_unavailable", *_blank(PROV_UNAVAILABLE))
    out["forecast_issued_at"] = props.get("updateTime")
    values, prov = forecast_window(props, kickoff)
    if all(values[f] is None for f in FIELDS):
        status = {PROV_PASSED: "forecast_window_passed", PROV_GAP: "incomplete_forecast",
                  PROV_UNIT: "forecast_unavailable"}.get(prov["wind_mph"], "beyond_forecast_horizon")
        return finish(status, values, prov)
    return finish("forecast", values, prov)


def _current(season: str | None, week: int | None) -> tuple[str, int]:
    """Fill in whichever of season and week was not given from Sleeper's NFL
    state. With both given, Sleeper is not called at all."""
    if season and week:
        return str(season), int(week)
    state = get_json(f"/state/{SPORT}", cache=True) or {}
    season = str(season or state.get("season") or state.get("league_season") or "")
    week = int(week or state.get("week") or 1)
    return season, week


def with_breaker(fetch: Callable[[str], dict | None]) -> Callable[[str], dict | None]:
    """After the first failed fetch, fail the rest at once.

    One request asks NWS about up to fourteen stadiums. If NWS is down or
    hanging, each would wait out its own timeout, so a single outage would
    stall start_sit_advice for minutes. With the breaker it costs one.
    """
    failed: list[str] = []

    def guarded(stadium_id: str) -> dict | None:
        if failed:
            raise RuntimeError(f"NWS already failed this request (at {failed[0]})")
        try:
            return fetch(stadium_id)
        except Exception:
            failed.append(stadium_id)
            raise

    return guarded


def week_weather(season: str | None = None, week: int | None = None, *,
                 teams: set[str] | None = None, now: datetime | None = None,
                 fetch: Callable[[str], dict | None] = gridpoint_forecast) -> list[dict]:
    """Per-game weather for a week, optionally only games involving `teams`
    (any common abbreviation: LAR and LA both work)."""
    season, week = _current(season, week)
    now = now or datetime.now(timezone.utc)
    fetch = with_breaker(fetch)
    wanted = {to_nflverse_team(t) for t in teams} if teams else None
    out = []
    for row in week_games(season, week):
        if wanted and not ({row.get("home_team"), row.get("away_team")} & wanted):
            continue
        out.append(game_conditions(row, now, fetch))
    out.sort(key=lambda g: (g["kickoff_utc"] or "", g["game_id"] or ""))
    return out


def game_weather(season: str | None = None, week: int | None = None,
                 team: str | None = None, *, now: datetime | None = None,
                 fetch: Callable[[str], dict | None] = gridpoint_forecast) -> dict:
    """The get_game_weather tool body."""
    season, week = _current(season, week)
    if not season:
        return {"error": "could not determine current season from NFL state"}
    now = now or datetime.now(timezone.utc)
    games = week_weather(season, week, teams={team} if team else None, now=now, fetch=fetch)
    if not games:
        if team:
            return {"season": season, "week": week, "team": to_nflverse_team(team), "games": [],
                    "note": f"{to_nflverse_team(team)} has no game in week {week} (bye, or not a team code)."}
        return {"error": "no schedule rows for this season and week", "season": season, "week": week,
                "hint": "nflverse games.csv may be unreachable, or the week is out of range."}

    counts: dict[str, int] = {}
    for g in games:
        counts[g["weather_status"]] = counts.get(g["weather_status"], 0) + 1
    flagged = [
        {"game_id": g["game_id"], "flags": g["flags"], "summary": g["summary"]}
        for g in games if g["flags"]
    ]
    return {
        "season": season,
        "week": week,
        "team": to_nflverse_team(team) if team else None,
        "generated_at": now.strftime("%Y-%m-%dT%H:%MZ"),
        "game_window_hours": GAME_WINDOW_HOURS,
        "games": games,
        "flagged": flagged,
        "counts": dict(sorted(counts.items())),
        "flag_thresholds": {
            "wind_15plus": f"wind_mph >= {WIND_FLAG_MPH:g}",
            "precip_likely": (f"precip_prob_pct >= {PRECIP_FLAG_PROB:g} and precip_mm >= {PRECIP_FLAG_MM:g}; "
                              f"precip_prob_pct >= {PRECIP_FLAG_PROB:g} alone while precip_mm is not forecast yet"),
        },
        "measured_effects": {
            flag: {pos: effect_note(flag, pos) for pos in ("QB", "RB", "WR", "TE", "K", "DEF")}
            for flag in WEATHER_EFFECTS
        },
        "sources": {"schedule": NFLVERSE_SOURCE, "forecast": NWS_SOURCE},
        "limitations": [
            "Reports conditions only. Nothing here changes a projection or a lineup.",
            "NWS covers US venues only; neutral-site and international games are skipped.",
            "Retractable roofs are unknown until game day.",
            "Played games carry kickoff wind and temperature from nflverse when recorded; "
            "nflverse has recorded none since week 4 of 2026.",
            "measured_effects come from rain and wind at kickoff in 2018-2025 games, "
            "scored PPR; a forecast is not a kickoff observation.",
        ],
    }
