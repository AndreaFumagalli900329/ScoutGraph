import random
import re
import requests
import time
import unicodedata
import argparse
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

try:
    from .json_io import read_json_list, write_json_list
except ImportError:
    from json_io import read_json_list, write_json_list

HEADERS = {
    "User-Agent": "FootballScoutingGraphRAG/1.0 (https://github.com/AndreaFumagalli900329/ScoutGraph; a.fumagalli97@campus.unimib.it)"
}

COUNTRY_CONFIG: dict[str, dict] = {
    "italy": {
        "wiki_lang": "it",
        "wiki_url": "https://it.wikipedia.org/w/api.php",
        "wiki_keyword": "calciatore",
    },
    "england": {
        "wiki_lang": "en",
        "wiki_url": "https://en.wikipedia.org/w/api.php",
        "wiki_keyword": "footballer",
    },
    "spain": {
        "wiki_lang": "es",
        "wiki_url": "https://es.wikipedia.org/w/api.php",
        "wiki_keyword": "futbolista",
    },
    "germany": {
        "wiki_lang": "de",
        "wiki_url": "https://de.wikipedia.org/w/api.php",
        "wiki_keyword": "fußballspieler",
    },
    "france": {
        "wiki_lang": "fr",
        "wiki_url": "https://fr.wikipedia.org/w/api.php",
        "wiki_keyword": "footballeur",
    },
}

VALID_FOOTBALL_TERMS = (
    "football", "soccer", "midfielder", "defender", "forward", "goalkeeper",
    "calciatore", "calcio", "centrocampista", "difensore", "attaccante", "portiere",
    "futbolista", "fútbol", "centrocampista", "defensa", "delantero", "portero",
    "fußballspieler", "fußball", "mittelfeldspieler", "verteidiger", "stürmer", "torwart",
    "footballeur", "milieu de terrain", "défenseur", "attaquant", "gardien de but",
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


def _search_single_wiki(
    player_name: str,
    birth_date: str | None,
    wiki_url: str,
    wiki_lang: str,
    wiki_keyword: str,
) -> dict | None:
    birth_year = birth_date[:4] if birth_date and len(birth_date) >= 4 else ""
    search_queries = [
        f'"{player_name}"',
        f"{player_name} {wiki_keyword}",
        f"{player_name} {wiki_keyword} {birth_year}" if birth_year else f"{player_name} {wiki_keyword}",
    ]

    pages = []
    for search_query in dict.fromkeys(search_queries):
        search_params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": search_query,
            "gsrnamespace": 0,
            "gsrlimit": 3,
            "prop": "extracts|pageprops|info",
            "explaintext": 1,
            "format": "json",
            "formatversion": 2,
        }
        data = wiki_get(wiki_url, search_params)
        if not data:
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
    raw_text = page.get("extract", "") or _fetch_extract(page.get("title", ""), wiki_url)
    if not raw_text:
        return None

    sections = _extract_sections(raw_text)
    text_parts = []
    intro = sections.get("intro", "").strip()
    if intro:
        text_parts.append(intro)

    for title, body in sections.items():
        if title != "intro" and _is_relevant_section(title) and body:
            text_parts.append(f"{title}\n{body}")

    complete_text = "\n\n".join(text_parts) if text_parts else None
    if not complete_text:
        return None

    return {
        "text": complete_text,
        "meta": {
            "lang": wiki_lang,
            "wiki_url": wiki_url,
            "page_id": page.get("pageid"),
            "title": page.get("title"),
            "last_rev_id": page.get("lastrevid"),
            "touched": page.get("touched"),
        },
    }

