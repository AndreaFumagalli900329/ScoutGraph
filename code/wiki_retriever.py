from random import random
import re
import requests
import time
import unicodedata
import argparse
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HEADERS = {
    "User-Agent": "FootballScoutingGraphRAG/1.0 (https://github.com/AndreaFumagalli900329/ScoutGraph; a.fumagalli97@campus.unimib.it)"
}

COUNTRY_CONFIG: dict[str, dict] = {
    "italy": {
        "wiki_lang": "it",
        "wiki_url": "https://it.wikipedia.org/w/api.php",
        "wiki_keyword": "calciatore",
        "ddgs_region": "it-it",
        "domains": ["ultimouomo.com", "tuttomercatoweb.com", "gianlucadimarzio.com", "sport.sky.it"],
        "query_terms": '("caratteristiche tecniche" OR "profilo" OR "analisi" OR "ruolo" OR "stile di gioco")',
    },
    "england": {
        "wiki_lang": "en",
        "wiki_url": "https://en.wikipedia.org/w/api.php",
        "wiki_keyword": "footballer",
        "ddgs_region": "uk-en",
        "domains": ["bbc.com", "skysports.com", "totalfootballanalysis.com", "theguardian.com"],
        "query_terms": '("style of play" OR "scouting report" OR "tactical analysis" OR "player profile")',
    },
    "spain": {
        "wiki_lang": "es",
        "wiki_url": "https://es.wikipedia.org/w/api.php",
        "wiki_keyword": "futbolista",
        "ddgs_region": "es-es",
        "domains": ["marca.com", "as.com", "mundodeportivo.com"],
        "query_terms": '("perfil" OR "analisis" OR "estilo de juego" OR "caracteristicas")',
    },
    "germany": {
        "wiki_lang": "de",
        "wiki_url": "https://de.wikipedia.org/w/api.php",
        "wiki_keyword": "fußballspieler",
        "ddgs_region": "de-de",
        "domains": ["kicker.de", "sport1.de", "spox.com"],
        "query_terms": '("spielerprofil" OR "spielweise" OR "analyse" OR "stärken")',
    },
    "france": {
        "wiki_lang": "fr",
        "wiki_url": "https://fr.wikipedia.org/w/api.php",
        "wiki_keyword": "footballeur",
        "ddgs_region": "fr-fr",
        "domains": ["footmercato.net", "rmcsport.bfmtv.com", "sofoot.com"],
        "query_terms": '("profil" OR "analyse" OR "style de jeu" OR "qualités")',
    },
}

VALID_FOOTBALL_TERMS = (
    "football", "soccer", "calciatore", "calcio",
    "futbolista", "fútbol", "fußballspieler", "fußball",
    "footballeur", "football",
)

RELEVANT_SECTION_TERMS = (
    "style of play", "playing style", "tactical style", "characteristics",
    "ruolo", "stile di gioco", "caratteristiche", "giocatore",
    "estilo de juego", "perfil", "caracteristicas", "analisis", "analisis",
    "spielerprofil", "spielweise", "starken", "eigenschaften", "position",
    "style de jeu", "profil", "analyse", "qualites", "atouts", "jeu",
)

PERSONAL_SECTION_TERMS = (
    "biografia", "vita privata", "vita personale", "famiglia", "infanzia",
    "early life", "personal life", "family", "childhood",
    "vida personal", "biografia", "familia",
    "fruhes leben", "privatleben", "familie",
    "vie privee", "biographie", "famille",
    "carriera", "career", "club career", "international career",
    "statistiche", "statistics", "honours", "palmares", "palmares",
    "references", "external links", "see also", "notes", "bibliografia",
)

_session = requests.Session()
_session.headers.update(HEADERS)

_rate_lock = threading.Lock()
_last_request_ts = 0.0
MIN_GLOBAL_INTERVAL = 0.45  # Max ~2.2 req/sec totali tra tutti i 5 thread (~133 req/min)


def wiki_get(url: str, params: dict, max_retries: int = 4) -> dict | None:
    """Esegue una GET rispettando il limite globale al minuto e l'header Retry-After."""
    global _last_request_ts

    for attempt in range(max_retries):
        # Sincronizza i 5 thread in modo che non superino mai ~2.2 req/sec complessivi
        with _rate_lock:
            now = time.monotonic()
            wait = MIN_GLOBAL_INTERVAL - (now - _last_request_ts)
            if wait > 0:
                time.sleep(wait)
            _last_request_ts = time.monotonic()

        try:
            response = _session.get(url, params=params, timeout=30)

            if response.status_code == 429:
                # Rispetta Retry-After del server + jitter casuale per evitare collisioni tra thread
                retry_after = int(response.headers.get("Retry-After", 10 * (attempt + 1)))
                sleep_time = retry_after + random.uniform(1.0, 3.0)
                print(f"  [429 Rate Limit] Attesa di {sleep_time:.1f}s (tentativo {attempt + 1}/{max_retries})")
                time.sleep(sleep_time)
                continue

            response.raise_for_status()
            return response.json()

        except requests.RequestException as exc:
            if attempt == max_retries - 1:
                print(f"  [Wiki HTTP Error] {exc}")
                return None
            time.sleep(2 ** attempt + random.uniform(0.5, 1.5))

    return None

