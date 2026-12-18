"""Pull Leyla Egli's live figures from the SHL APIs into data.json.

Two hosts are involved. The portal is the live source of record for identity,
TPE and the 28 attributes, and gives all of it in one call. The index is the
sim's output and supplies the club name and the on-ice stats.

data.json holds raw API values only, never anything derived or formatted. That
keeps it stable between runs so the workflow can skip commits when nothing
moved, and leaves the commit log usable as a dated record of TPE progression.
"""
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

PLAYER_ID = 2500  # portal pid, from portal.simulationhockey.com/player/2500

PORTAL_PLAYER = "https://portal.simulationhockey.com/api/v1/player?pid={pid}"
INDEX_TEAM = "https://index.simulationhockey.com/api/v1/teams/{team}?league={league}"
INDEX_STATS = "https://index.simulationhockey.com/api/v1/players/stats/{iid}?league={league}&type={phase}"
INDEX_SEARCH = "https://index.simulationhockey.com/api/v2/player/playerSearch?league={league}"

# Club crests are not an API. Each league ships one SVG sprite stack holding
# every team's mark as a nested <svg> keyed by the team's city, spaces becoming
# underscores. Checked against the live team list: 24/24 SHL and 16/16 SMJHL
# resolve by that rule. (The national leagues key on nameDetails.second instead,
# which a club signature never needs.)
INDEX_STACK = "https://index.simulationhockey.com/stack/{league}.stack.svg"

# The index documents these as "rs", "ps" and "po". Those values are silently
# ignored and fall through to regular season, so passing them looks like it
# works and quietly gives the wrong data. Only the full words select anything.
PRESEASON = "preseason"
REGULAR = "regular"
PLAYOFFS = "playoffs"

# A season runs in this order. When a season has games in more than one phase,
# the latest of them is the one the league is in now, so it is the one shown.
PHASE_ORDER = (PRESEASON, REGULAR, PLAYOFFS)

# The index numbers its leagues in /api/v1/leagues, and the portal's own
# indexRecords use that same numbering, so one map serves both lookups.
LEAGUE_IDS = {"SHL": 0, "SMJHL": 1, "IIHF": 2, "WJC": 3}

# Only these two carry a club season. IIHF and WJC are tournaments, and a
# national-team run must never stand in for a league record on a club signature.
CLUB_LEAGUES = ("SHL", "SMJHL")

DATA_PATH = pathlib.Path(__file__).parent / "data.json"
LOGO_PATH = pathlib.Path(__file__).parent / "logo.svg"

# The portal answers 403 to urllib's default "Python-urllib/3.x". Identify the
# job and where it comes from, so whoever runs the API can see who is calling.
USER_AGENT = "LeylaEgli-SHL-Sig/1.0 (+https://github.com/heyroxyk/LeylaEgli-SHL-Sig)"

PLAYER_FIELDS = {
    "name": str,
    "position": str,
    "handedness": str,
    "height": str,
    "weight": int,
    "birthplace": str,
    "jerseyNumber": int,
    "draftSeason": int,
    "totalTPE": int,
    "appliedTPE": int,
    "bankedTPE": int,
    "currentLeague": str,
    "currentTeamID": int,
}

ATTRIBUTES = (
    "screening", "gettingOpen", "passing", "puckhandling", "shootingAccuracy",
    "shootingRange", "offensiveRead", "checking", "hitting", "positioning",
    "stickchecking", "shotBlocking", "faceoffs", "defensiveRead", "acceleration",
    "agility", "balance", "speed", "stamina", "strength", "fighting", "aggression",
    "bravery", "determination", "teamPlayer", "leadership", "temperament",
    "professionalism",
)

PHASE_FIELDS = (
    "gamesPlayed", "goals", "assists", "points", "plusMinus", "pim",
    "hits", "shotsBlocked", "takeaways", "giveaways", "shotsOnGoal", "timeOnIce",
    "ppPoints", "shPoints", "ppTimeOnIce", "shTimeOnIce",
)
STAT_FIELDS = ("season",) + PHASE_FIELDS

