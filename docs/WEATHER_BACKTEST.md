# Weather backtest

Does weather at kickoff move fantasy points in this league's scoring, and if
so, does the projection `start_sit_advice` ranks on already account for it?

Short answer: wind and rain do, by roughly a point or two per player-game
for QBs and WRs (and in the other direction for DEFs). The projections do not
adjust for it. Temperature does nothing measurable. The effects are real but
small next to how far a player-game lands from its projection anyway (a
standard deviation of 6.9 points overall, 7.5 for QBs and WRs), so the
server reports them as notes and never changes a projection.

```bash
python tools/weather_backtest.py                       # 2018-2025, about 20 s warm
python tools/weather_backtest.py --out bt.json         # plus every table as JSON
python tools/weather_backtest.py --seasons 2022-2025   # one half of the sample
python tools/weather_backtest.py --wind-source nflverse
```

The first run downloads eight seasons of Sleeper weekly stats and
projections plus nflverse play-by-play, and caches them for good.

## What is measured

Every player-game for the top-N players by projection each week (QB 32,
RB 60, WR 72, TE 24, K 20, DEF 20), 2018-2025 regular seasons: 31,502
player-games in 2,127 games. Points are this league's own scoring, a dot
product of Sleeper's weekly stats with the league's `scoring_settings`.
Before reporting anything the tool checks that formula against Sleeper's
matchup points for the last three completed weeks: 601 of 601 player-weeks
match exactly.

Three residuals per player-game, each compared between a weather bucket and a
reference bucket:

| residual | definition | question it answers |
| --- | --- | --- |
| `vs_projection` | actual minus projection | what a weather note would add to the projection |
| `vs_baseline` | actual minus the player's season mean without that game | what the weather did |
| `priced_in` | projection minus the same season mean | what the projection already moved |

If the projection already priced weather in, `priced_in` would carry the
effect and `vs_projection` would be near zero. It is the other way round.

Standard errors are clustered by game, because the players in one game share
its weather and are not independent observations. Effects are judged by z,
never by percent.

Each headline effect is estimated two ways. **Pooled** compares flagged games
with calm, dry outdoor games. **Within week** compares only with games played
the same weekend (season-week fixed effects), which removes the late-season
tilt of windy and wet games. The two agree for most cells; where they do not,
the server quotes the range.

## Source traps

Each of these produced plausible numbers before it was caught.

- **Neutral-site games carry the home team's stadium.** nflverse filed the
  2025 Sao Paulo game under SoFi Stadium (dome) and Berlin under Lucas Oil.
  37 neutral-site games are dropped rather than given a roof they did not have.
- **Weather text mentions wind before the wind field.** "Rain and Wind Temp:
  38° F ... Wind: NNW 16 mph" parsed as a 38 mph wind until the parser
  required the colon in `Wind:`.
- **2017 projections are empty shells**: rows exist but carry only ADP. The
  backtest starts in 2018.
- **2018-2019 projection rows have wrong team labels**, so games are joined
  on the stats row's team, not the projection's.
- **Forecast language is not weather.** "30% chance of rain" or "Rain likely"
  in the gamebook is what someone expected, not what was falling. Those games
  are "unknown", not "rain".
- **One recorded wind is impossible** (71 mph). Anything over 40 mph is
  dropped.

Wind comes from the play-by-play gamebook text first and nflverse
`games.csv` second (`--wind-source nflverse` reverses that). The two disagree
by more than 5 mph in 43 of 1,456 outdoor games. The only stats rows that do
not join to a game are the 32 from the suspended 2022 week 17 BUF@CIN game.

## Results

Points per player-game, z in brackets. `vs_projection` unless noted.

### Wind (outdoor, no rain or snow; reference 0-9 mph)

| | 10-14 mph | 15-19 mph | 20+ mph | 15+ mph | 15+ within week |
| --- | --- | --- | --- | --- | --- |
| QB | -0.88 (-2.3) | -1.87 (-3.0) | -0.79 (-0.7) | **-1.65 (-2.9)** | -1.11 (-1.8) |
| RB | -0.13 (-0.6) | -0.37 (-1.1) | +0.46 (+0.7) | -0.21 (-0.7) | -0.24 (-0.7) |
| WR | -0.48 (-2.0) | -0.68 (-2.0) | -1.23 (-1.6) | **-0.79 (-2.4)** | -0.67 (-2.0) |
| TE | -0.31 (-0.9) | -0.57 (-1.0) | -2.21 (-2.5) | -0.94 (-1.8) | -0.40 (-0.7) |
| K | -0.24 (-1.0) | -0.79 (-2.2) | -0.74 (-1.1) | **-0.78 (-2.4)** | -0.74 (-2.3) |
| DEF | +0.35 (+1.1) | +1.82 (+3.1) | -0.58 (-0.6) | **+1.35 (+2.6)** | +1.61 (+3.1) |

The 20+ mph bucket has only 27 games, so its standard errors are large.

### Precipitation at kickoff (outdoor, wind under 15 mph; reference dry)

