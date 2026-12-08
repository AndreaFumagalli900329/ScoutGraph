import json
import sqlite3
from collections import defaultdict
from datetime import date
from pathlib import Path

DATA_DIR = Path("data/11footy")
OUTPUT_DIR = Path("data/processed")
PLAYERS_DB = DATA_DIR / "players.db"

LEAGUE_FILES = [
    "italy.serie-a.db",
    "italy.serie-b.db",
    "england.premier-league.db",
    "england.championship.db",
    "spain.la-liga.db",
    "spain.segunda.db",
    "germany.bundesliga.db",
    "germany.2-bundesliga.db",
    "france.ligue-1.db",
    "france.ligue-2.db",
]

TOOLS_DIR = Path("data/tools")
ROLES_PATH = TOOLS_DIR / "roles.json"

DEFAULT_ROLE_MAPPING: dict[str, str] = {
    # Portieri
    "GK": "Goalkeeper",
    # Difensori
    "D": "Defender",
    "CD": "Central Defender",
    "CD-L": "Left Central Defender",
    "CD-R": "Right Central Defender",
    "SW": "Sweeper",
    "LB": "Left-Back",
    "RB": "Right-Back",
    # Centrocampisti
    "M": "Midfielder",
    "DM": "Defensive Midfielder",
    "DML": "Left Defensive Midfielder",
    "DMR": "Right Defensive Midfielder",
    "CM": "Central Midfielder",
    "CM-L": "Left Central Midfielder",
    "CM-R": "Right Central Midfielder",
    "LM": "Left Midfielder",
    "RM": "Right Midfielder",
    "AM": "Attacking Midfielder",
    "AML": "Left Attacking Midfielder",
    "AMR": "Right Attacking Midfielder",
    # Attaccanti
    "FW": "Forward",
    "LF": "Left Forward",
    "RF": "Right Forward",
    "CF-L": "Left Centre-Forward",
    "CF-R": "Right Centre-Forward",
}
IGNORED_ROLES = {"SUB", "Sub", "Substitute"}

ROLES_DISCOVERED: set[str] = set()


def load_role_mapping() -> dict[str, str | None]:
    """Carica il mapping da roles.json se esiste, altrimenti usa quello di default."""
    mapping: dict[str, str | None] = dict(DEFAULT_ROLE_MAPPING)
    if ROLES_PATH.exists():
        saved = json.loads(ROLES_PATH.read_text(encoding="utf-8"))
        for entry in saved:
            if entry.get("extended_role"):
                mapping[entry["role"]] = entry["extended_role"]
    return mapping


def collect_roles(role_list: list[str] | dict[str, int]) -> None:
    ROLES_DISCOVERED.update(role_list)

def canonicalize_role_code(code: str) -> str:
    match code.strip():
        # Portieri
        case "G" | "GK":
            return "GK"

        # Difensori centrali e braccetti
        case "DC" | "CD":
            return "CD"
        case "CD-L":
            return "CD-L"
        case "CD-R":
            return "CD-R"
        case "SW":
            return "SW"

        # Terzini (Left / Right Back)
        case "DL" | "LB":
            return "LB"
        case "DR" | "RB":
            return "RB"

        # Mediani (Defensive Midfielders)
        case "DM" | "DMC":
            return "DM"
        case "DML":
            return "DML"
        case "DMR":
            return "DMR"

        # Centrocampisti centrali / Mezzali
        case "CM" | "MC":
            return "CM"
        case "CM-L":
            return "CM-L"
        case "CM-R" | "RCM":
            return "CM-R"

        # Esterni di centrocampo
        case "LM" | "ML":
            return "LM"
        case "RM" | "MR":
            return "RM"

        # Trequartisti e ali offensive
        case "AM" | "AMC":
            return "AM"
        case "AM-L" | "AML":
            return "AML"
        case "AM-R" | "AMR":
            return "AMR"

        # Attaccanti e punte
        case "F" | "FW":
            return "FW"
        case "FWL" | "LF":
            return "LF"
        case "RF":
            return "RF"
        case "CF-L":
            return "CF-L"
        case "CF-R" | "RCF":
            return "CF-R"

        # Subentrati
        case "SUB" | "Sub" | "sub":
            return "SUB"

        # Fallback per eventuali nuovi codici futuri
        case other:
            return other


