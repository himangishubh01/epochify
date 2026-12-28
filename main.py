import re

import requests
import spotipy
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from spotipy.oauth2 import SpotifyOAuth

load_dotenv()

date = input("Enter a date (YYYY-MM-DD): ")
header = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
}

# 1. Get the songs and artists from Billboard
response = requests.get(f"https://www.billboard.com/charts/hot-100/{date}/", headers=header)
response.raise_for_status()
soup = BeautifulSoup(response.text, "html.parser")

songs = []
for tag in soup.select("li ul li h3"):
    title = tag.getText().strip()
    artist_tag = tag.find_next_sibling("span")
    artist = artist_tag.getText().strip() if artist_tag else ""
    songs.append((title, artist))

print(songs[:5])
print(f"Found {len(songs)} songs")

# 2. Log in to Spotify
sp = spotipy.Spotify(auth_manager=SpotifyOAuth(scope="playlist-modify-private"))
print("Logged in as:", sp.current_user()["display_name"])

# 3. Search for each song on Spotify
song_uris = []
for title, artist in songs:
    # Keep only the first artist, e.g. "Ciara Featuring Ludacris" -> "Ciara"
    main_artist = re.split(r"\s+(?:Featuring|Feat\.?|With|&|X)\s+|,\s", artist, flags=re.IGNORECASE)[0]

    result = sp.search(q=f"track:{title} artist:{main_artist}", type="track", limit=1)
    items = result["tracks"]["items"]

    if not items:  # try again with a simpler search
        result = sp.search(q=f"{title} {main_artist}", type="track", limit=1)
        items = result["tracks"]["items"]

    if items:
        song_uris.append(items[0]["uri"])
    else:
        print(f"Skipped: {title} - {artist}")

# 4. Create the playlist and add the songs
if song_uris:
    playlist = sp.current_user_playlist_create(
        f"{date} Billboard 100", public=False, description="Made with Epochify"
    )
    sp.playlist_add_items(playlist["id"], song_uris)
    print(f"Done! Added {len(song_uris)} songs.")
    print(playlist["external_urls"]["spotify"])