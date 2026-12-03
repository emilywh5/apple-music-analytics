import os
import re
import numpy as np
import pandas as pd
import umap
import hdbscan
import plotly.express as px
import plotly.graph_objects as go
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize
from sklearn.metrics.pairwise import cosine_distances

BEHAVIOR_COLS = [
    "z_log_total_plays",
    "z_log_total_skips",
    "z_log_days_played",
    "z_log_listening_period",
    "z_log_skip_adj_pop",
    "z_session_intensity",
    "z_recency_score",
    "z_loyalty_index",
    "affinity_loved",
    "affinity_liked",
    "affinity_casual",
    "affinity_tried",
    "skip_high",
    "skip_moderate",
    "skip_low",
    "skip_never",
    "pattern_long_term",
    "pattern_regular",
    "pattern_occasional",
    "pattern_rare",
]

NOISE_TAGS = {
    "seen live", "female vocalists", "female vocals", "female vocalist", "female vocal",
    "male vocalists", "singer-songwriter", "singer/songwriter", "songwriter", "vocalist",
    "vocal", "musician", "composer", "producer", "lyricist", "pianist", "guitarist",
    "violinist", "cellist", "band", "duo", "group", "boy band", "boy group", "girl group",
    "solo artist", "american", "british", "uk", "us", "usa", "english", "french",
    "canadian", "australian", "german", "irish", "norwegian", "swedish", "italian",
    "spanish", "korean", "japanese", "2000s", "2010s", "2020s", "80s", "90s",
    "70s", "60s", "00s", "10s", "fixme", "fixme label mess", "2008 universal fire victim",
    "music for soccer moms", "queer", "lgbtq", "lgbtqi", "gen z", "millennial",
    "christmas music", "christmas", "soundtrack", "film soundtrack", "film score",
}


def clean_genre_list(raw_genres: str) -> list[str]:
    if not isinstance(raw_genres, str) or not raw_genres.strip():
        return []
    cleaned = []
    for tag in raw_genres.split(","):
        t = re.sub(r"\s+", " ", tag.strip().lower())
        if not t or len(t) > 40 or t in NOISE_TAGS:
            continue
        if re.fullmatch(r"\d{2,4}s?", t):
            continue
        if any(bad in t for bad in ["http", "fixme", "universal fire", "soccer moms", "audiobook"]):
            continue
        cleaned.append(t)
    return list(dict.fromkeys(cleaned))


def build_genre_forward_matrix(
    df: pd.DataFrame,
    genre_weight: float = 1.0,
    behavior_weight: float = 0.25,
) -> np.ndarray:
    """
    Combines L2-normalized TF-IDF genre vectors with down-weighted behavioral features.
    Set behavior_weight=0.0 for pure genre clustering.
    """
    genre_lists = df["clean_genres"].tolist()

    # Use exact tag tokens (preserving multi-word genres like 'indie folk' or 'neo soul')
    vectorizer = TfidfVectorizer(
        tokenizer=lambda tokens: tokens,
        preprocessor=lambda tokens: tokens,
        token_pattern=None,
        min_df=2,
        sublinear_tf=True,
    )
    X_genre = vectorizer.fit_transform(genre_lists).toarray()
    X_genre = normalize(X_genre, norm="l2") * genre_weight

    if behavior_weight > 0:
        X_behav = df[BEHAVIOR_COLS].values.astype(float)
        X_behav = normalize(X_behav, norm="l2") * behavior_weight
        return np.hstack([X_genre, X_behav])

    return X_genre


