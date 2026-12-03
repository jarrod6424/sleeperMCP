"""Unit tests for tools/weather_backtest.py: parsing, joins and statistics.

No network. The live run is `python tools/weather_backtest.py`.
"""

from __future__ import annotations

import gzip
import json
import math

import pytest

import weather_backtest as wb


# --------------------------------------------------------------------------
# Gamebook text
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, wind",
    [
        ("Cloudy Temp: 47° F, Humidity: 71%, Wind: SW 8 mph", 8.0),
        # Regression: condition text mentions wind before the labelled field.
        # Without the colon requirement this parsed as a 38 mph wind.
        ("Rain and Wind Temp: 38° F, Humidity: 90%, Wind: NNW 16 mph", 16.0),
        ("Cloudy with showers and wind Temp: 54° F, Wind: WSW 23 mph", 23.0),
        ("Temp: 66° F, Humidity: 79%, Wind: mph", None),  # blank, not calm
        ("Sunny Temp: 50° F, Wind: Calm mph", 0.0),
        ("Cloudy Temp: 47° F, Wind: 10-15 mph", 12.5),
        ("Rain Chance 40% Temp: 97° F, Wind: West 15 gusts up to 25 mph", 15.0),
        ("Temp: 89° F, Wind: North 12mph mph", 12.0),
        ("Controlled Climate", None),
        (None, None),
        (float("nan"), None),  # pandas hands NaN through; must not raise
    ],
)
def test_text_wind(text, wind):
    assert wb.text_wind(text) == wind


