import os
import re
import time

import requests
import spotipy
from dotenv import load_dotenv
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.oauth2 import SpotifyOAuth

import database as db

load_dotenv()


class SpotifyBusy(Exception):
    """Spotify asked us to stop for a while."""

    def __init__(self, seconds):
        super().__init__(f"Spotify wants us to wait {seconds} seconds")
        self.seconds = seconds

    @property
    def wait(self):
        if self.seconds < 90:
            return "a minute"
        if self.seconds < 90 * 60:
            return f"{round(self.seconds / 60)} minutes"
        return f"{round(self.seconds / 3600)} hours"


login = {"client": None, "time": 0}


def get_spotify():
    """Log in with the saved token, so no browser is needed."""
    seconds = db.pause_seconds()
    if seconds:
        raise SpotifyBusy(seconds)
    if login["client"] and time.time() - login["time"] < 3000:
        return login["client"]

    auth = SpotifyOAuth(
        scope="playlist-modify-public", cache_handler=MemoryCacheHandler()
    )
    for attempt in range(4):
        try:
            token = auth.refresh_access_token(os.environ["SPOTIFY_REFRESH_TOKEN"])
            break
        except requests.exceptions.ConnectionError:
            if attempt == 3:
                raise
            time.sleep(2)  # the internet dropped for a moment, so try again

    # These settings stop spotipy from silently waiting for hours when we're limited
    login["client"] = spotipy.Spotify(
        auth=token["access_token"], requests_timeout=15,
        retries=0, status_forcelist=(500, 502, 503, 504),
    )
    login["time"] = time.time()
    return login["client"]


def ask(action, *args, **options):
    """Make one Spotify request, and respect "too many requests" replies."""
    for attempt in range(3):
        try:
            return action(*args, **options)
        except spotipy.SpotifyException as problem:
            if problem.http_status != 429:
                raise
            seconds = int((problem.headers or {}).get("Retry-After", 60)) + 1
            if seconds > 10 or attempt == 2:
                db.set_pause(seconds)
                raise SpotifyBusy(seconds) from None
            time.sleep(seconds)


def search(sp, query, limit=1, offset=0):
    time.sleep(0.3)  # go gently, so Spotify doesn't limit us
    return ask(sp.search, q=query, type="track", limit=limit, offset=offset)["tracks"]["items"]


def find_song(sp, title, artist):
    """Return the Spotify URI for a song, or an empty string."""
    main_artist = re.split(
        r"\s+(?:Featuring|Feat\.?|With|&|X)\s+|,\s", artist, flags=re.IGNORECASE
    )[0]
    title = title.split("/")[0]  # "Song A/Song B" was a two-song single
    for query in (f"track:{title} artist:{main_artist}", f"{title} {main_artist}"):
        items = search(sp, query)
        if items:
            return items[0]["uri"]
    return ""


def simple(text):
    """Lowercase letters and digits only, so A.R. Rahman matches A. R. Rahman."""
    return "".join(c for c in text.casefold() if c.isalnum())


def spotify_singer(name):
    """Find a singer's songs. Returns (name on Spotify, songs)."""
    key = simple(name)
    saved = db.get_singer_search(key)
    if saved and saved[2]:
        return saved[0], saved[1]

    try:
        sp = get_spotify()
        songs, seen, real_name = [], set(), None
        for offset in (0, 10, 20):  # Spotify returns at most 10 at a time
            items = search(sp, f'artist:"{name}"', limit=10, offset=offset)
            for track in items:
                artists = [artist["name"] for artist in track["artists"]]
                match = next((a for a in artists if simple(a) == key), None)
                title = re.split(r" [(\[-]", track["name"])[0]  # drop "(From ...)"
                if match and simple(title) not in seen:
                    seen.add(simple(title))
                    real_name = real_name or match
                    songs.append((len(songs) + 1, title, ", ".join(artists), track["uri"]))
            if len(items) < 10:
                break
    except Exception:
        if saved and saved[1]:  # an older list is better than an error
            return saved[0], saved[1]
        raise

    db.save_singer_search(key, real_name, songs)
    return real_name, songs


def playlist_songs(spotify_id):
    """Read up to 100 songs from someone's public Spotify playlist."""
    entries = ask(get_spotify().playlist_items, spotify_id, limit=100, additional_types=("track",))["items"]
    songs = []
    for entry in entries:
        track = entry.get("item") or entry.get("track")  # Spotify renamed this field
        if track and track.get("type", "track") == "track" and track.get("uri", "").startswith("spotify:track:"):
            artists = ", ".join(artist["name"] for artist in track["artists"])
            songs.append((len(songs) + 1, track["name"], artists, track["uri"]))
    return songs


def create_playlist(name, songs):
    """Create a public playlist from (rank, title, artist) rows.

    A fourth item may hold the Spotify URI, which saves a search.
    """
    sp = get_spotify()
    known = db.get_known_tracks(songs)
    found, uris = {}, []
    try:
        for _, title, artist, *given in songs:
            uri = given[0] if given and given[0] else known.get((title, artist))
            if uri is None:
                uri = found[(title, artist)] = find_song(sp, title, artist)
            if uri and uri not in uris:
                uris.append(uri)
    finally:
        # Even if Spotify stops us halfway, the next try continues from here
        if found:
            db.save_known_tracks(found)
    if not uris:
        raise ValueError("None of the songs were found on Spotify.")

    playlist = ask(
        sp.current_user_playlist_create, name, public=True, description="Made with Epochify"
    )
    ask(sp.playlist_add_items, playlist["id"], uris)
    return playlist["external_urls"]["spotify"]