ADVANCED_FIELDS = ("CFPct", "FFPct", "PDO", "GF60", "GA60", "SF60", "SA60")


class ShapeError(Exception):
    """The API answered, but not with what we need to build a valid signature."""


def get_json(url):
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise ShapeError(f"{url} returned HTTP {response.status}")
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise ShapeError(f"{url} unreachable: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ShapeError(f"{url} returned malformed JSON: {exc}") from exc


def require_fields(record, spec, where):
    """Check presence and type, reporting every problem at once rather than the first."""
    problems = []
    for field, want in spec.items():
        if field not in record:
            problems.append(f"missing {field!r}")
        elif not isinstance(record[field], want) or isinstance(record[field], bool):
            problems.append(f"{field!r} is {type(record[field]).__name__}, want {want.__name__}")
    if problems:
        raise ShapeError(f"{where}: " + "; ".join(problems))


def fetch_player():
    payload = get_json(PORTAL_PLAYER.format(pid=PLAYER_ID))
    if not isinstance(payload, list) or len(payload) != 1:
        raise ShapeError(
            f"portal /player?pid={PLAYER_ID} returned "
            f"{len(payload) if isinstance(payload, list) else type(payload).__name__} "
            "records, want exactly 1"
        )
    player = payload[0]
    require_fields(player, PLAYER_FIELDS, "portal player record")

    attributes = player.get("attributes")
    if not isinstance(attributes, dict):
        raise ShapeError("portal player record: 'attributes' is not an object")
    missing = [a for a in ATTRIBUTES if a not in attributes]
    if missing:
        raise ShapeError(f"portal attributes missing {len(missing)}: {', '.join(missing)}")
    unexpected = sorted(set(attributes) - set(ATTRIBUTES))
    if unexpected:
        raise ShapeError(f"portal returned unrecognised attributes: {', '.join(unexpected)}")
    for name, value in attributes.items():
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 20:
            raise ShapeError(f"attribute {name!r} is {value!r}, want an integer 0-20")

    if player["currentLeague"] not in LEAGUE_IDS:
        raise ShapeError(
            f"unknown league {player['currentLeague']!r}; known: {', '.join(LEAGUE_IDS)}"
        )
    return player


def index_ids_by_league(player):
    """Every league the index has opened a record for her in, as {leagueID: indexID}."""
    records = player.get("indexRecords")
    if not isinstance(records, list):
        raise ShapeError("portal player record: 'indexRecords' is not a list")
    found = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        league_id, index_id = record.get("leagueID"), record.get("indexID")
        if isinstance(league_id, int) and isinstance(index_id, int):
            found[league_id] = index_id
    if not found:
        raise ShapeError("portal player record: no usable indexRecords entries")
    return found


def search_index_id(name, league_id):
    """Her index ID in a league by exact name, or None unless exactly one player matches.

    The portal is slow to link a new index record: in S90 the index had her as
    SHL player 5886 and six games in while the portal still listed only SMJHL.
    Refusing an ambiguous match means a namesake can never stand in for her.
    """
    roster = get_json(INDEX_SEARCH.format(league=league_id))
    if not isinstance(roster, list):
        raise ShapeError(f"index playerSearch?league={league_id} is not a list")
    matches = {
        entry["PlayerID"]
        for entry in roster
        if isinstance(entry, dict) and entry.get("Name") == name
        and isinstance(entry.get("PlayerID"), int)
    }
    return matches.pop() if len(matches) == 1 else None


def find_stats_source(player):
    """Which league's index record the on-ice numbers come from.

    Normally her current one, from the portal's links or, failing those, the
    index's own player search. But a call-up joins a club before the index has
    any record of her in that league, so currentLeague can legitimately have no
    indexID for weeks. Falling back to the club league she does have keeps her
    last real season on the signature instead of blanking it, and the fallback
    stops applying by itself the moment the index opens the new record.

    Returns (league name, league id, index id).
    """
    available = index_ids_by_league(player)
    current = player["currentLeague"]

    if current in CLUB_LEAGUES and LEAGUE_IDS[current] not in available:
        found = search_index_id(player["name"], LEAGUE_IDS[current])
        if found is not None:
            available = {**available, LEAGUE_IDS[current]: found}

    candidates = [current] if current in CLUB_LEAGUES else []
    candidates += [name for name in CLUB_LEAGUES if name != current]
    for name in candidates:
        league_id = LEAGUE_IDS[name]
        if league_id in available:
            return name, league_id, available[league_id]

    raise ShapeError(
        f"no index record in any club league ({', '.join(CLUB_LEAGUES)}); "
        f"she has records for league IDs {sorted(available)}"
    )


def fetch_team(team_id, league_id):
    team = get_json(INDEX_TEAM.format(team=team_id, league=league_id))
    if not isinstance(team, dict) or not team:
        raise ShapeError(f"index /teams/{team_id}?league={league_id} returned no team")
    require_fields(team, {"name": str, "abbreviation": str}, f"index team {team_id}")
    if team.get("id") != team_id:
        raise ShapeError(f"asked index for team {team_id}, got {team.get('id')}")
    # Returned whole rather than trimmed here: the crest lookup needs
    # nameDetails, which does not belong in data.json.
    return team


def fetch_phase(index_id, league_id, phase):
    records = get_json(INDEX_STATS.format(iid=index_id, league=league_id, phase=phase))
    if not isinstance(records, list):
        raise ShapeError(f"index {phase} stats for {index_id} is not a list")
    spec = {f: int for f in STAT_FIELDS}
    spec["team"] = str  # who she played these games for, which is not always her current club
    for record in records:
        require_fields(record, spec, f"index {phase} stats {index_id}")
    return records


def pick_phase(records_by_phase):
    """The phase she most recently played in, as (phase, record).

    The newest season with games in any phase wins, and within it the latest
    phase with games. So pre-season shows until the regular season is simmed,
    playoffs take over from game one of a run, and the offseason keeps whatever
    she finished on. A club that misses the playoffs stays on its regular season.
    """
    played = [
        (record["season"], PHASE_ORDER.index(phase), phase, record)
        for phase, records in records_by_phase.items()
        for record in records
        if record["gamesPlayed"] > 0
    ]
    if played:
        _, _, phase, record = max(played, key=lambda entry: entry[:2])
        return phase, record

    # Nothing played yet anywhere, e.g. a fresh record before her first game.
    # The newest regular-season row still names the season and the club.
    regular = records_by_phase.get(REGULAR) or []
    if not regular:
        raise ShapeError("index returned no stats records in any phase")
    return REGULAR, max(regular, key=lambda r: r["season"])


def fetch_stats(index_id, league_id):
    """The figures for the phase of the season she most recently played in.

    Only that one phase is kept: the signature's ticker shows the part of the
    season the league is in now, not a history of the year.
    """
    records = {phase: fetch_phase(index_id, league_id, phase) for phase in PHASE_ORDER}
    phase, record = pick_phase(records)
    season = record["season"]

    stats = {
        "season": season,
        "phase": phase,
        # Whose sweater these numbers were earned in. Usually her current club,
        # but not between a call-up and her first game in the new league, which
        # is exactly when the signature must not imply otherwise.
        "team": record["team"],
        phase: {field: record[field] for field in PHASE_FIELDS},
    }

    # Possession and rate metrics are kept for the regular season only. Over a
    # seven-game pre-season or a short playoff run they describe luck, not her.
    # An unplayed season has no rates at all, so nothing is required of it.
    if phase == REGULAR and record["gamesPlayed"] > 0:
        advanced = record.get("advancedStats")
        if not isinstance(advanced, dict):
            raise ShapeError(f"index stats S{season}: 'advancedStats' is not an object")
        missing = [f for f in ADVANCED_FIELDS if not isinstance(advanced.get(f), (int, float))]
        if missing:
            raise ShapeError(f"index stats S{season}: advancedStats missing {', '.join(missing)}")
        stats[phase]["advanced"] = {field: advanced[field] for field in ADVANCED_FIELDS}
    return stats


def get_text(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        # The stacks run to a few megabytes, so this wants a longer rope than the
        # JSON calls get.
        with urllib.request.urlopen(request, timeout=120) as response:
            if response.status != 200:
                raise ShapeError(f"{url} returned HTTP {response.status}")
            return response.read().decode("utf-8")
    except urllib.error.URLError as exc:
        raise ShapeError(f"{url} unreachable: {exc}") from exc


def symbol_id(team):
    """The sprite key for a club: its city with spaces as underscores."""
    details = team.get("nameDetails")
    if not isinstance(details, dict) or not isinstance(details.get("first"), str):
        raise ShapeError(f"index team {team.get('name')!r} has no nameDetails.first to key on")
    return details["first"].replace(" ", "_")


def fetch_mark(team, league):
    """The club crest, lifted out of its league's sprite stack.

    Written to its own file rather than into data.json: it is markup, not data,
    and data.json is documented as raw API values only. It also changes only on
    a trade, so an unchanged club leaves the file byte-identical and the nightly
    workflow stays quiet.
    """
    key = symbol_id(team)
    stack = get_text(INDEX_STACK.format(league=league.lower()))
    match = re.search(r'<svg[^>]*\sid="%s"[^>]*>.*?</svg>' % re.escape(key), stack, re.DOTALL)
    if not match:
        available = sorted(set(re.findall(r'<svg[^>]*\sid="([^"]+)"', stack)))
        raise ShapeError(
            f"no mark {key!r} in the {league} stack; it holds {len(available)} symbols "
            f"including {', '.join(available[:6])}"
        )
    mark = match.group(0)
    if 'viewBox="' not in mark[: mark.index(">") + 1]:
        raise ShapeError(f"mark {key!r} has no viewBox, so the build cannot scale it")
    return mark


def collect():
    """Everything the build needs: the JSON payload, and the club crest markup."""
    player = fetch_player()
    club_league = player["currentLeague"]
    team = fetch_team(player["currentTeamID"], LEAGUE_IDS[club_league])
    stats_league, stats_league_id, index_id = find_stats_source(player)

    stats = fetch_stats(index_id, stats_league_id)
    stats["league"] = stats_league

    data = {
        "player": {field: player[field] for field in PLAYER_FIELDS},
        "attributes": {name: player["attributes"][name] for name in ATTRIBUTES},
        "team": {"name": team["name"], "abbreviation": team["abbreviation"]},
        "stats": stats,
    }
    return data, fetch_mark(team, club_league)


def main():
    try:
        data, mark = collect()
    except ShapeError as exc:
        print(f"fetch failed: {exc}", file=sys.stderr)
        return 1

    # sort_keys and a trailing newline keep the file byte-stable between runs,
    # so an unchanged API produces an unchanged file and the workflow can tell.
    DATA_PATH.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    LOGO_PATH.write_text(mark + "\n", encoding="utf-8", newline="\n")

    player, stats, team = data["player"], data["stats"], data["team"]
    # Name the source of the stats whenever it is not the club she plays for now,
    # so a call-up is visible in the log rather than looking like stale data.
    elsewhere = (
        "" if stats["team"] == team["abbreviation"] and stats["league"] == player["currentLeague"]
        else f" [stats from {stats['league']} {stats['team']}]"
    )
    print(
        f"{player['name']}: {player['totalTPE']} TPE "
        f"({player['appliedTPE']} applied, {player['bankedTPE']} banked), "
        f"{team['name']} ({player['currentLeague']}), S{stats['season']} "
        f"{stats['phase']}: {stats[stats['phase']]['gamesPlayed']}gp"
        + elsewhere
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
