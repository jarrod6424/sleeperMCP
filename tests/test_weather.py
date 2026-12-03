"""Unit tests for sleeper_core/weather.py and sleeper_core/venues.py.

No network: NWS and the nflverse schedule are stubbed. The live check is
`python -c "from sleeper_core import weather; print(weather.game_weather())"`.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from sleeper_core import weather as w
from sleeper_core.venues import VENUES

UTC = timezone.utc


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


# --------------------------------------------------------------------------
# Kickoff time
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "gameday, gametime, expected",
    [
        ("2026-12-06", "13:00", utc(2026, 12, 6, 18)),     # EST
        ("2026-09-13", "13:00", utc(2026, 9, 13, 17)),     # EDT
        ("2026-12-03", "20:15", utc(2026, 12, 4, 1, 15)),  # TNF crosses midnight UTC
        # 2026 DST ends 2 AM Sunday 1 November and starts 2 AM Sunday 8 March.
        ("2026-10-31", "20:00", utc(2026, 11, 1, 0)),
        ("2026-11-01", "13:00", utc(2026, 11, 1, 18)),
        ("2026-03-07", "20:00", utc(2026, 3, 8, 1)),
        ("2026-03-08", "13:00", utc(2026, 3, 8, 17)),
        # 2025 ended a week later in the calendar: Sunday 2 November.
        ("2025-11-02", "13:00", utc(2025, 11, 2, 18)),
        ("2025-10-26", "13:00", utc(2025, 10, 26, 17)),
        ("2025-11-09", "09:30", utc(2025, 11, 9, 14, 30)),  # Berlin, listed in ET
    ],
)
def test_eastern_to_utc(gameday, gametime, expected):
    assert w.eastern_to_utc(gameday, gametime) == expected


@pytest.mark.parametrize("gameday, gametime", [(None, None), ("2026-12-06", ""), ("", "13:00"),
                                               ("2026-12-06", "TBD")])
def test_eastern_to_utc_without_a_time_is_none(gameday, gametime):
    assert w.eastern_to_utc(gameday, gametime) is None


def test_manual_dst_rule_matches_tzdata():
    """The hand-written rule against the real time zone database, for every
    NFL kickoff slot of every season it could plausibly be asked about."""
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        eastern = zoneinfo.ZoneInfo("America/New_York")
    except zoneinfo.ZoneInfoNotFoundError:
        pytest.skip("no tzdata on this machine (common on Windows)")
    day = datetime(2010, 1, 1)
    checked = 0
    while day.year < 2031:
        for hhmm in ("09:30", "13:00", "16:25", "20:15"):
            ours = w.eastern_to_utc(day.strftime("%Y-%m-%d"), hhmm)
            local = datetime.strptime(f"{day:%Y-%m-%d} {hhmm}", "%Y-%m-%d %H:%M")
            assert ours == local.replace(tzinfo=eastern).astimezone(UTC), (day, hhmm)
            checked += 1
        day += timedelta(days=1)
    assert checked > 30000


# --------------------------------------------------------------------------
# NWS intervals and units
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, start, hours",
    [
        ("2026-12-06T18:00:00+00:00/PT6H", utc(2026, 12, 6, 18), 6),
        ("2026-12-03T02:00:00+00:00/P1DT11H", utc(2026, 12, 3, 2), 35),
        ("2026-12-06T18:00:00+00:00/PT1H30M", utc(2026, 12, 6, 18), 1.5),
        ("2026-12-06T13:00:00-05:00/PT1H", utc(2026, 12, 6, 18), 1),
        ("2026-12-06T18:00:00Z/P2D", utc(2026, 12, 6, 18), 48),
    ],
)
def test_parse_valid_time(text, start, hours):
    s, e = w.parse_valid_time(text)
    assert s == start
    assert (e - s).total_seconds() / 3600 == hours


@pytest.mark.parametrize("text", [None, "", "garbage", "2026-12-06T18:00:00+00:00",
                                  "nope/PT1H", "2026-12-06T18:00:00+00:00/6 hours"])
def test_parse_valid_time_rejects_junk(text):
    assert w.parse_valid_time(text) is None


def test_unit_conversions():
    assert w._to_mph(100, "wmoUnit:km_h-1") == pytest.approx(62.1371)
    assert w._to_mph(10, "wmoUnit:m_s-1") == pytest.approx(22.3694)
    assert w._to_f(0, "wmoUnit:degC") == 32
    assert w._to_f(-40, "wmoUnit:degC") == -40
    assert w._to_f(28.3333, "wmoUnit:degC") == pytest.approx(83.0, abs=0.01)
    assert w._to_mm(1, "wmoUnit:in") == pytest.approx(25.4)
    assert w._to_mm(2, "wmoUnit:cm") == 20
    assert w._as_is(70, "wmoUnit:percent") == 70
    # A unit nobody planned for is refused, not passed through unconverted.
    assert w._to_mph(10, "wmoUnit:knots") is None
    assert w._to_f(10, "wmoUnit:K") is None
    assert w._as_is(0.7, "wmoUnit:fraction") is None


def layer(uom, *items):
    """items: (start_hour_utc_on_2026-12-06, hours, value)."""
    return {"uom": uom, "values": [
        {"validTime": f"{(utc(2026, 12, 6) + timedelta(hours=h)).isoformat()}/PT{n}H", "value": v}
        for h, n, v in items
    ]}


W0, W1 = utc(2026, 12, 6, 18), utc(2026, 12, 6, 21)


def test_window_mean_is_time_weighted_across_partial_overlaps():
    wind = layer("wmoUnit:km_h-1", (17, 2, 10.0), (19, 3, 20.0))
    v, why = w.window_stat(wind, W0, W1, "mean", w._to_mph)
    # 1 h at 10 and 2 h at 20 inside [18, 21) -> 16.67 km/h
    assert why is None
    assert v == pytest.approx(16.6667 * 0.621371, rel=1e-4)


def test_window_sum_spreads_each_block_evenly():
    qpf = layer("wmoUnit:mm", (12, 6, 6.0), (18, 6, 3.0))
    v, why = w.window_stat(qpf, utc(2026, 12, 6, 17), utc(2026, 12, 6, 20), "sum", w._to_mm)
    # 1 h of a 6 mm/6 h block + 2 h of a 3 mm/6 h block = 1 + 1
    assert (v, why) == (pytest.approx(2.0), None)


def test_window_max_takes_the_worst_hour():
    pop = layer("wmoUnit:percent", (16, 3, 20), (19, 1, 70), (20, 4, 40))
    assert w.window_stat(pop, W0, W1, "max", w._as_is) == (70, None)


def test_window_reasons_when_a_layer_does_not_cover_the_game():
    ends_early = layer("wmoUnit:km_h-1", (12, 8, 10.0))       # ends 20:00
    starts_late = layer("wmoUnit:km_h-1", (19, 6, 10.0))      # starts 19:00
    holed = layer("wmoUnit:km_h-1", (12, 7, 10.0), (20, 4, 10.0))
    null_hour = layer("wmoUnit:km_h-1", (12, 7, 10.0), (19, 1, None), (20, 4, 10.0))
    assert w.window_stat(ends_early, W0, W1, "mean", w._to_mph) == (None, w.PROV_HORIZON)
    assert w.window_stat(starts_late, W0, W1, "mean", w._to_mph) == (None, w.PROV_PASSED)
    assert w.window_stat(holed, W0, W1, "mean", w._to_mph) == (None, w.PROV_GAP)
    assert w.window_stat(null_hour, W0, W1, "mean", w._to_mph) == (None, w.PROV_GAP)
    assert w.window_stat(None, W0, W1, "mean", w._to_mph) == (None, w.PROV_HORIZON)
    assert w.window_stat({"uom": "wmoUnit:km_h-1", "values": []}, W0, W1, "mean",
                         w._to_mph) == (None, w.PROV_HORIZON)
    knots = layer("wmoUnit:knots", (12, 12, 10.0))
    assert w.window_stat(knots, W0, W1, "mean", w._to_mph) == (None, w.PROV_UNIT)


def test_window_conditions_phrases_in_order_without_repeats():
    wx = {"values": [
        {"validTime": "2026-12-06T15:00:00+00:00/PT4H",
         "value": [{"coverage": "chance", "weather": "rain_showers", "intensity": "light"}]},
        {"validTime": "2026-12-06T19:00:00+00:00/PT1H",
         "value": [{"coverage": "chance", "weather": "rain_showers", "intensity": "light"},
                   {"coverage": "slight_chance", "weather": "thunderstorms", "intensity": None}]},
        {"validTime": "2026-12-06T20:00:00+00:00/PT6H",
         "value": [{"coverage": None, "weather": None, "intensity": None}]},
    ]}
    assert w.window_conditions(wx, W0, W1) == (
        ["chance light rain showers", "slight chance thunderstorms"], None)


def test_window_conditions_empty_list_means_nothing_forecast():
    clear = {"values": [{"validTime": "2026-12-06T12:00:00+00:00/PT12H",
                         "value": [{"coverage": None, "weather": None, "intensity": None}]}]}
    assert w.window_conditions(clear, W0, W1) == ([], None)
    assert w.window_conditions({"values": []}, W0, W1) == (None, w.PROV_HORIZON)


# --------------------------------------------------------------------------
# Flags and the backtest quotes
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "values, flags",
    [
        ({"wind_mph": 15.0}, ["wind_15plus"]),
        ({"wind_mph": 14.9}, []),
        ({"precip_prob_pct": 60, "precip_mm": 1.0}, ["precip_likely"]),
        ({"precip_prob_pct": 60, "precip_mm": 0.9}, []),      # a passing shower
        ({"precip_prob_pct": 59, "precip_mm": 5.0}, []),
        ({"precip_prob_pct": 96, "precip_mm": None}, ["precip_likely"]),  # amount not out yet
        ({"precip_prob_pct": None, "precip_mm": None}, []),
        ({"wind_mph": 18.4, "precip_prob_pct": 96, "precip_mm": 5.8}, ["wind_15plus", "precip_likely"]),
        ({}, []),
    ],
)
def test_flags_for(values, flags):
    assert w.flags_for(values) == flags


def test_effect_note_wording():
    assert w.effect_note("wind_15plus", "QB") == (
        "2018-2025 backtest: QBs in 15+ mph wind finished 1.1 to 1.6 pts below "
        "projection (z -1.8 to -2.9).")
    assert w.effect_note("wind_15plus", "RB") == (
        "2018-2025 backtest: no measurable effect on RBs in 15+ mph wind (-0.2, z -0.7).")
    assert "above projection" in w.effect_note("wind_15plus", "DEF")
    assert w.effect_note("precip_likely", "qb").startswith("2018-2025 backtest: QBs in rain")
    assert w.effect_note("wind_15plus", "LB") is None
    assert w.effect_note("wind_15plus", None) is None
    assert w.effect_note("heat", "QB") is None


def test_effect_note_says_when_one_half_of_the_sample_carries_it():
    # RBs in rain: nothing in 2018-2021 on its own, all of it in 2022-2025.
    rb = w.effect_note("precip_likely", "RB")
    assert rb.endswith("Not consistent across the sample: 2018-2021 -0.1 (z -0.3), "
                       "2022-2025 -1.4 (z -3.5).")
    assert "Not consistent" in w.effect_note("wind_15plus", "DEF")
    for flag, pos in (("wind_15plus", "QB"), ("wind_15plus", "WR"), ("precip_likely", "WR")):
        assert "Not consistent" not in w.effect_note(flag, pos)


def test_effect_note_refuses_a_range_across_zero(monkeypatch):
    cell = {"pooled": (-1.0, -2.0), "within_week": (0.5, 1.0), "halves": ((-1.0, -1.5), (-1.0, -1.5))}
    monkeypatch.setitem(w.WEATHER_EFFECTS["wind_15plus"], "QB", cell)
    assert "no measurable effect" in w.effect_note("wind_15plus", "QB")


def test_weather_effects_cover_every_position_for_every_flag():
    for flag in ("wind_15plus", "precip_likely"):
        assert set(w.WEATHER_EFFECTS[flag]) == {"QB", "RB", "WR", "TE", "K", "DEF"}
        for cell in w.WEATHER_EFFECTS[flag].values():
            pairs = [cell["pooled"], cell["within_week"], *cell["halves"]]
            for effect, z in pairs:
                # z and effect share a sign; a mismatch is a transcription slip.
                assert effect * z >= 0


# --------------------------------------------------------------------------
# Per-game assembly
# --------------------------------------------------------------------------

NOW = utc(2026, 12, 3, 18, 0)


def row(**kw):
    base = {"game_id": "2026_13_JAX_CHI", "away_team": "JAX", "home_team": "CHI",
            "gameday": "2026-12-06", "gametime": "13:00", "stadium_id": "CHI98",
            "stadium": "Soldier Field", "location": "Home", "roof": "outdoors",
            "home_score": "", "temp": "", "wind": ""}
    base.update(kw)
    return base


def grid(**over):
    """A gridpoint response covering 2026-12-06 all day."""
    props = {
        "updateTime": "2026-12-03T08:35:55+00:00",
        "windSpeed": layer("wmoUnit:km_h-1", (0, 24, 29.0)),          # 18.0 mph
        "windGust": layer("wmoUnit:km_h-1", (0, 18, 30.0), (18, 6, 40.0)),
        "temperature": layer("wmoUnit:degC", (0, 24, 11.0)),          # 51.8 F
        "probabilityOfPrecipitation": layer("wmoUnit:percent", (0, 24, 96)),
        "quantitativePrecipitation": layer("wmoUnit:mm", (12, 6, 6.0), (18, 6, 6.0)),
        "snowfallAmount": layer("wmoUnit:mm", (0, 24, 0.0)),
        "weather": {"values": [{"validTime": "2026-12-06T12:00:00+00:00/PT12H",
                                "value": [{"coverage": "definite", "weather": "rain",
                                           "intensity": "moderate"}]}]},
    }
    props.update(over)
    return props


def never(stadium_id):
    raise AssertionError(f"NWS must not be called for {stadium_id}")


def test_outdoor_forecast_game():
    g = w.game_conditions(row(), NOW, lambda sid: grid())
    assert g["weather_status"] == "forecast"
    assert g["kickoff_utc"] == "2026-12-06T18:00Z"
    assert g["hours_to_kickoff"] == 72.0
    assert g["exposed_to_weather"] is True
    assert g["forecast_issued_at"] == "2026-12-03T08:35:55+00:00"
    assert g["wind_mph"] == 18.0
    assert g["gust_mph"] == round(40 * 0.621371, 1)
    assert g["temp_f"] == 52
    assert g["precip_prob_pct"] == 96
    assert g["precip_mm"] == 3.0          # three hours of a 6 mm / 6 h block
    assert g["snow_mm"] == 0.0
    assert g["conditions"] == ["definite moderate rain"]
    assert set(g["provenance"].values()) == {w.PROV_FORECAST}
    assert g["flags"] == ["wind_15plus", "precip_likely"]
    assert g["summary"].startswith("Forecast over the game window: 52°F, wind 18 mph (gusts 25)")


def test_amounts_not_yet_forecast_are_explicit_gaps():
    short_qpf = layer("wmoUnit:mm", (0, 6, 0.0))  # ends at 06:00, before kickoff
    g = w.game_conditions(row(), NOW, lambda sid: grid(quantitativePrecipitation=short_qpf,
                                                       snowfallAmount=short_qpf))
    assert g["weather_status"] == "forecast"
    assert g["precip_mm"] is None and g["snow_mm"] is None
    assert g["provenance"]["precip_mm"] == w.PROV_HORIZON
    assert g["provenance"]["wind_mph"] == w.PROV_FORECAST
    assert "precip_likely" in g["flags"]  # 96% with no amount yet still flags
    assert "(amount not forecast yet)" in g["summary"]


@pytest.mark.parametrize(
    "overrides, status, prov",
    [
        # Sao Paulo filed under SoFi; Berlin under Lucas Oil. Never looked up.
        ({"location": "Neutral", "stadium_id": "LAX01", "roof": "dome"}, "neutral_site", w.PROV_NEUTRAL),
        ({"stadium_id": "DET00", "roof": "dome"}, "indoor", w.PROV_INDOOR),
        ({"stadium_id": "HOU00", "roof": "closed", "home_score": "24"}, "indoor", w.PROV_INDOOR),
        # Retractable roof before game day: nflverse leaves roof blank.
        ({"stadium_id": "ATL97", "roof": ""}, "roof_unknown", w.PROV_ROOF_UNKNOWN),
        ({"stadium_id": "ATL97", "roof": "", "home_score": "17"}, "not_recorded", w.PROV_NOT_RECORDED),
        ({"stadium_id": "XYZ00", "roof": ""}, "unknown_venue", w.PROV_UNKNOWN_VENUE),
        ({"stadium_id": "XYZ00", "roof": "outdoors"}, "unknown_venue", w.PROV_UNKNOWN_VENUE),
        ({"gametime": ""}, "no_kickoff_time", w.PROV_NO_KICKOFF),
        ({"gameday": "2026-12-14"}, "beyond_forecast_horizon", w.PROV_HORIZON),
        ({"home_score": "20"}, "not_recorded", w.PROV_NOT_RECORDED),
    ],
)
def test_statuses_that_never_call_nws(overrides, status, prov):
    g = w.game_conditions(row(**overrides), NOW, never)
    assert g["weather_status"] == status
    assert all(g[f] is None for f in w.FIELDS)
    assert set(g["provenance"].values()) == {prov}
    assert g["flags"] == []
    assert g["summary"]


def test_neutral_site_withholds_the_schedule_stadium():
    g = w.game_conditions(row(location="Neutral", stadium_id="IND00", stadium="Lucas Oil Stadium",
                              roof="closed", home_score="31"), NOW, never)
    assert g["weather_status"] == "neutral_site"
    assert (g["stadium"], g["stadium_id"], g["roof"]) == (None, None, None)
    assert g["exposed_to_weather"] is None


def test_played_game_uses_the_recorded_values():
    g = w.game_conditions(row(home_score="27", temp="33", wind="16"), NOW, never)
    assert g["weather_status"] == "recorded"
    assert (g["temp_f"], g["wind_mph"]) == (33, 16.0)
    assert g["provenance"]["wind_mph"] == w.PROV_RECORD
    assert g["provenance"]["precip_prob_pct"] == w.PROV_NOT_RECORDED
    assert g["flags"] == ["wind_15plus"]
    assert g["hours_to_kickoff"] is None
    assert g["summary"] == "Recorded at kickoff: 33°F, wind 16 mph"


def test_retractable_roof_recorded_open_is_outdoors():
    g = w.game_conditions(row(stadium_id="PHO00", roof="open", home_score="21", temp="75",
                              wind="4"), NOW, never)
    assert (g["weather_status"], g["exposed_to_weather"], g["temp_f"]) == ("recorded", True, 75)


@pytest.mark.parametrize("fetch", [lambda sid: None, lambda sid: {}, lambda sid: 1 / 0])
def test_nws_failure_is_a_stated_gap(fetch):
    g = w.game_conditions(row(), NOW, fetch)
    assert g["weather_status"] == "forecast_unavailable"
    assert set(g["provenance"].values()) == {w.PROV_UNAVAILABLE}


def test_forecast_that_ends_before_kickoff():
    stale = grid(**{k: layer(v["uom"], (0, 6, 1.0)) for k, v in grid().items()
                    if isinstance(v, dict) and "uom" in v})
    stale["weather"] = {"values": []}
    g = w.game_conditions(row(), NOW, lambda sid: stale)
    assert g["weather_status"] == "beyond_forecast_horizon"
    assert g["provenance"]["wind_mph"] == w.PROV_HORIZON


def test_known_venue_shows_its_current_name():
    g = w.game_conditions(row(stadium_id="HOU00", stadium="Reliant Stadium", roof=""), NOW, never)
    assert g["stadium"] == "NRG Stadium"


# --------------------------------------------------------------------------
# The tool body
# --------------------------------------------------------------------------


@pytest.fixture
def week13(monkeypatch):
    rows = [
        row(),
        row(game_id="2026_13_KC_LA", away_team="KC", home_team="LA", gameday="2026-12-03",
            gametime="20:15", stadium_id="LAX01", roof="dome"),
        row(game_id="2026_13_DET_ATL", away_team="DET", home_team="ATL", stadium_id="ATL97", roof=""),
    ]
    monkeypatch.setattr(w, "week_games", lambda season, week: rows)

    def no_sleeper(*a, **k):
        raise AssertionError("season and week were given; Sleeper must not be called")

    monkeypatch.setattr(w, "get_json", no_sleeper)
    return rows


def test_game_weather_counts_reconcile(week13):
    out = w.game_weather("2026", 13, now=NOW, fetch=lambda sid: grid())
    assert [g["game_id"] for g in out["games"]] == [
        "2026_13_KC_LA", "2026_13_DET_ATL", "2026_13_JAX_CHI"]  # kickoff order
    assert out["counts"] == {"forecast": 1, "indoor": 1, "roof_unknown": 1}
    assert sum(out["counts"].values()) == len(out["games"])
    assert [f["game_id"] for f in out["flagged"]] == ["2026_13_JAX_CHI"]
    assert out["generated_at"] == "2026-12-03T18:00Z"
    assert set(out["measured_effects"]) == {"wind_15plus", "precip_likely"}
    json.dumps(out)  # the MCP layer serialises this as JSON


def test_game_weather_team_filter_accepts_sleeper_codes(week13):
    out = w.game_weather("2026", 13, team="LAR", now=NOW, fetch=never)
    assert out["team"] == "LA"
    assert [g["game_id"] for g in out["games"]] == ["2026_13_KC_LA"]


def test_game_weather_bye_week_is_a_note_not_an_error(week13):
    out = w.game_weather("2026", 13, team="BAL", now=NOW, fetch=never)
    assert out["games"] == [] and "no game in week 13" in out["note"]
    assert "error" not in out


def test_game_weather_with_no_schedule_is_an_error(monkeypatch):
    monkeypatch.setattr(w, "week_games", lambda season, week: [])
    out = w.game_weather("2026", 30, now=NOW, fetch=never)
    assert out["error"] and out["week"] == 30


def test_game_weather_fills_in_the_current_week(monkeypatch):
    seen = {}
    monkeypatch.setattr(w, "get_json", lambda path, cache=False: {"season": "2026", "week": 13})
    monkeypatch.setattr(w, "week_games", lambda season, week: seen.setdefault("args", (season, week)) and [])
    w.game_weather(now=NOW, fetch=never)
    assert seen["args"] == ("2026", 13)


# --------------------------------------------------------------------------
# NWS grid lookups
# --------------------------------------------------------------------------


def test_grid_path_is_cached_on_disk_and_keyed_on_the_coordinates(tmp_path, monkeypatch):
    calls = []

    def fake_nws(path, ttl=None):
        calls.append(path)
        return {"properties": {"gridId": "LOT", "gridX": 76, "gridY": 72}}

    monkeypatch.setattr(w, "_POINTS_FILE", tmp_path / "nws_points.json")
    monkeypatch.setattr(w, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(w, "nws_get", fake_nws)
    assert w.grid_path("CHI98") == "/gridpoints/LOT/76,72"
    assert w.grid_path("CHI98") == "/gridpoints/LOT/76,72"
    assert calls == ["/points/41.8623,-87.6167"]

    moved = dict(VENUES["CHI98"], lat=41.9000)
    monkeypatch.setitem(VENUES, "CHI98", moved)
    w.grid_path("CHI98")
    assert calls[-1] == "/points/41.9000,-87.6167"


def test_grid_path_outside_nws_coverage_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "_POINTS_FILE", tmp_path / "nws_points.json")
    monkeypatch.setattr(w, "nws_get", lambda path, ttl=None: None)
    assert w.grid_path("CHI98") is None
    assert not (tmp_path / "nws_points.json").exists()


# --------------------------------------------------------------------------
# Venue table
# --------------------------------------------------------------------------


def test_venue_table_is_complete_and_plausible():
    assert len(VENUES) == 30  # 32 teams; the Rams/Chargers and Jets/Giants share
    for sid, v in VENUES.items():
        assert set(v) == {"name", "city", "state", "lat", "lon", "roof"}, sid
        assert v["roof"] in ("outdoors", "dome", "retractable"), sid
        assert 24 < v["lat"] < 49 and -125 < v["lon"] < -66, sid  # contiguous US
        assert round(v["lat"], 4) == v["lat"] and round(v["lon"], 4) == v["lon"], sid