def _normalize_text(text: str) -> str:
    return " ".join(
        unicodedata.normalize("NFKD", text)
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
        .strip()
        .split()
    )


def _is_relevant_section(title: str) -> bool:
    normalized = _normalize_text(title)
    if any(_normalize_text(term) in normalized for term in PERSONAL_SECTION_TERMS):
        return False
    return any(_normalize_text(term) in normalized for term in RELEVANT_SECTION_TERMS)


def _extract_sections(raw_text: str) -> dict[str, str]:
    parts = re.split(r"(?m)^={2,3}\s*(.*?)\s*={2,3}\s*$", raw_text)
    sections = {"intro": parts[0].strip()}

    for i in range(1, len(parts), 2):
        title = parts[i].strip()
        body = parts[i + 1].strip() if i + 1 < len(parts) else ""
        if body:
            sections[title] = body

    return sections

def _fetch_extract(title: str, wiki_url: str) -> str:
    data = wiki_get(
        wiki_url,
        {
            "action": "query",
            "titles": title,
            "prop": "extracts|pageprops",
            "explaintext": 1,
            "format": "json",
            "formatversion": 2,
        },
    )
    if not data:
        return ""
    pages = data.get("query", {}).get("pages", [])
    return pages[0].get("extract", "") if pages else ""


def get_wikipedia_profile(player_name, birth_date, league):
    split_league = league.split(".")
    if len(split_league) < 2:
        return None
    config = COUNTRY_CONFIG.get(split_league[0])
    if not config:
        return None

    wiki_lang = config["wiki_lang"]
    wiki_keyword = config["wiki_keyword"]

    birth_year = birth_date[:4] if birth_date and len(birth_date) >= 4 else ""
    search_queries = [
        f'"{player_name}"',
        f"{player_name} {wiki_keyword}",
        f"{player_name} {wiki_keyword} {birth_year}" if birth_year else f"{player_name} {wiki_keyword}",
    ]

    pages = []
    print(f"\nGet Wikipedia text for {player_name} ({wiki_lang})")
    for search_query in dict.fromkeys(search_queries):
        print(f"\nSearch query: {search_query}")
        search_params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": search_query,
            "gsrnamespace": 0,
            "gsrlimit": 3,
            "prop": "extracts|pageprops",
            "explaintext": 1,
            "format": "json",
            "formatversion": 2,
        }

        data = wiki_get(config["wiki_url"], search_params)
        if not data:
            print("  No data returned from Wikipedia API.")
            continue

        found_pages = data.get("query", {}).get("pages", [])
        if found_pages:
            pages = found_pages
            break

    if not pages:
        return None

    normalized_name = _normalize_text(player_name)
    candidates = []
    for page in pages:
        title = page.get("title", "")
        raw_text = page.get("extract", "")
        normalized_title = _normalize_text(title)
        lower_text = raw_text[:700].lower()

        if any(disallowed in normalized_title for disallowed in (
            "list of", "lista di", "rivalry", "rivalita", "statistiche",
            "international goals", "classifica", "records",
        )):
            continue
        name_tokens = [token for token in normalized_name.split() if len(token) > 1]
        if name_tokens and not all(token in normalized_title for token in name_tokens):
            continue
        if raw_text and not any(term in lower_text for term in VALID_FOOTBALL_TERMS):
            continue

        score = 0
        if normalized_title == normalized_name:
            score += 100
        elif normalized_title.startswith(normalized_name):
            score += 60
        if birth_year and birth_year in raw_text[:1000]:
            score += 20
        candidates.append((score, page))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    page = candidates[0][1]
    raw_text = page.get("extract", "")
    if not raw_text:
        raw_text = _fetch_extract(page.get("title", ""), config["wiki_url"])
    if not raw_text:
        return None
    sections = _extract_sections(raw_text)

    text_parts = []
    intro = sections.get("intro", "").strip()
    if intro:
        text_parts.append(intro)

    for title, body in sections.items():
        if title == "intro":
            continue
        if _is_relevant_section(title) and body:
            text_parts.append(f"{title}\n{body}")

    complete_text = "\n\n".join(text_parts) if text_parts else None
    return complete_text


def get_wikipedia_text(player_name, birth_date, league):
    profile = get_wikipedia_profile(player_name, birth_date, league)
    return profile


def _league_stem(path: Path) -> str:
    return path.stem


