"""Log in to Spotify once in the browser and save the login token in .env."""
from dotenv import load_dotenv, set_key
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.oauth2 import SpotifyOAuth

load_dotenv()

auth = SpotifyOAuth(scope="playlist-modify-public", cache_handler=MemoryCacheHandler())
auth.get_access_token(as_dict=False)
token = auth.cache_handler.get_cached_token()
set_key(".env", "SPOTIFY_REFRESH_TOKEN", token["refresh_token"])
print("Saved! Restart the site to use the new login.")