@pytest.mark.parametrize(
    "text, cls",
    [
        ("Rain Temp: 56° F, Humidity: 83%, Wind: S 17 mph", "rain"),
        ("Cloudy, light rain Temp: 45° F", "rain"),
        ("Light Snow Temp: 33° F, Wind: NW 10 mph", "snow"),
        ("Rain and snow Temp: 33° F", "snow"),  # mixed counts as winter
        ("Sunny Temp: 72° F, Wind: SE 5 mph", "dry"),
        ("Partly Cloudy Temp: 65° F", "dry"),
        # Forecast language is what someone expected, not what was falling.
        ("30% chance of rain Temp: 60° F", "unknown"),
        ("Cloudy, chance of rain Temp: 50° F", "unknown"),
        ("Rain likely Temp: 50° F", "unknown"),
        ("N/A (Indoors) Temp: 70° F", "unknown"),
        ("Temp: 83° F, Humidity: 64%, Wind: SE 11 mph", "unknown"),  # no condition
        # "rain" after Temp: is not the condition (it is humidity/wind text).
        ("Sunny Temp: 60° F, Wind: rain-free 5 mph", "dry"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_precip_class(text, cls):
    assert wb.precip_class(text) == cls


def test_text_temp():
    assert wb.text_temp("Clear Temp: -2° F, Wind: N 5 mph") == -2.0
    assert wb.text_temp("Temp: ° F, Wind: mph") is None
    assert wb.text_temp(None) is None


# --------------------------------------------------------------------------
# Joins and scoring
# --------------------------------------------------------------------------


def test_nflverse_team_codes_are_season_aware():
    assert wb.nflverse_team("LAR", 2024) == "LA"
    assert wb.nflverse_team("LV", 2019) == "OAK"
    assert wb.nflverse_team("OAK", 2018) == "OAK"
    assert wb.nflverse_team("OAK", 2020) == "LV"
    assert wb.nflverse_team("KC", 2020) == "KC"


def test_league_points_only_counts_scored_keys():
    scoring = {"pass_yd": 0.04, "pass_td": 4.0, "pass_int": -1.0}
    stats = {"pass_yd": 250, "pass_td": 2, "pass_int": 1, "pass_att": 35}
    assert wb.league_points(stats, scoring) == pytest.approx(10 + 8 - 1)


def test_reduce_rows_drops_empty_projections_and_non_players():
    raw = [
        {"player_id": "1", "team": "KC", "opponent": "BUF",
         "player": {"position": "QB"}, "stats": {"pts_ppr": 20.1, "pass_yd": 250, "adp_dd_ppr": 3}},
        # 2017-style shell: rows exist, no projected stats. Must not survive
        # as "projected zero".
        {"player_id": "2", "team": "KC", "player": {"position": "WR"},
         "stats": {"adp_dd_ppr": 1000}},
        {"player_id": "3", "team": "KC", "player": {"position": "LB"},
         "stats": {"pts_ppr": 3.0}},
    ]
    rows = wb.reduce_rows(raw, "projections")
    assert [r["id"] for r in rows] == ["1"]
    assert "adp_dd_ppr" not in rows[0]["stats"]

    stats_raw = [
        {"player_id": "1", "team": "KC", "player": {"position": "QB"},
         "stats": {"gp": 1, "pass_yd": 300}},
        # Active but never on the field.
        {"player_id": "4", "team": "KC", "player": {"position": "RB"},
         "stats": {"gms_active": 1}},
    ]
    assert [r["id"] for r in wb.reduce_rows(stats_raw, "stats")] == ["1"]


def test_sleeper_week_does_not_cache_an_empty_response(tmp_path, monkeypatch):
    monkeypatch.setattr(wb, "BT_CACHE", tmp_path)
    monkeypatch.setattr(wb.time, "sleep", lambda s: None)
    monkeypatch.setattr(wb, "alt_get", lambda path, params=None: [])
    assert wb.sleeper_week("stats", 2020, 1) is None
    assert list(tmp_path.iterdir()) == []

    good = [{"player_id": "1", "team": "KC", "player": {"position": "QB"},
             "stats": {"gp": 1, "pass_yd": 300}}]
    monkeypatch.setattr(wb, "alt_get", lambda path, params=None: good)
    rows = wb.sleeper_week("stats", 2020, 1)
    assert rows and rows[0]["id"] == "1"
    cached = json.loads(gzip.decompress((tmp_path / "stats_2020_wk01.json.gz").read_bytes()))
    assert cached == rows


def test_game_conditions_drops_neutral_and_implausible_and_prefers_gamebook():
    games = [
        {"game_id": "A", "location": "Home", "roof": "outdoors", "wind": "0", "temp": "40"},
        {"game_id": "B", "location": "Neutral", "roof": "dome", "wind": "", "temp": ""},
        {"game_id": "C", "location": "Home", "roof": "outdoors", "wind": "71", "temp": "43"},
        {"game_id": "D", "location": "Home", "roof": "dome", "wind": "", "temp": ""},
    ]
    gamebook = {"A": "Sunny Temp: 41° F, Wind: W 14 mph"}
    cond, q = wb.game_conditions(games, gamebook, "gamebook")
    assert cond["A"]["wind"] == 14.0 and cond["A"]["outdoor"]
    assert cond["B"]["outdoor"] is False and cond["B"]["indoor"] is False
    assert cond["C"]["wind"] is None
    assert cond["D"]["indoor"] is True
    assert q["neutral_site_dropped"] == 1
    assert q["implausible_wind_dropped"] == 1
    assert q["outdoor_wind_sources_disagree_gt5mph"] == 1

    cond_n, _ = wb.game_conditions(games, gamebook, "nflverse")
    assert cond_n["A"]["wind"] == 0.0


# --------------------------------------------------------------------------
# Statistics
# --------------------------------------------------------------------------


def test_clustered_mean_counts_a_cluster_once():
    # Two games, each with two identical players: the effective sample is two
    # games, not four players, so the SE must be the two-cluster SE.
    m, se, n, g = wb.clustered_mean([1.0, 1.0, 3.0, 3.0], ["g1", "g1", "g2", "g2"])
    assert (m, n, g) == (2.0, 4, 2)
    # sum of deviations per cluster: -2, +2 -> sqrt(2/1 * 8) / 4 = 1.0
    assert se == pytest.approx(1.0)
    assert wb.clustered_mean([1.0], ["g1"]) is None
    assert wb.clustered_mean([1.0, 2.0], ["g1", "g1"]) is None


def test_within_week_effect_removes_week_level_shifts():
    # Every week shifts all residuals by its own constant; the flagged games
    # are 2 points worse inside each week. Pooled means are confounded by the
    # week shift, the fixed-effects estimate is not.
    rows = []
    for week, shift in ((1, 0.0), (2, -5.0), (3, 4.0)):
        for g in range(6):
            flagged = g < 2 if week != 2 else g < 4  # flags bunch in week 2
            noise = (-0.5, 0.5)[g % 2]
            rows.append({
                "season": 2020, "week": week, "game_id": f"{week}-{g}",
                "flag": flagged, "r_proj": shift - 2.0 * flagged + noise,
            })
    est = wb.within_week_effect(rows, lambda r: r["flag"], lambda r: not r["flag"])
    assert est["effect"] == pytest.approx(-2.0, abs=0.01)
    pooled = wb.compare(rows, lambda r: r["flag"], lambda r: not r["flag"], "r_proj")
    assert pooled["effect"] < -3  # confounded by week 2's shift


def test_compare_reports_none_when_a_side_is_empty():
    rows = [{"game_id": "g1", "r_proj": 1.0}, {"game_id": "g2", "r_proj": 2.0}]
    assert wb.compare(rows, lambda r: False, lambda r: True, "r_proj") is None


def test_parse_seasons():
    assert wb.parse_seasons("2018-2020") == [2018, 2019, 2020]
    assert wb.parse_seasons("2019,2021-2022") == [2019, 2021, 2022]


def test_effect_rounding_is_finite():
    rows = [{"game_id": f"g{i}", "r_proj": float(i % 3), "b": i % 2 == 0} for i in range(20)]
    out = wb.compare(rows, lambda r: r["b"], lambda r: not r["b"], "r_proj")
    assert math.isfinite(out["effect"]) and math.isfinite(out["se"])
