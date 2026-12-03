import os
import pandas as pd
import sqlalchemy
import json
from dotenv import load_dotenv
from sqlalchemy import create_engine

load_dotenv()
print(f"password being used: {os.getenv('DB_PASSWORD')}")

engine = create_engine(f"postgresql://postgres:{os.getenv('DB_PASSWORD')}@localhost:5432/musicdb")

# clear all tables before loading
with engine.begin() as conn:
    conn.execute(sqlalchemy.text(
        "TRUNCATE TABLE audio_features, artist_genres, genres, tracks, artists RESTART IDENTITY CASCADE"
    ))
print("tables cleared")

data_folder = "data/spotify/"
all_plays = []

for filename in os.listdir(data_folder):
    if filename.endswith(".json"):
        with open(os.path.join(data_folder, filename), 'r', encoding='utf-8') as f:
            data = json.load(f)
            all_plays.extend(data)

df = pd.DataFrame(all_plays)

# filter out podcasts
df = df[df['master_metadata_track_name'].notna()].copy()
df = df[df['incognito_mode'] != True]

df = df.rename(columns={
    'master_metadata_track_name': 'track_name',
    'master_metadata_album_artist_name': 'artist_name',
    'master_metadata_album_album_name': 'album_name',
    'spotify_track_uri': 'spotify_uri',
    'ts': 'played_at',
    'ms_played': 'play_duration_ms'
})

# --- artists table ---
artists = df[['artist_name']].drop_duplicates().reset_index(drop=True)
artists.columns = ['name']
artists['artist_id'] = artists.index + 1
artists.to_sql('artists', engine, if_exists='append', index=False)
print(f"artists loaded: {len(artists)} rows")

# --- tracks table ---
tracks = df[['track_name', 'artist_name', 'album_name', 
             'spotify_uri']].drop_duplicates(subset=['spotify_uri']).copy()
tracks = tracks.merge(artists, left_on='artist_name', right_on='name')
tracks = tracks[['track_name', 'artist_id', 'album_name', 
                 'spotify_uri']]
tracks.columns = ['title', 'artist_id', 'album', 'mbid']
tracks['track_id'] = tracks.index + 1
tracks.to_sql('tracks', engine, if_exists='append', index=False)
print(f"tracks loaded: {len(tracks)} rows")

# --- plays table ---
plays = df[['played_at', 'play_duration_ms', 'skipped',
            'spotify_uri']].copy()
plays = plays.merge(
    tracks[['mbid', 'track_id']],
    left_on='spotify_uri',
    right_on='mbid'
)
plays = plays[['track_id', 'played_at', 'play_duration_ms', 'skipped']]
plays['played_at'] = pd.to_datetime(plays['played_at'])
plays.to_sql('plays', engine, if_exists='append', index=False)
print(f"plays loaded: {len(plays)} rows")

# # --- genres table ---
# genres = pd.concat([
#     df['playlist_genre'], 
#     df['playlist_subgenre']
#     ]).drop_duplicates().reset_index(drop=True).to_frame()
# genres.columns = ['name']
# genres['genre_id'] = genres.index + 1
# genres.to_sql('genres', engine, if_exists='append', index=False)
# print(f"genres loaded: {len(genres)} rows")

# # --- artist_genres table ---
# artist_genres = df[['track_artist', 'playlist_genre']].drop_duplicates()
# artist_genres = artist_genres.merge(artists, left_on='track_artist', right_on='name')
# artist_genres = artist_genres.merge(genres, left_on='playlist_genre', right_on='name')
# artist_genres = artist_genres[['artist_id', 'genre_id']].drop_duplicates()
# artist_genres.to_sql('artist_genres', engine, if_exists='append', index=False)
# print(f"artist_genres loaded: {len(artist_genres)} rows")

# # --- audio_features table ---
# features = df[
#     ['track_name', 'track_artist', 'danceability', 'energy', 'speechiness',
#      'acousticness', 'valence', 'tempo']
#     ].drop_duplicates(subset=['track_name', 'track_artist']).copy()
# features = features.merge(
#     tracks[['title', 'track_id']].drop_duplicates(subset=['title']),
#     left_on='track_name',
#     right_on='title',
#     how='inner'
# ).drop_duplicates(subset=['track_id'])
# features = features[['track_id', 'danceability', 'energy', 'speechiness', 
#                      'acousticness', 'valence', 'tempo']]
# features.to_sql('audio_features', engine, if_exists='append', index=False)
# print(f"audio features loaded: {len(features)} rows")