def label_cluster_distinctive(df: pd.DataFrame, cluster_id: int, global_tag_freq: pd.Series) -> str:
    """
    Names clusters using distinctive (lift-scored) genre tags so 'pop' doesn't dominate every label.
    """
    cluster_df = df[df["cluster"] == cluster_id]
    exploded = cluster_df["clean_genres"].explode().dropna()

    if not exploded.empty:
        local_freq = exploded.value_counts(normalize=True)
        # Lift = cluster tag share / global tag share (smoothed)
        lift = (local_freq + 0.01) / (global_tag_freq.reindex(local_freq.index).fillna(0) + 0.02)
        # Require tag to appear in at least 15% of the cluster
        min_count = max(2, int(0.15 * len(cluster_df)))
        counts = exploded.value_counts()
        eligible = lift[counts >= min_count].sort_values(ascending=False)
        top_tags = eligible.head(3).index.tolist() if not eligible.empty else counts.head(2).index.tolist()
    else:
        top_tags = []

    top_artists = (
        cluster_df["artist_name"]
        .dropna()
        .value_counts()
        .head(2)
        .index.tolist()
    )

    parts = []
    if top_tags:
        parts.append(" / ".join(top_tags))
    if top_artists:
        parts.append(f"({', '.join(top_artists)})")
    return " ".join(parts) if parts else f"Cluster {cluster_id}"


# --- Load & Process Data ---
load_dotenv()
engine = create_engine(
    f"postgresql://postgres:{os.getenv('DB_PASSWORD')}@localhost:5432/musicdb"
)

df = pd.read_sql(
    """
    SELECT 
        f.*, 
        t.title AS track_name,
        a.name AS artist_name,
        STRING_AGG(DISTINCT g.name, ', ') AS genres
    FROM track_features_clean f
    JOIN tracks t ON f.track_id = t.track_id
    JOIN artists a ON t.artist_id = a.artist_id
    LEFT JOIN artist_genres ag ON a.artist_id = ag.artist_id
    LEFT JOIN genres g ON ag.genre_id = g.genre_id
    GROUP BY f.track_id, t.title, a.name, f.z_log_total_plays, f.z_log_total_skips, 
             f.z_log_days_played, f.z_log_listening_period, f.z_log_skip_adj_pop, 
             f.z_session_intensity, f.z_recency_score, f.z_loyalty_index, 
             f.z_genre_diversity, f.affinity_loved, f.affinity_liked, 
             f.affinity_casual, f.affinity_tried, f.skip_high, f.skip_moderate, 
             f.skip_low, f.skip_never, f.pattern_long_term, f.pattern_regular, 
             f.pattern_occasional, f.pattern_rare
    """,
    engine,
)

df = df.dropna(subset=BEHAVIOR_COLS).copy()
df["clean_genres"] = df["genres"].apply(clean_genre_list)
df["clean_genres_str"] = df["clean_genres"].apply(lambda tags: ", ".join(tags))

# Optional: separate tracks with zero genre tags so they don't collapse into an arbitrary cluster
has_genres = df["clean_genres"].map(len) > 0
print(f"Usable rows: {len(df)} | Tracks with >=1 clean genre: {has_genres.sum()}")

ml_matrix = build_genre_forward_matrix(
    df,
    genre_weight=1.0,
    behavior_weight=0.20,  # Try 0.0 for pure genre clusters, 0.20 for genre + light listening habits
)

n_neighbors = min(15, max(2, len(df) - 1))
u = umap.UMAP(
    n_neighbors=n_neighbors,
    min_dist=0.0,
    metric="cosine",
    random_state=42,
)
coords_umap = u.fit_transform(ml_matrix)
df["umap_x"] = coords_umap[:, 0]
df["umap_y"] = coords_umap[:, 1]

clusterer = hdbscan.HDBSCAN(
    min_cluster_size=12,
    min_samples=4,
    metric="euclidean",
    cluster_selection_method="leaf",
)
df["cluster"] = clusterer.fit_predict(coords_umap)

# Label clusters using distinctive tags
global_tag_freq = df["clean_genres"].explode().dropna().value_counts(normalize=True)
cluster_labels = {
    c: ("Noise / Unclassified" if c == -1 else label_cluster_distinctive(df, c, global_tag_freq))
    for c in sorted(df["cluster"].unique())
}
df["cluster_label"] = df["cluster"].map(cluster_labels)

print("\nCluster breakdown:")
print(df.groupby(["cluster", "cluster_label"]).size().sort_values(ascending=False).head(20))

# Export for Tableau
df.drop(columns=["clean_genres"]).to_csv("apple_music_taste_clusters.csv", index=False)
print("Exported genre-forward apple_music_taste_clusters.csv")