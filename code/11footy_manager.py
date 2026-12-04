import json
import lzma
import shutil
import requests

from pathlib import Path

REPO_API = ("https://api.github.com/repos/"
    "fm-devlab/11footy-dataset/releases/latest")

DATA_DIR = Path("data/11footy")
STATE_FILE = DATA_DIR / "version.json"

FILES = [
    "italy.serie-a.db.xz",
    "italy.serie-b.db.xz",
    "england.premier-league.db.xz",
    "england.championship.db.xz",
    "spain.la-liga.db.xz",
    "spain.segunda.db.xz",
    "germany.bundesliga.db.xz",
    "germany.2-bundesliga.db.xz",
    "france.ligue-1.db.xz",
    "france.ligue-2.db.xz",
    "players.db.xz"
]

def get_latest_release():
    response = requests.get(REPO_API, timeout=30)
    response.raise_for_status()
    return response.json()

def load_local_version():
    if not STATE_FILE.exists():
        return None
    return json.loads(STATE_FILE.read_text()).get("tag")

def download_asset(asset, destination):
    response = requests.get(
        asset["browser_download_url"],
        timeout=120,
        stream=True
    )
    response.raise_for_status()

    temporary = destination.with_suffix(
        destination.suffix + ".tmp"
    )

    with temporary.open("wb") as file:
        for chunk in response.iter_content(1024 * 1024):
            if chunk:
                file.write(chunk)

    temporary.replace(destination)

def extract_xz(source, destination):
    temporary = destination.with_suffix(".db.tmp")

    with lzma.open(source, "rb") as compressed:
        with temporary.open("wb") as output:
            shutil.copyfileobj(compressed, output)

    temporary.replace(destination)

def update():
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    release = get_latest_release()
    tag = release["tag_name"]

    local_tag = load_local_version()

    if tag == local_tag:
        for filename in FILES:
            archive = DATA_DIR / filename
            if archive.exists():
                archive.unlink()
        print("Dataset already updated:", tag)
        return

    print("New release available:", tag)

    assets = {
        asset["name"]: asset
        for asset in release["assets"]
    }

    missing = [name for name in FILES if name not in assets]

    if missing:
        raise RuntimeError(
            f"File missing in the release: {missing}"
        )

    for filename in FILES:
        archive = DATA_DIR / filename
        database = DATA_DIR / filename.removesuffix(".xz")

        print("Download:", filename)
        try:
            download_asset(assets[filename], archive)

            print("Extraction:", database.name)
            extract_xz(archive, database)
        finally:
            if archive.exists():
                archive.unlink()

    STATE_FILE.write_text(json.dumps({
        "tag": tag,
        "published_at": release["published_at"],
        "updated_at": release["created_at"]
    }, indent=2))

    print("Update completed:", tag)


if __name__ == "__main__":
    update()

