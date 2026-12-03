"""
NFL home venues for weather lookups: where each stadium is and what kind of
roof it has.

Keyed by nflverse stadium_id, the id games.csv carries on every game. Two
traps shaped this table:

  * nflverse renames stadiums freely (FirstEnergy Stadium became Huntington
    Bank Field; 2026 rows still call NRG Stadium "Reliant Stadium"). The name
    is for display. The id is the key.
  * For many neutral-site games nflverse carries the HOME team's stadium id.
    2025_01_KC_LAC, played in Sao Paulo, is filed under LAX01 (SoFi Stadium,
    dome), and the 2025 Dublin, London, Berlin and Madrid games under their
    home teams' own stadiums. 2026_05_PHI_JAX is filed under JAX00 while
    naming Tottenham Hotspur Stadium. A lookup on the id would report
    Inglewood weather for a game in Brazil, and no other field of the row
    says reliably where a neutral-site game is. weather.py refuses
    neutral-site games before it ever gets here.

Coordinates are the stadium itself, to four decimals (the most the NWS API
accepts). All 30 were checked against NWS /points: each resolves to the
expected state and metro area. Two answer with the neighbouring place name,
and both are right for the address: Allegiant Stadium is in Paradise, NV, and
Northwest Stadium in Summerfield, MD. The NWS grid is 2.5 km, so an error of a
few hundred metres cannot change a forecast. The 2026 Highmark Stadium sits
across the road from the old one; moving the point 400 m north, south, east or
west lands in the same or the adjacent grid cell.

roof is the venue's construction, not a game-day state:

  outdoors     always exposed
  dome         never exposed. SoFi's fixed translucent roof counts.
  retractable  open or closed is decided on game day, so before kickoff the
               honest answer is "unknown". nflverse records "open" or
               "closed" once the game has been played.
"""

from __future__ import annotations

VENUES: dict[str, dict] = {
    "ATL97": {"name": "Mercedes-Benz Stadium", "city": "Atlanta", "state": "GA",
              "lat": 33.7554, "lon": -84.4008, "roof": "retractable"},
    "BAL00": {"name": "M&T Bank Stadium", "city": "Baltimore", "state": "MD",
              "lat": 39.2780, "lon": -76.6227, "roof": "outdoors"},
    "BOS00": {"name": "Gillette Stadium", "city": "Foxborough", "state": "MA",
              "lat": 42.0909, "lon": -71.2643, "roof": "outdoors"},
    "BUF00": {"name": "Highmark Stadium", "city": "Orchard Park", "state": "NY",
              "lat": 42.7738, "lon": -78.7870, "roof": "outdoors"},
    "CAR00": {"name": "Bank of America Stadium", "city": "Charlotte", "state": "NC",
              "lat": 35.2258, "lon": -80.8528, "roof": "outdoors"},
    "CHI98": {"name": "Soldier Field", "city": "Chicago", "state": "IL",
              "lat": 41.8623, "lon": -87.6167, "roof": "outdoors"},
    "CIN00": {"name": "Paycor Stadium", "city": "Cincinnati", "state": "OH",
              "lat": 39.0955, "lon": -84.5161, "roof": "outdoors"},
    "CLE00": {"name": "Huntington Bank Field", "city": "Cleveland", "state": "OH",
              "lat": 41.5061, "lon": -81.6995, "roof": "outdoors"},
    "DAL00": {"name": "AT&T Stadium", "city": "Arlington", "state": "TX",
              "lat": 32.7473, "lon": -97.0945, "roof": "retractable"},
    "DEN00": {"name": "Empower Field at Mile High", "city": "Denver", "state": "CO",
              "lat": 39.7439, "lon": -105.0201, "roof": "outdoors"},
    "DET00": {"name": "Ford Field", "city": "Detroit", "state": "MI",
              "lat": 42.3400, "lon": -83.0456, "roof": "dome"},
    "GNB00": {"name": "Lambeau Field", "city": "Green Bay", "state": "WI",
              "lat": 44.5013, "lon": -88.0622, "roof": "outdoors"},
    "HOU00": {"name": "NRG Stadium", "city": "Houston", "state": "TX",
              "lat": 29.6847, "lon": -95.4107, "roof": "retractable"},
    "IND00": {"name": "Lucas Oil Stadium", "city": "Indianapolis", "state": "IN",
              "lat": 39.7601, "lon": -86.1639, "roof": "retractable"},
    "JAX00": {"name": "EverBank Stadium", "city": "Jacksonville", "state": "FL",
              "lat": 30.3239, "lon": -81.6373, "roof": "outdoors"},
    "KAN00": {"name": "GEHA Field at Arrowhead Stadium", "city": "Kansas City", "state": "MO",
              "lat": 39.0489, "lon": -94.4839, "roof": "outdoors"},
    "LAX01": {"name": "SoFi Stadium", "city": "Inglewood", "state": "CA",
              "lat": 33.9535, "lon": -118.3392, "roof": "dome"},
    "MIA00": {"name": "Hard Rock Stadium", "city": "Miami Gardens", "state": "FL",
              "lat": 25.9580, "lon": -80.2389, "roof": "outdoors"},
    "MIN01": {"name": "U.S. Bank Stadium", "city": "Minneapolis", "state": "MN",
              "lat": 44.9736, "lon": -93.2575, "roof": "dome"},
    "NAS00": {"name": "Nissan Stadium", "city": "Nashville", "state": "TN",
              "lat": 36.1665, "lon": -86.7713, "roof": "outdoors"},
    "NOR00": {"name": "Caesars Superdome", "city": "New Orleans", "state": "LA",
              "lat": 29.9511, "lon": -90.0812, "roof": "dome"},
    "NYC01": {"name": "MetLife Stadium", "city": "East Rutherford", "state": "NJ",
              "lat": 40.8135, "lon": -74.0745, "roof": "outdoors"},
    "PHI00": {"name": "Lincoln Financial Field", "city": "Philadelphia", "state": "PA",
              "lat": 39.9008, "lon": -75.1675, "roof": "outdoors"},
    "PHO00": {"name": "State Farm Stadium", "city": "Glendale", "state": "AZ",
              "lat": 33.5276, "lon": -112.2626, "roof": "retractable"},
    "PIT00": {"name": "Acrisure Stadium", "city": "Pittsburgh", "state": "PA",
              "lat": 40.4468, "lon": -80.0158, "roof": "outdoors"},
    "SEA00": {"name": "Lumen Field", "city": "Seattle", "state": "WA",
              "lat": 47.5952, "lon": -122.3316, "roof": "outdoors"},
    "SFO01": {"name": "Levi's Stadium", "city": "Santa Clara", "state": "CA",
              "lat": 37.4030, "lon": -121.9700, "roof": "outdoors"},
    "TAM00": {"name": "Raymond James Stadium", "city": "Tampa", "state": "FL",
              "lat": 27.9759, "lon": -82.5033, "roof": "outdoors"},
    "VEG00": {"name": "Allegiant Stadium", "city": "Las Vegas", "state": "NV",
              "lat": 36.0909, "lon": -115.1833, "roof": "dome"},
    "WAS00": {"name": "Northwest Stadium", "city": "Landover", "state": "MD",
              "lat": 38.9077, "lon": -76.8645, "roof": "outdoors"},
}