def _country_for_league(league_stem: str) -> str:
    return league_stem.split(".", 1)[0] if "." in league_stem else ""


def _read_players(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as source:
        players = json.load(source)
    if not isinstance(players, list):
        raise ValueError(f"{path} must contain a JSON list")
    return players


def _write_players(path: Path, players: list[dict]) -> None:
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps(players, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_path.replace(path)


def _player_needs_wikipedia(player: dict, refresh: bool) -> bool:
    if refresh:
        return True
    text_sources = player.get("text_sources")
    if not isinstance(text_sources, dict):
        return True
    return not text_sources.get("wikipedia")


def enrich_processed_leagues(
    processed_dir: Path,
    refresh: bool = False,
    max_workers: int = 5,
    league_filter: list[str] | None = None,
    team_filter: set[str] | None = None,
) -> dict[str, int]:
    processed_dir = processed_dir.resolve()
    if not processed_dir.exists():
        raise FileNotFoundError(f"Processed data directory not found: {processed_dir}")

    paths = sorted(processed_dir.glob("*.json"))
    if league_filter:
        allowed = set(league_filter)
        paths = [path for path in paths if _league_stem(path) in allowed]

    normalized_teams = {t.strip().lower() for t in team_filter} if team_filter else None

    country_pairs: dict[str, list[Path]] = {}
    for path in paths:
        league_stem = _league_stem(path)
        country = _country_for_league(league_stem)
        if country:
            country_pairs.setdefault(country, []).append(path)

    cache: dict[tuple[str, str, str], str | None] = {}
    cache_lock = threading.Lock()
    stats = {"countries": len(country_pairs), "players": 0, "updated": 0, "failed": 0}

    def fetch_player(player: dict, league_stem: str) -> str | None:
        player_name = (player.get("name") or "").strip()
        if not player_name:
            return None

        birth_date = player.get("birth_date")
        country = _country_for_league(league_stem)
        cache_key = (country, player_name, birth_date or "")
        with cache_lock:
            if cache_key in cache:
                return cache[cache_key]

        result = get_wikipedia_profile(player_name, birth_date, league_stem)
        with cache_lock:
            cache[cache_key] = result
        return result

    def process_country(country: str, league_paths: list[Path]) -> tuple[int, int, int]:
        total_players = 0
        total_updated = 0
        total_failed = 0

        for path in league_paths:
            league_stem = _league_stem(path)
            players = _read_players(path)
            updated = 0
            failed = 0

            for player in players:
                if normalized_teams:
                    team_name = (player.get("team") or "").strip().lower()
                    if team_name not in normalized_teams:
                        continue

                if not _player_needs_wikipedia(player, refresh):
                    continue

                text = fetch_player(player, league_stem)
                text_sources = player.get("text_sources")
                if not isinstance(text_sources, dict):
                    text_sources = {}
                    player["text_sources"] = text_sources

                text_sources["wikipedia"] = text
                if text:
                    updated += 1
                else:
                    failed += 1

                time.sleep(0.2)

            _write_players(path, players)
            print(f"[{country.upper()}] Processed {path.name}: {updated} updated, {failed} not found")
            total_players += len(players)
            total_updated += updated
            total_failed += failed

        return total_players, total_updated, total_failed

    workers = min(max_workers, max(1, len(country_pairs)))
    with ThreadPoolExecutor(max_workers=workers) as country_pool:
        futures = {
            country_pool.submit(process_country, country, league_paths): country
            for country, league_paths in country_pairs.items()
        }
        for future in as_completed(futures):
            country = futures[future]
            try:
                p_cnt, upd, fail = future.result()
                stats["players"] += p_cnt
                stats["updated"] += upd
                stats["failed"] += fail
            except Exception as error:
                print(f"  [Country Error] {country}: {error}")

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Enrich processed player JSON files with Wikipedia technical-style text."
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Replace existing Wikipedia text instead of filling only missing values.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Maximum number of parallel Wikipedia requests.",
    )
    parser.add_argument(
        "--leagues",
        nargs="+",
        help="Optional league stems to process, for example italy.serie-a england.premier-league.",
    )
    args = parser.parse_args()

    if args.workers < 1:
        parser.error("--workers must be at least 1")

    repository_root = Path(__file__).resolve().parent.parent
    processed_dir = repository_root / "data" / "processed"
    stats = enrich_processed_leagues(
        processed_dir,
        refresh=args.refresh,
        max_workers=args.workers,
        league_filter=args.leagues,
        team_filter={"AC Milan", "Manchester City"}
    )
    print(
        "\nWikipedia enrichment completed:"
        f" {stats['countries']} countries, {stats['players']} players,"
        f" {stats['updated']} updated, {stats['failed']} not found"
    )


if __name__ == "__main__":
    main()

