import json
import os
import re
from pathlib import Path
import pandas as pd
import sqlalchemy
from dotenv import load_dotenv
from sqlalchemy import create_engine

load_dotenv()
engine = create_engine(
    f"postgresql://postgres:{os.getenv('DB_PASSWORD')}@localhost:5432/musicdb"
)

CACHE_JSON_PATH = Path("data/musicbrainz_checkpoint.json")  # your JSON file
FULL_CSV_PATH = Path("data/apple_music_activity/Apple Music - Play History Daily Tracks.csv")

NOISE_TAGS = {
    "seen live", "female vocalists", "female vocals", "female vocalist", "female vocal",
    "male vocalists", "singer-songwriter", "singer/songwriter", "songwriter", "vocalist",
    "vocal", "musician", "composer", "producer", "lyricist", "pianist", "guitarist",
    "violinist", "cellist", "band", "duo", "group", "boy band", "boy group", "girl group",
    "solo artist", "american", "british", "uk", "us", "usa", "english", "french",
    "canadian", "australian", "german", "irish", "norwegian", "swedish", "italian",
    "spanish", "korean", "japanese", "latin", "2000s", "2010s", "2020s", "80s", "90s",
    "70s", "60s", "00s", "10s", "fixme", "fixme label mess", "2008 universal fire victim",
    "music for soccer moms", "queer", "lgbtq", "lgbtqi", "gen z", "millennial",
    "christmas music", "christmas", "soundtrack", "film soundtrack", "film score",
}


def norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", str(name).strip().lower())


def is_clean_genre(tag: str) -> bool:
    t = norm_name(tag)
    if not t or len(t) > 40 or t in NOISE_TAGS:
        return False
    if re.fullmatch(r"\d{2,4}s?", t):
        return False
    if any(bad in t for bad in ["http", "fixme", "universal fire", "soccer moms", "audiobook"]):
        return False
    return True


# 1. Reconstruct old artist_id -> normalized artist name from the full dataset
full_df = pd.read_csv(FULL_CSV_PATH).dropna(subset=["Track Description"]).copy()
split_desc = full_df["Track Description"].str.split(" - ", n=1, expand=True)
full_df["artist_name"] = split_desc[0].str.strip()
full_df = full_df.dropna(subset=["artist_name"])

old_artists = full_df[["artist_name"]].drop_duplicates().reset_index(drop=True)
old_id_to_name = {str(idx + 1): norm_name(row["artist_name"]) for idx, row in old_artists.iterrows()}

# 2. Build name -> cleaned tags lookup from the old JSON cache
raw_cache = json.loads(CACHE_JSON_PATH.read_text(encoding="utf-8"))
name_to_tags: dict[str, set[str]] = {}

for old_id_str, entry in raw_cache.items():
    if not isinstance(entry, dict):
        continue
    artist_key = old_id_to_name.get(str(old_id_str))
    if not artist_key:
        continue
    clean_tags = {is_clean_genre(t) and norm_name(t) for t in entry.get("tags", []) if is_clean_genre(str(t))}
    if clean_tags:
        name_to_tags.setdefault(artist_key, set()).update(clean_tags)

# 3. Load current 2025 artists and match by normalized name
artists_2025 = pd.read_sql("SELECT artist_id, name FROM artists", engine)
artists_2025["norm_name"] = artists_2025["name"].map(norm_name)

matched_pairs = []
unmatched_artists = []

for _, row in artists_2025.iterrows():
    tags = sorted(name_to_tags.get(row["norm_name"], []))
    if tags:
        for tag in tags:
            matched_pairs.append((int(row["artist_id"]), tag))
    else:
        unmatched_artists.append((int(row["artist_id"]), row["name"]))

print(f"Matched tag links for 2025 artists: {len(matched_pairs)}")
print(f"2025 artists still needing lookup/tags: {len(unmatched_artists)}")

# 4. Insert unique genres and artist_genres links into PostgreSQL
if matched_pairs:
    pairs_df = pd.DataFrame(matched_pairs, columns=["artist_id", "genre_name"]).drop_duplicates()
    unique_genres = sorted(pairs_df["genre_name"].unique())

    with engine.begin() as conn:
        # Clear prior genre links if re-running
        conn.execute(sqlalchemy.text("TRUNCATE TABLE artist_genres, genres RESTART IDENTITY CASCADE"))

        # Insert genres
        for g in unique_genres:
            conn.execute(
                sqlalchemy.text("INSERT INTO genres (name) VALUES (:name) ON CONFLICT (name) DO NOTHING"),
                {"name": g},
            )

        # Fetch genre_id map
        genre_rows = pd.read_sql("SELECT genre_id, name FROM genres", conn)
        genre_to_id = dict(zip(genre_rows["name"], genre_rows["genre_id"]))

        # Insert artist_genres
        for _, r in pairs_df.iterrows():
            conn.execute(
                sqlalchemy.text(
                    "INSERT INTO artist_genres (artist_id, genre_id) VALUES (:aid, :gid) "
                    "ON CONFLICT DO NOTHING"
                ),
                {"aid": int(r["artist_id"]), "gid": int(genre_to_id[r["genre_name"]])},
            )

    print("Loaded genres and artist_genres from prior enrichment JSON.")