def get_wikipedia_profile(player_name: str, birth_date: str | None, league: str) -> dict | None:
    split_league = league.split(".")
    if len(split_league) < 2:
        return None
    config = COUNTRY_CONFIG.get(split_league[0])
    if not config:
        return None

    # 1. Prova prima nella lingua del campionato
    result = _search_single_wiki(
        player_name=player_name,
        birth_date=birth_date,
        wiki_url=config["wiki_url"],
        wiki_lang=config["wiki_lang"],
        wiki_keyword=config["wiki_keyword"],
    )
    if result:
        return result

    # 2. Fallback automatico su Wikipedia EN (es. giovani come Christian Comotto)
    if config["wiki_lang"] != "en":
        en_cfg = COUNTRY_CONFIG["england"]
        return _search_single_wiki(
            player_name=player_name,
            birth_date=birth_date,
            wiki_url=en_cfg["wiki_url"],
            wiki_lang="en",
            wiki_keyword=en_cfg["wiki_keyword"],
        )

    return None


def get_wikipedia_text(player_name, birth_date, league):
    profile = get_wikipedia_profile(player_name, birth_date, league)
    return profile


def _league_stem(path: Path) -> str:
    return path.stem


def _country_for_league(league_stem: str) -> str:
    return league_stem.split(".", 1)[0] if "." in league_stem else ""


def get_outdated_player_indices(players: list[dict], wiki_url: str) -> set[int]:
    """Controlla in batch da 50 quali pagine salvate hanno un nuovo lastrevid su Wikipedia."""
    page_id_to_indices: dict[int, list[int]] = {}
    for idx, player in enumerate(players):
        meta = (player.get("text_sources") or {}).get("wikipedia_meta")
        if isinstance(meta, dict) and meta.get("page_id") and meta.get("last_rev_id"):
            page_id_to_indices.setdefault(meta["page_id"], []).append(idx)

    outdated_indices: set[int] = set()
    all_page_ids = list(page_id_to_indices.keys())

    for i in range(0, len(all_page_ids), 50):
        batch_ids = all_page_ids[i : i + 50]
        data = wiki_get(
            wiki_url,
            {
                "action": "query",
                "pageids": "|".join(str(pid) for pid in batch_ids),
                "prop": "info",
                "format": "json",
                "formatversion": 2,
            },
        )
        if not data:
            continue

        for page in data.get("query", {}).get("pages", []):
            pid = page.get("pageid")
            remote_rev = page.get("lastrevid")
            if page.get("missing"):
                outdated_indices.update(page_id_to_indices.get(pid, []))
                continue

            for idx in page_id_to_indices.get(pid, []):
                local_rev = players[idx]["text_sources"]["wikipedia_meta"]["last_rev_id"]
                if remote_rev and remote_rev != local_rev:
                    outdated_indices.add(idx)

    return outdated_indices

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

    cache: dict[tuple[str, str, str], dict | None] = {}
    cache_lock = threading.Lock()
    stats = {"countries": len(country_pairs), "players": 0, "updated": 0, "failed": 0}

    def fetch_player(player: dict, league_stem: str) -> dict | None:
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
        wiki_url = COUNTRY_CONFIG[country]["wiki_url"]

        for path in league_paths:
            league_stem = _league_stem(path)
            players = read_json_list(path)
            updated = 0
            failed = 0

            outdated_indices = set() if refresh else get_outdated_player_indices(players, wiki_url)

            for index,player in enumerate(players):
                if normalized_teams:
                    team_name = (player.get("team") or "").strip().lower()
                    if team_name not in normalized_teams:
                        continue

                text_sources = player.get("text_sources")
                if not isinstance(text_sources, dict):
                    text_sources = {"wikipedia": None, "wikipedia_meta": None, "extra_articles": []}
                    player["text_sources"] = text_sources

                meta = text_sources.get("wikipedia_meta")
                has_valid_meta = isinstance(meta, dict) and meta.get("last_rev_id") is not None

                if has_valid_meta and index not in outdated_indices and not refresh:
                    continue

                result = fetch_player(player, league_stem)
                text_sources["wikipedia"] = result["text"] if result else None
                text_sources["wikipedia_meta"] = result["meta"] if result else None

                if result:
                    updated += 1
                else:
                    failed += 1

            write_json_list(path, players)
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

