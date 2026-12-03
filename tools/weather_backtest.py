"""
Weather backtest: did wind, rain, snow or temperature move fantasy points,
and do the projections start_sit_advice ranks on already account for it?

    python tools/weather_backtest.py
    python tools/weather_backtest.py --league 1312218810614300672
    python tools/weather_backtest.py --seasons 2017-2025 --out weather_backtest.json

Prints tables. Writes JSON only with --out. First run downloads about 330
weekly Sleeper files and nine nflverse play-by-play files (20 MB each); every
later run reads them from the cache.

WHAT IT MEASURES
----------------
Every fantasy-relevant player-game (top-N by projection at his position that
week, and actually played) gets three residuals:

    actual - projection        what the weather did that the projection missed
    actual - season baseline   what the weather did, full stop
    projection - baseline      how far the projection already moved for it

"actual" is the player's score under YOUR league's scoring_settings (stat x
setting, summed: checked against Sleeper's own matchup points, see
check_scoring). "projection" is exactly the number start_sit_advice ranks on:
the league's pts_ppr / pts_half_ppr / pts_std projection field.

The first residual decides whether start_sit_advice should mention weather.
If bad weather leaves no mark on (actual - projection), a note would repeat
what the projection already priced in, and an adjustment would count it
twice.

The baseline is the player's mean in his OTHER games that season (leave one
out), so a player is never compared with himself.

Each condition is compared with a reference group of calm, dry, outdoor
games, and judged by z-score against a standard error clustered by game. The
clustering matters: every player in one game shares the same weather, so
treating them as independent would overstate the evidence several times over.
For the same reason, the QB, WR and RB rows of one condition are not separate
evidence. They come from the same games.

Windy games bunch up late in the season, so the two headline conditions are
also estimated within season-week (week fixed effects): windy games against
calm games played the same weekend.

Nothing here grades or adjusts anything. It reports measurements and the
counts behind them.

SOURCES AND THEIR TRAPS
-----------------------
Sleeper (api.sleeper.com, undocumented) serves past weeks of stats and
projections, keyed by the same stat names as a league's scoring_settings. The
projections are Rotowire's, as Sleeper stored them; when the snapshot was
taken is undocumented, which is exactly what the projection - baseline column
tests. Two traps:

  * 2017 answers, but every projection row is an empty shell, so it is out.
  * 2018-2019 projection rows carry a LATER team label (DeSean Jackson's
    2018 week 1 projection says PHI; he played that game for TB). Games are
    joined on the stats row's team, which is the team he actually played for.

nflverse games.csv supplies roof, location, and a numeric kickoff wind and
temperature. Traps, all of which produce plausible output if ignored:

  * Neutral-site games carry the HOME team's stadium. 2025_01_KC_LAC was played
    in Sao Paulo and is listed as SoFi Stadium, dome. location == "Neutral" is
    the only reliable signal, so those games are dropped.
  * Some wind values are impossible (71 mph at Heinz Field, 2016). Anything
    over MAX_PLAUSIBLE_WIND is dropped and counted.
  * Coverage has holes: 96 of 271 games in 2022, none after week 4 of 2026.

nflverse play-by-play carries the gamebook weather line ("Rain Temp: 56° F,
Humidity: 83%, Wind: S 17 mph"). It is the only precipitation source and it
fills the 2022 wind gap. It describes kickoff, so a game where rain started in
the second quarter counts as dry.

The two wind sources disagree on about one game in five. Where they do, the
gamebook is usually the plausible one: on the Christmas Eve 2022 arctic-storm
games it reads 26 mph at Soldier Field where games.csv says 17, and games.csv
has zeros on games whose gamebook line reads 10-14 mph. So the gamebook comes
first and games.csv fills its gaps. --wind-source nflverse reverses that, to
show how much the choice matters (for the headline numbers: very little).

Every Sleeper team-week is matched to an nflverse game (Sleeper LAR is nflverse
LA; the Raiders are OAK through 2019) and the unmatched rows are counted. The
one expected case is the 2022 week 17 BUF at CIN game, suspended in the first
quarter: Sleeper kept its stats, nflverse does not list it. Anything else
unmatched means rows were dropped for a reason nobody looked at.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Same opt-in as server.py, for networks that TLS-inspect.
if os.environ.get("USE_OS_TRUSTSTORE"):
    import truststore

    truststore.inject_into_ssl()

from sleeper_core.config import CACHE_DIR, DEFAULT_LEAGUE_ID, STATS_CACHE_TTL  # noqa: E402
from sleeper_core.http import alt_get, get_json, nflverse_csv  # noqa: E402

POSITIONS = ("QB", "RB", "WR", "TE", "K", "DEF")

# Weekly top-N by projection: roughly every player a manager in a 12-team
# league would consider starting. Top-N rather than a points floor so the
# population means the same thing in PPR and standard leagues.
TOP_N = {"QB": 32, "RB": 60, "WR": 72, "TE": 24, "K": 20, "DEF": 20}

# 2018 onward. Sleeper answers for 2017 too, but every 2017 projection row is
# an empty shell (one adp_dd_ppr key, no projected stats), which would read as
# "projected zero" for every player rather than as missing.
DEFAULT_SEASONS = list(range(2018, 2026))

MAX_PLAUSIBLE_WIND = 40.0  # mph. Above this nflverse values are typos.
BASELINE_MIN_OTHER_GAMES = 4

BT_CACHE = CACHE_DIR / "weather_backtest"

# Sleeper -> nflverse team codes. The Raiders are season-dependent: nflverse
# files them as OAK through 2019 and LV from 2020.
_SLEEPER_TO_NFLVERSE = {"LAR": "LA", "JAC": "JAX", "WSH": "WAS"}


def nflverse_team(team: str | None, season: int) -> str:
    up = (team or "").strip().upper()
    up = _SLEEPER_TO_NFLVERSE.get(up, up)
    if up in ("LV", "OAK"):
        return "OAK" if season <= 2019 else "LV"
    return up


# --------------------------------------------------------------------------
# Sleeper weekly stats and projections
# --------------------------------------------------------------------------

_DROP_PREFIXES = ("pos_rank", "adp_", "pos_adp", "rank_")


def reduce_rows(raw, kind: str) -> list[dict]:
    """Keep what scoring needs. Drops player metadata, which is 90% of the bytes."""
    out = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        pos = (r.get("player") or {}).get("position")
        if pos not in POSITIONS:
            continue
        stats = r.get("stats") or {}
        if kind == "projections":
            if not any(stats.get(k) for k in ("pts_ppr", "pts_half_ppr", "pts_std")):
                continue
        elif not (stats.get("gp") or stats.get("off_snp")):
            # Active but never on the field is not a game played.
            continue
        out.append({
            "id": str(r.get("player_id")),
            "pos": pos,
            "team": r.get("team"),
            "opp": r.get("opponent"),
            "stats": {
                k: v for k, v in stats.items()
                if isinstance(v, (int, float)) and not k.startswith(_DROP_PREFIXES)
            },
        })
    return out


def sleeper_week(kind: str, season: int, week: int) -> list[dict] | None:
    """One week of stats or projections. A completed week never changes, so
    the cache never expires. An empty response is NOT cached: caching a
    transient failure forever would silently delete a week from every run.
    """
    BT_CACHE.mkdir(parents=True, exist_ok=True)
    path = BT_CACHE / f"{kind}_{season}_wk{week:02d}.json.gz"
    if path.exists():
        return json.loads(gzip.decompress(path.read_bytes()))
    params = [("season_type", "regular")] + [("position[]", p) for p in POSITIONS]
    try:
        raw = alt_get(f"/{kind}/nfl/{season}/{week}", params=params)
    except Exception:
        return None
    rows = reduce_rows(raw, kind)
    time.sleep(0.25)  # undocumented host, no published limits: be polite
    if not rows:
        return None
    path.write_bytes(gzip.compress(json.dumps(rows).encode("utf-8")))
    return rows


def league_points(stats: dict, scoring: dict) -> float:
    """Points exactly as the league scores them: stat x setting, summed."""
    return sum(float(v) * float(scoring[k]) for k, v in stats.items() if k in scoring)


# --------------------------------------------------------------------------
# nflverse schedule and gamebook weather
# --------------------------------------------------------------------------


def _num(value) -> float | None:
    if value in (None, "", "NA", "NULL", "None"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_games(seasons: list[int]) -> list[dict]:
    wanted = {str(s) for s in seasons}

    def keep(row: dict) -> bool:
        return row.get("game_type") == "REG" and row.get("season") in wanted

    return nflverse_csv("schedules", "games.csv", row_filter=keep, ttl=STATS_CACHE_TTL)


def load_gamebook_weather(season: int) -> dict[str, str]:
    """game_id -> the gamebook weather line, from the first play of each game.

    Play-by-play repeats the line on every play, so one row per game is enough,
    and keeping one row per game is what stops 50,000 rows x 370 columns from
    being built in memory.
    """
    seen: set[str] = set()

    def keep(row: dict) -> bool:
        gid = row.get("game_id")
        if not gid or gid in seen:
            return False
        seen.add(gid)
        return True

    rows = nflverse_csv("pbp", f"play_by_play_{season}.csv", row_filter=keep, ttl=STATS_CACHE_TTL)
    out = {}
    for row in rows:
        text = (row.get("weather") or "").strip()
        if text and text not in ("NA", "NULL"):
            out[row["game_id"]] = text
    return out


# The gamebook line is free text typed by a stadium official, so it arrives as
# "Rain Temp: 56° F", "Cloudy, light rain", "30% chance of rain", "N/A
# (Indoors)" and a few hundred other spellings. Forecast language ("chance",
# "likely", "possible", a percentage) says what someone expected, not what was
# falling, so it classifies as unknown rather than as rain.
_PRECIP_RAIN = re.compile(r"\b(rain\w*|showers?|drizzle|thunder\w*|storms?)\b")
_PRECIP_SNOW = re.compile(r"\b(snow\w*|flurr\w*|sleet|wintry)\b")
_FORECAST_WORDS = re.compile(r"chance|likely|possible|\d+\s*%|change of rain")
_DRY_WORDS = re.compile(
    r"\b(sunny|sun|clear|cloudy|coudy|clouidy|clouds|fair|overcast|hazy|haze|"
    r"fog|foggy|dry|cold|cool|warm|mild|breezy|windy)\b"
)
_INDOOR_WORDS = re.compile(r"controlled climate|indoor|n/a")
_TEMP_RE = re.compile(r"\btemp\w*:?\s*(-?\d+(?:\.\d+)?)", re.I)
# The colon is required. Condition text mentions wind too ("Rain and Wind
# Temp: 38° F, ... Wind: NNW 16 mph"), and without the colon the first match
# is "and Wind Temp: 38", which reads the temperature as a 38 mph wind.
_WIND_RE = re.compile(r"\bwinds?\s*:([^,;]*)", re.I)
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)(?:\s*(?:-|to)\s*(\d+(?:\.\d+)?))?")


def precip_class(text: str | None) -> str:
    """rain | snow | dry | unknown, from the condition words of a gamebook line.

    Only the part before "Temp:" is the condition. Snow wins over rain, since
    a mixed line ("rain and snow") is a winter game.
    """
    if not isinstance(text, str) or not text:
        return "unknown"
    cond = re.split(r"\btemp", text, maxsplit=1, flags=re.I)[0].lower()
    if _FORECAST_WORDS.search(cond):
        return "unknown"
    if _PRECIP_SNOW.search(cond):
        return "snow"
    if _PRECIP_RAIN.search(cond):
        return "rain"
    if _INDOOR_WORDS.search(cond):
        return "unknown"
    if _DRY_WORDS.search(cond):
        return "dry"
    return "unknown"


def text_wind(text: str | None) -> float | None:
    """Wind speed from a gamebook line. "Calm" is 0; a range is its midpoint;
    "Wind: mph" with no number (179 games) is None, not 0."""
    if not isinstance(text, str) or not text:
        return None
    m = _WIND_RE.search(text)
    if not m:
        return None
    frag = m.group(1)
    if re.search(r"\bcalm\b", frag, re.I):
        return 0.0
    n = _NUM_RE.search(frag)
    if not n:
        return None
    lo = float(n.group(1))
    return (lo + float(n.group(2))) / 2 if n.group(2) else lo


def text_temp(text: str | None) -> float | None:
    if not isinstance(text, str) or not text:
        return None
    m = _TEMP_RE.search(text)
    return float(m.group(1)) if m else None


# --------------------------------------------------------------------------
# Scoring check: league_points() against Sleeper's own matchup points
# --------------------------------------------------------------------------


def check_scoring(league_id: str, scoring: dict, max_weeks: int = 3) -> dict:
    """Score a few completed weeks of the league's own season and compare with
    the per-player points Sleeper reports on its matchups. Any mismatch means
    every number below is in the wrong units.
    """
    league = get_json(f"/league/{league_id}", cache=True) or {}
    state = get_json("/state/nfl", cache=True) or {}
    season = str(league.get("season") or "")
    if not season:
        return {"verified": False, "reason": "league has no season"}
    last = int(state.get("week") or 1) - 1 if season == str(state.get("season")) else 17
    weeks = [w for w in range(last, 0, -1)][:max_weeks]
    params = [("season_type", "regular")] + [("position[]", p) for p in POSITIONS]
    compared = mismatched = 0
    examples = []
    for wk in weeks:
        matchups = get_json(f"/league/{league_id}/matchups/{wk}") or []
        raw = alt_get(f"/stats/nfl/{season}/{wk}", params=params) or []
        stats = {str(r.get("player_id")): r.get("stats") or {} for r in raw if isinstance(r, dict)}
        for m in matchups:
            for pid, pts in (m.get("players_points") or {}).items():
                if pid not in stats:
                    continue
                compared += 1
                mine = league_points(stats[pid], scoring)
                if abs(mine - float(pts or 0)) > 0.011:
                    mismatched += 1
                    if len(examples) < 5:
                        examples.append({"week": wk, "player_id": pid,
                                         "computed": round(mine, 2), "sleeper": pts})
    return {
        "verified": compared > 0 and mismatched == 0,
        "season": season,
        "weeks": weeks,
        "compared": compared,
        "mismatched": mismatched,
        "examples": examples,
    }


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------


def game_conditions(games: list[dict], gamebook: dict[str, str], wind_source: str) -> tuple[dict, Counter]:
    """game_id -> roof, location and kickoff conditions, plus coverage counts."""
    out: dict[str, dict] = {}
    q: Counter = Counter()
    for g in games:
        gid = g["game_id"]
        text = gamebook.get(gid)
        w_book, w_csv = text_wind(text), _num(g.get("wind"))
        t_book, t_csv = text_temp(text), _num(g.get("temp"))
        if wind_source == "nflverse":
            wind = w_csv if w_csv is not None else w_book
            temp = t_csv if t_csv is not None else t_book
        else:
            wind = w_book if w_book is not None else w_csv
            temp = t_book if t_book is not None else t_csv
        location = g.get("location") or ""
        roof = g.get("roof") or ""
        outdoor = location == "Home" and roof in ("outdoors", "open")
        indoor = location == "Home" and roof in ("dome", "closed")
        q["games"] += 1
        if location == "Neutral":
            q["neutral_site_dropped"] += 1
        if wind is not None and wind > MAX_PLAUSIBLE_WIND:
            q["implausible_wind_dropped"] += 1
            wind = None
        if outdoor:
            q["outdoor_games"] += 1
            if w_book is not None and w_csv is not None and abs(w_book - w_csv) > 5:
                q["outdoor_wind_sources_disagree_gt5mph"] += 1
            if wind is None:
                q["outdoor_wind_missing"] += 1
            elif (w_book if wind_source != "nflverse" else w_csv) is None:
                q["outdoor_wind_from_fallback_source"] += 1
            q[f"outdoor_precip_{precip_class(text)}"] += 1
        elif indoor:
            q["indoor_games"] += 1
        out[gid] = {
            "outdoor": outdoor,
            "indoor": indoor,
            "wind": wind,
            "temp": temp,
            "precip": precip_class(text),
        }
    return out, q


def season_weeks(games: list[dict]) -> dict[int, int]:
    last: dict[int, int] = {}
    for g in games:
        s, w = int(g["season"]), int(g["week"])
        last[s] = max(last.get(s, 0), w)
    return last


def player_games(seasons: list[int], games: list[dict], conditions: dict,
                 scoring: dict, field: str) -> tuple[list[dict], Counter]:
    """One row per fantasy-relevant player-game, with all three residuals."""
    from sleeper_core.projections import proj_points

    q: Counter = Counter()
    game_of = {}
    for g in games:
        for side in ("home_team", "away_team"):
            game_of[(int(g["season"]), int(g["week"]), g[side])] = g["game_id"]

    last_week = season_weeks(games)
    actual: dict[tuple, dict] = {}
    by_player_season: dict[tuple, list[float]] = defaultdict(list)
    projected: dict[tuple, list[tuple]] = defaultdict(list)

    for season in seasons:
        for week in range(1, last_week.get(season, 0) + 1):
            stats = sleeper_week("stats", season, week)
            proj = sleeper_week("projections", season, week)
            if stats is None or proj is None:
                q["weeks_missing"] += 1
                continue
            q["weeks"] += 1
            for r in stats:
                gid = game_of.get((season, week, nflverse_team(r["team"], season)))
                if gid is None:
                    q[f"unmatched_stat_rows:{season}_wk{week:02d}_{r['team']}"] += 1
                    continue
                pts = league_points(r["stats"], scoring)
                actual[(season, week, r["id"])] = {"pts": pts, "game_id": gid}
                by_player_season[(season, r["id"])].append(pts)
            for r in proj:
                value = proj_points(r["id"], {r["id"]: r["stats"]}, field)
                if value > 0:
                    projected[(season, week, r["pos"])].append((value, r["id"]))

    rows = []
    for (season, week, pos), cands in projected.items():
        cands.sort(key=lambda t: -t[0])  # stable: ties keep file order
        for value, pid in cands[:TOP_N[pos]]:
            q["top_n"] += 1
            a = actual.get((season, week, pid))
            if a is None:
                q["top_n_did_not_play"] += 1
                continue
            mine = by_player_season[(season, pid)]
            others = len(mine) - 1
            baseline = (sum(mine) - a["pts"]) / others if others >= BASELINE_MIN_OTHER_GAMES else None
            cond = conditions.get(a["game_id"])
            if cond is None:
                q["no_game_conditions"] += 1
                continue
            rows.append({
                "season": season, "week": week, "pos": pos, "id": pid,
                "game_id": a["game_id"], "actual": a["pts"], "proj": value,
                "r_proj": a["pts"] - value,
                "r_raw": None if baseline is None else a["pts"] - baseline,
                "r_priced": None if baseline is None else value - baseline,
                **cond,
            })
    q["player_games"] = len(rows)
    return rows, q


# --------------------------------------------------------------------------
# Statistics
# --------------------------------------------------------------------------


def clustered_mean(values: list[float], clusters: list[str]) -> tuple | None:
    """Mean and its standard error, clustered: (mean, se, n, n_clusters)."""
    n = len(values)
    if n < 2:
        return None
    m = sum(values) / n
    by: dict[str, float] = defaultdict(float)
    for v, c in zip(values, clusters):
        by[c] += v - m
    g = len(by)
    if g < 2:
        return None
    se = math.sqrt(g / (g - 1) * sum(x * x for x in by.values())) / n
    return m, se, n, g


def compare(rows: list[dict], in_bucket, in_ref, col: str) -> dict | None:
    """Mean residual in a bucket minus the reference, with a z-score."""
    def pick(pred):
        sel = [(r[col], r["game_id"]) for r in rows if pred(r) and r[col] is not None]
        return clustered_mean([v for v, _ in sel], [c for _, c in sel])

    b, ref = pick(in_bucket), pick(in_ref)
    if b is None or ref is None:
        return None
    effect = b[0] - ref[0]
    se = math.sqrt(b[1] ** 2 + ref[1] ** 2)
    return {"effect": round(effect, 2), "se": round(se, 2),
            "z": round(effect / se, 1) if se else None, "n": b[2], "games": b[3]}


def within_week_effect(rows: list[dict], in_bucket, in_ref) -> dict | None:
    """Bucket vs reference using only comparisons inside the same season-week
    (OLS on a 0/1 flag with season-week fixed effects, SE clustered by game).
    """
    sel = [r for r in rows if in_bucket(r) or in_ref(r)]
    if not sel:
        return None
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in sel:
        groups[(r["season"], r["week"])].append(r)
    xd, yd, gid = [], [], []
    for members in groups.values():
        flags = [1.0 if in_bucket(r) else 0.0 for r in members]
        mx = sum(flags) / len(flags)
        my = sum(r["r_proj"] for r in members) / len(members)
        for r, f in zip(members, flags):
            xd.append(f - mx)
            yd.append(r["r_proj"] - my)
            gid.append(r["game_id"])
    sxx = sum(x * x for x in xd)
    if sxx == 0:
        return None
    beta = sum(x * y for x, y in zip(xd, yd)) / sxx
    by: dict[str, float] = defaultdict(float)
    for x, y, c in zip(xd, yd, gid):
        by[c] += x * (y - beta * x)
    g = len(by)
    se = math.sqrt(g / (g - 1) * sum(v * v for v in by.values())) / sxx if g > 1 else 0.0
    return {"effect": round(beta, 2), "se": round(se, 2), "z": round(beta / se, 1) if se else None}


# --------------------------------------------------------------------------
# Condition tables
# --------------------------------------------------------------------------


def _dry_or_unknown(r):
    return r["precip"] in ("dry", "unknown")


def _w(lo, hi=None):
    return lambda r: r["wind"] is not None and r["wind"] >= lo and (hi is None or r["wind"] < hi)


def _t(lo=None, hi=None):
    return lambda r: (r["temp"] is not None and (lo is None or r["temp"] >= lo)
                      and (hi is None or r["temp"] < hi))


def _calm_dry(r):
    return r["outdoor"] and r["precip"] == "dry" and r["wind"] is not None and r["wind"] < 15


# (table, what it holds fixed, reference label, [(label, predicate)])
TABLES = [
    ("wind", "outdoor games without rain or snow at kickoff", "0-9 mph", [
        ("0-9 mph", lambda r: r["outdoor"] and _dry_or_unknown(r) and _w(0, 10)(r)),
        ("10-14 mph", lambda r: r["outdoor"] and _dry_or_unknown(r) and _w(10, 15)(r)),
        ("15-19 mph", lambda r: r["outdoor"] and _dry_or_unknown(r) and _w(15, 20)(r)),
        ("20+ mph", lambda r: r["outdoor"] and _dry_or_unknown(r) and _w(20)(r)),
        ("15+ mph", lambda r: r["outdoor"] and _dry_or_unknown(r) and _w(15)(r)),
    ]),
    ("precipitation", "outdoor games, wind under 15 mph", "dry", [
        ("dry", lambda r: r["outdoor"] and r["precip"] == "dry" and _w(0, 15)(r)),
        ("rain", lambda r: r["outdoor"] and r["precip"] == "rain" and _w(0, 15)(r)),
        ("snow", lambda r: r["outdoor"] and r["precip"] == "snow" and _w(0, 15)(r)),
    ]),
    ("temperature", "outdoor, dry, wind under 15 mph", "50-79F", [
        ("32F or colder", lambda r: _calm_dry(r) and _t(None, 32.5)(r)),
        ("33-49F", lambda r: _calm_dry(r) and _t(32.5, 50)(r)),
        ("50-79F", lambda r: _calm_dry(r) and _t(50, 80)(r)),
        ("80F+", lambda r: _calm_dry(r) and _t(80)(r)),
    ]),
    ("roof", "outdoor reference is dry with wind under 10 mph", "outdoor calm", [
        ("outdoor calm", lambda r: r["outdoor"] and r["precip"] == "dry" and _w(0, 10)(r)),
        ("indoor", lambda r: r["indoor"]),
    ]),
]

# The two conditions start_sit_advice would act on, re-estimated within week.
HEADLINES = {
    "wind_15plus": (
        lambda r: r["outdoor"] and _dry_or_unknown(r) and _w(15)(r),
        lambda r: r["outdoor"] and _dry_or_unknown(r) and _w(0, 10)(r),
    ),
    "rain": (
        lambda r: r["outdoor"] and r["precip"] == "rain" and _w(0, 15)(r),
        lambda r: r["outdoor"] and r["precip"] == "dry" and _w(0, 15)(r),
    ),
}

RESIDUALS = (("vs_projection", "r_proj"), ("vs_baseline", "r_raw"), ("priced_in", "r_priced"))


def build_tables(rows: list[dict], positions: tuple[str, ...]) -> dict:
    out = {}
    for name, held, ref_label, buckets in TABLES:
        ref = dict(buckets)[ref_label]
        table = []
        for pos in positions:
            prow = [r for r in rows if r["pos"] == pos]
            for label, pred in buckets:
                entry = {"position": pos, "bucket": label}
                if label == ref_label:
                    base = [(r["r_proj"], r["game_id"]) for r in prow if pred(r)]
                    stat = clustered_mean([v for v, _ in base], [c for _, c in base])
                    entry.update({"reference": True,
                                  "n": stat[2] if stat else len(base),
                                  "games": stat[3] if stat else 0})
                else:
                    for key, col in RESIDUALS:
                        entry[key] = compare(prow, pred, ref, col)
                    first = entry["vs_projection"] or {}
                    entry["n"], entry["games"] = first.get("n", 0), first.get("games", 0)
                table.append(entry)
        out[name] = {"holds_fixed": held, "reference": ref_label, "rows": table}
    return out


def build_headlines(rows: list[dict], positions: tuple[str, ...]) -> dict:
    out = {}
    for name, (bucket, ref) in HEADLINES.items():
        out[name] = {}
        for pos in positions:
            prow = [r for r in rows if r["pos"] == pos]
            out[name][pos] = {
                "pooled": compare(prow, bucket, ref, "r_proj"),
                "within_week": within_week_effect(prow, bucket, ref),
            }
    return out


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _fmt(cell: dict | None) -> str:
    if not cell:
        return "      n/a      "
    z = cell.get("z")
    return f"{cell['effect']:+6.2f} (z {z:+4.1f})" if z is not None else f"{cell['effect']:+6.2f}"


def print_report(result: dict) -> None:
    meta = result["meta"]
    print(f"Weather backtest  league={meta['league_id']}  seasons={meta['seasons'][0]}-"
          f"{meta['seasons'][-1]}  projection field={meta['projection_field']}  "
          f"wind source={meta['wind_source']}")
    sc = result["scoring_check"]
    print(f"Scoring check: {sc.get('compared', 0)} player-weeks vs Sleeper matchup points, "
          f"{sc.get('mismatched', 0)} mismatched (weeks {sc.get('weeks')})")
    print("Data:", ", ".join(f"{k}={v}" for k, v in sorted(result["data_quality"].items())))
    print("\nEffect vs reference, in league points per player-game. z uses SE clustered by game.")
    print("  vs_projection  actual - projection    (what a weather note would add)")
    print("  vs_baseline    actual - season mean   (what the weather did)")
    print("  priced_in      projection - season mean (what the projection already moved)")
    for name, table in result["tables"].items():
        print(f"\n== {name.upper()}: {table['holds_fixed']}; reference {table['reference']}")
        print(f"   {'pos':4}{'bucket':15}{'n':>6}{'games':>7}   {'vs_projection':17}  "
              f"{'vs_baseline':17}  {'priced_in':17}")
        for row in table["rows"]:
            head = f"   {row['position']:4}{row['bucket']:15}{row['n']:>6}{row['games']:>7}   "
            if row.get("reference"):
                print(head + "(reference)")
            else:
                print(head + "  ".join(_fmt(row[k]) for k, _ in RESIDUALS))
    print("\n== HEADLINES: actual - projection, pooled vs within the same season-week")
    for name, per_pos in result["headlines"].items():
        cells = "  ".join(f"{pos} {_fmt(v['pooled'])} / {_fmt(v['within_week'])}"
                          for pos, v in per_pos.items())
        print(f"   {name:12} {cells}")


def parse_seasons(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if "-" in part:
            lo, hi = part.split("-", 1)
            out.extend(range(int(lo), int(hi) + 1))
        elif part:
            out.append(int(part))
    return sorted(set(out))


def run(league_id: str, seasons: list[int], wind_source: str = "gamebook",
        positions: tuple[str, ...] = POSITIONS) -> dict:
    from sleeper_core.projections import scoring_field

    league = get_json(f"/league/{league_id}", cache=True) or {}
    scoring = league.get("scoring_settings") or {}
    if not scoring:
        raise SystemExit(f"league {league_id} has no scoring_settings")
    field, label = scoring_field(league_id)

    games = load_games(seasons)
    if not games:
        raise SystemExit("nflverse games.csv unavailable: no network, or GitHub is blocked")
    gamebook: dict[str, str] = {}
    for season in seasons:
        gamebook.update(load_gamebook_weather(season))
    conditions, quality = game_conditions(games, gamebook, wind_source)
    rows, assembly = player_games(seasons, games, conditions, scoring, field)
    quality.update(assembly)
    unmatched = {k: v for k, v in quality.items() if k.startswith("unmatched_stat_rows:")}
    for k in unmatched:
        del quality[k]

    return {
        "meta": {
            "league_id": league_id,
            "league_name": league.get("name"),
            "seasons": seasons,
            "projection_field": field,
            "scoring_label": label,
            "wind_source": wind_source,
            "top_n": TOP_N,
            "max_plausible_wind_mph": MAX_PLAUSIBLE_WIND,
            "sources": [
                "api.sleeper.com stats and projections (UNDOCUMENTED; projections by Rotowire)",
                "nflverse games.csv and play-by-play gamebook weather (MIT licensed)",
            ],
        },
        "scoring_check": check_scoring(league_id, scoring),
        "data_quality": dict(quality),
        "unmatched_stat_rows": unmatched,
        "tables": build_tables(rows, positions),
        "headlines": build_headlines(rows, positions),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--league", default=DEFAULT_LEAGUE_ID)
    ap.add_argument("--seasons", default=f"{DEFAULT_SEASONS[0]}-{DEFAULT_SEASONS[-1]}")
    ap.add_argument("--wind-source", choices=("gamebook", "nflverse"), default="gamebook")
    ap.add_argument("--out", help="also write the full result as JSON")
    args = ap.parse_args(argv)

    result = run(args.league, parse_seasons(args.seasons), args.wind_source)
    print_report(result)
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"\nWrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