def write_roles_file() -> dict[str, str | None]:
    """Aggiorna tools/roles.json preservando i mapping esistenti e segnalando eventuali nuovi codici."""
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    mapping = load_role_mapping()

    #all_codes = sorted(set(mapping.keys()) | ROLES_DISCOVERED)
    records = [
        {"role": code, "extended_role": mapping.get(code)}
        for code in sorted(ROLES_DISCOVERED)
    ]

    ROLES_PATH.write_text(
        json.dumps(records, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    unmapped = [r["role"] for r in records if r["extended_role"] is None]
    if unmapped:
        print(f"Attention: found unmapped role codes in {ROLES_PATH}: {unmapped}")

    return mapping


def calculate_age(birth_date_str: str | None) -> int | None:
    if not birth_date_str:
        return None
    try:
        born = date.fromisoformat(birth_date_str)
        today = date.today()
        return today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    except ValueError:
        return None


def collect_league_data() -> tuple[dict[int, str], dict[int, list], dict[int, dict], dict[int, int]]:
    """
    Scansiona tutti i DB dei campionati in un solo passaggio:
    1. Mappa ogni team_id attivo nell'ultima stagione al file di campionato corrispondente.
    2. Aggrega statistiche stagionali, posizioni granulari e assenze per player_id.
    """
    team_to_league: dict[int, str] = {}
    stats_by_player: dict[int, list[dict]] = defaultdict(list)
    positions_by_player: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    absences_by_player: dict[int, int] = defaultdict(int)

    for db_filename in LEAGUE_FILES:
        db_path = DATA_DIR / db_filename
        if not db_path.exists():
            print(f"Attention: {db_path} not found, skipping.")
            continue

        league_stem = db_filename.removesuffix(".db")

        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row

            # 1. Trova l'ultima stagione del campionato e le relative squadre attive
            latest_season = conn.execute(
                "SELECT season_id FROM seasons ORDER BY season DESC LIMIT 1"
            ).fetchone()

            if latest_season:
                sid = latest_season["season_id"]
                team_rows = conn.execute(
                    """
                    SELECT DISTINCT home_team_id AS tid FROM matches WHERE season_id = ?
                    UNION
                    SELECT DISTINCT away_team_id AS tid FROM matches WHERE season_id = ?
                    UNION
                    SELECT DISTINCT team_id AS tid FROM standings WHERE season_id = ?
                    """,
                    (sid, sid, sid),
                ).fetchall()

                for r in team_rows:
                    tid = r["tid"]
                    if tid is not None and tid not in team_to_league:
                        team_to_league[tid] = league_stem

            # 2. Carica tutte le statistiche stagionali dei giocatori
            stats_rows = conn.execute(
                """
                SELECT pst.player_id, s.season AS season_year, s.name AS season,
                       c.name AS competition, t.name AS team,
                       pst.appearances, pst.minutes,
                       pst.goals, pst.assists, pst.shots, pst.shots_on_target,
                       pst.key_passes, pst.fouls_committed, pst.fouls_suffered,
                       pst.yellow_cards, pst.red_cards, pst.saves, pst.goals_conceded
                FROM player_season_totals pst
                JOIN seasons s ON pst.season_id = s.season_id
                JOIN competitions c ON s.competition_id = c.competition_id
                JOIN teams t ON pst.team_id = t.team_id
                """
            ).fetchall()

            for r in stats_rows:
                pid = r["player_id"]
                row_dict = {
                    k: (v if v is not None else 0)
                    for k, v in dict(r).items()
                    if k != "player_id"
                }
                stats_by_player[pid].append(row_dict)

            # 3. Carica la distribuzione delle posizioni granulari reali (position_code)
            pos_rows = conn.execute(
                """
                SELECT player_id, position_code, COUNT(*) AS games
                FROM match_players
                WHERE position_code IS NOT NULL
                GROUP BY player_id, position_code
                """
            ).fetchall()

            for r in pos_rows:
                positions_by_player[r["player_id"]][r["position_code"]] += r["games"]

            # 4. Carica il conteggio delle assenze
            abs_rows = conn.execute(
                "SELECT player_id, COUNT(*) AS cnt FROM player_absences GROUP BY player_id"
            ).fetchall()

            for r in abs_rows:
                absences_by_player[r["player_id"]] += r["cnt"]

    return team_to_league, stats_by_player, positions_by_player, absences_by_player

def normalize_player_positions(
    raw_pos: dict[str, int],
    role_mapping: dict[str, str | None],
) -> dict[str, int]:
    """
    Converte i codici grezzi nei nomi estesi in inglese, sommando i sinonimi
    ed escludendo le presenze generiche da subentrato ('SUB'/'Sub').
    """
    aggregated: dict[str, int] = {}

    for code, games in raw_pos.items():
        if code in IGNORED_ROLES:
            continue

        extended = role_mapping.get(code) or code
        if extended in IGNORED_ROLES:
            continue

        aggregated[extended] = aggregated.get(extended, 0) + games

    return dict(sorted(aggregated.items(), key=lambda item: item[1], reverse=True))

def build_all_leagues():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Lecturing league data from all databases...")
    team_to_league, stats_by_player, positions_by_player, absences_by_player = collect_league_data()

    # Legge i giocatori attivi da players.db escludendo gli ID ritirati/uniti
    with sqlite3.connect(PLAYERS_DB) as conn:
        conn.row_factory = sqlite3.Row
        players_rows = conn.execute(
            """
            SELECT player_id, name, short_name, birth_date,
                   usual_position_group, current_team_id, current_team_name, team_as_of
            FROM players
            WHERE current_team_id IS NOT NULL
              AND player_id NOT IN (SELECT retired_id FROM player_merges)
            ORDER BY current_team_name, name
            """
        ).fetchall()

    players_by_league: dict[str, list[dict]] = defaultdict(list)
    players_index: dict[str, dict] = {}

    for pid, raw_pos_dict in list(positions_by_player.items()):
        merged_positions: dict[str, int] = {}
        for code, games in raw_pos_dict.items():
            clean_code = canonicalize_role_code(code)
            if clean_code == "SUB":
                continue
            merged_positions[clean_code] = merged_positions.get(clean_code, 0) + games

        positions_by_player[pid] = merged_positions
        collect_roles(merged_positions.keys())

    role_mapping = write_roles_file()

    for p in players_rows:
        tid = p["current_team_id"]
        league_stem = team_to_league.get(tid)
        if not league_stem:
            continue  # Squadra fuori dalle 10 leghe target

        pid = p["player_id"]

        # Ordina le stagioni dalla più recente e mantiene le ultime 4
        player_stats = sorted(
            stats_by_player.get(pid, []),
            key=lambda x: x["season_year"],
            reverse=True,
        )[:4]
        for s in player_stats:
            s.pop("season_year", None)

        # Ordina le posizioni granulari per numero di partite giocate
        raw_pos = positions_by_player.get(pid, {})
        sorted_positions = normalize_player_positions(raw_pos, role_mapping)

        raw_pos = positions_by_player.get(pid, {})
        sorted_positions = normalize_player_positions(raw_pos, role_mapping)

        record = {
            "player_id": pid,
            "name": p["name"],
            "short_name": p["short_name"],
            "team": p["current_team_name"],
            "team_as_of": p["team_as_of"],
            "birth_date": p["birth_date"],
            "age": calculate_age(p["birth_date"]),
            "macro_position": p["usual_position_group"],
            "granular_positions": sorted_positions,
            "absences_count": absences_by_player.get(pid, 0),
            "season_stats": player_stats,
            "traits": [],
            "text_sources": {
                "wikipedia": None,
                "extra_articles": [],
            },
        }

        players_by_league[league_stem].append(record)
        players_index[str(pid)] = {
            "name": p["name"],
            "team": p["current_team_name"],
            "league": league_stem,
            "file": f"{league_stem}.json",
        }

    # Salva i 10 file di campionato
    total_saved = 0
    for db_filename in LEAGUE_FILES:
        league_stem = db_filename.removesuffix(".db")
        league_players = players_by_league.get(league_stem, [])
        out_path = OUTPUT_DIR / f"{league_stem}.json"
        out_path.write_text(
            json.dumps(league_players, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        total_saved += len(league_players)
        print(f"Saved {out_path.name}: {len(league_players)} players")

    # Salva il file indice leggero per lookup rapidi
    index_path = TOOLS_DIR / "players_index.json"
    index_path.write_text(
        json.dumps(players_index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nCompleted: {total_saved} players total indexed in {index_path.name}")


if __name__ == "__main__":
    build_all_leagues()