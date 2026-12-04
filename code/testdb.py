import sqlite3
from pathlib import Path

DATA_DIR = Path("data/11footy")
DBS_TO_CHECK = [
    "players.db",
    "italy.serie-a.db",
    "england.premier-league.db",
]

for db_name in DBS_TO_CHECK:
    db_path = DATA_DIR / db_name
    if not db_path.exists():
        print(f"File non trovato: {db_path}")
        continue

    print(f"\n{'='*50}\nDATABASE: {db_name}\n{'='*50}")
    with sqlite3.connect(db_path) as conn:
        cursor = conn.cursor()
        tables = cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table';"
        ).fetchall()

        for (table_name,) in tables:
            cols = cursor.execute(f"PRAGMA table_info({table_name});").fetchall()
            col_names = [c[1] for c in cols]
            sample = cursor.execute(f"SELECT * FROM {table_name} LIMIT 2;").fetchall()

            print(f"\nTabella: {table_name}")
            print(f"Colonne: {col_names}")
            print(f"Esempio (2 righe): {sample}")