| | rain | rain within week | snow (13 games) |
| --- | --- | --- | --- |
| QB | **-1.63 (-2.5)** | -1.62 (-2.4) | -0.52 (-0.4) |
| RB | -0.76 (-2.4) | -0.89 (-2.3) | +0.54 (+0.5) |
| WR | **-1.07 (-2.8)** | -1.28 (-3.0) | -1.61 (-2.5) |
| TE | -1.01 (-2.0) | -0.42 (-0.8) | -2.41 (-1.7) |
| K | +0.12 (+0.3) | +0.12 (+0.3) | -1.00 (-1.5) |
| DEF | +1.10 (+1.8) | +0.98 (+1.5) | +1.52 (+1.1) |

97 games had rain at kickoff and 16 had snow. Snow mostly points the same
way as rain, but 13 games (16 before the wind filter) are too few to quote
on their own.

### Was it priced in?

No. For 15+ mph wind, `priced_in` is between -0.11 and +0.20 at every
position, and every |z| is under 2. For rain, the largest is QB -0.36
(z -1.0). The projections barely move for weather, so the residual against
the projection is almost the whole effect.

### Temperature (outdoor, dry, wind under 15 mph; reference 50-79°F)

Nothing. The largest of 18 cells is WRs at 33-49°F, -0.50 (z -1.9), which is
about what 18 tries produce by chance, and the colder bucket (32°F or
below) shows -0.06 for the same WRs. There is no temperature flag.

### Indoors (reference: outdoor, dry, wind under 10 mph)

Kickers +0.63 (z +3.3) and WRs +0.42 (z +2.1) indoors. This is reported for
completeness and is not used anywhere.

## Robustness

| | 2018-2021 | 2022-2025 | gamebook wind replaced by games.csv |
| --- | --- | --- | --- |
| QB, 15+ wind | -1.08 (-1.3) | -2.27 (-3.0) | -1.62 (-2.9) |
| WR, 15+ wind | -0.68 (-1.5) | -0.95 (-2.1) | -0.68 (-2.2) |
| K, 15+ wind | -0.45 (-1.1) | -1.08 (-2.2) | -0.82 (-2.6) |
| DEF, 15+ wind | +0.63 (+0.9) | +2.55 (+3.3) | +1.06 (+2.1) |
| QB, rain | -1.16 (-1.3) | -2.10 (-2.1) | -1.61 (-2.5) |
| RB, rain | -0.15 (-0.3) | -1.44 (-3.5) | -0.68 (-2.1) |
| WR, rain | -0.66 (-1.3) | -1.51 (-2.6) | -0.99 (-2.7) |
| DEF, rain | +1.02 (+1.3) | +1.25 (+1.3) | +1.05 (+1.7) |

QB, WR and K effects in wind and QB and WR effects in rain hold in both
halves and with either wind source. Two do not: **RBs in rain** show nothing
in 2018-2021 on their own, and **DEFs in wind** are weak in 2018-2021
(z +0.9). The server's notes for those two say so and give both halves.
RBs in wind show no effect overall, and the halves disagree in sign.

## What the server does with it

`sleeper_core/weather.py` holds the headline numbers in `WEATHER_EFFECTS`,
transcribed from this run. Two flags, named for the measurement:

- `wind_15plus`: forecast mean sustained wind over the game window is at
  least 15 mph.
- `precip_likely`: a 60%+ chance of precipitation (NWS's own "likely") and
  at least 1 mm expected in the window, or the chance alone while NWS has not
  forecast an amount yet.

`get_game_weather` reports every game's conditions with per-field provenance
and quotes the effect for each position. `start_sit_advice` attaches
`weather_wind_15plus` / `weather_precip_likely` to suggestions in flagged
games and lists every starter in one under `weather`. Neither changes a
projection or the lineup.

## A side finding: projections run high for QBs

Across all 31,502 player-games, actual minus projection averages -2.73 for
QBs, -1.34 for kickers, -0.38 for WRs, +0.12 for RBs and +0.57 for DEFs under
this league's scoring. The weather effects above are differences between
buckets, so a constant bias cancels out of them. It does not cancel out of a
lineup: in a close `SUPER_FLEX` call between a QB and a WR or RB, it is a
2.4 to 2.9 point thumb on the scale for the QB. Nothing here changes that;
it is a measurement for whoever owns the projections.

## Caveats

- **The flags are forecasts and the effects are kickoff observations.** A
  60% chance of rain on Thursday is not rain at kickoff on Sunday.
- **The notes describe averages.** A 1.6-point average for QBs in wind does
  not mean any one QB loses 1.6 points.
- **One league's scoring.** Points are scored with league
  1312218810614300672's settings (PPR). Another format would need a re-run.
- **Top-N players only.** Fringe players are not in the sample.
- **Projections are Rotowire's, via Sleeper's undocumented endpoint.**
  `vs_projection` measures how those projections miss, not how every
  projection would.
- **Rain is read from free text.** 128 outdoor games had text that could not
  be classified and are excluded from the precipitation table.
