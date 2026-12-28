import csv
import os
import re
import secrets
import time
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote_plus, unquote

import psycopg
from flask import Flask, abort, redirect, render_template, request, url_for

import database as db
from accounts import pages as account_pages
from epochify import SpotifyBusy, create_playlist, simple, spotify_singer

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY")  # signs the login cookie
if not app.secret_key:
    raise SystemExit("SECRET_KEY is missing from .env. See the install steps.")
app.config.update(
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("VERCEL")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

FIRST_CHART = date(1958, 8, 4)
DAILY_LIMIT = 20

# slug: (name, first year, last year)
ERAS = {
    "60s": ("60s Soul", 1960, 1969),
    "70s": ("70s Dreamer", 1970, 1979),
    "80s": ("80s Lover", 1980, 1989),
    "90s": ("90s Kid", 1990, 1999),
    "y2k": ("Y2K", 2000, 2009),
    "2010s": ("2010s Throwback", 2010, 2019),
    "genz": ("Gen Z", 2020, 2029),
}


# slug: (emoji, name, message shown on the song page)
MOODS = {
    "happy": ("😊", "Happy", "Turn it up and enjoy it."),
    "sad": ("😢", "Sad", "Take your time. Let the music keep you company."),
    "overwhelmed": ("😮‍💨", "Overwhelmed", "Take a breath. One song at a time."),
    "peace": ("🕊️", "Finding peace", "Slow down and settle in."),
    "soul": ("✨", "Feeding my soul", "Here's something to feel deeply."),
    "nostalgic": ("📼", "Nostalgic", "Let's go back for a while."),
}


def only_letters(text, extra=" .'-"):
    """True if the text has only letters, from any language, and these extras."""
    return all(c in extra or unicodedata.category(c)[0] in "LM" for c in text)


def get_visitor():
    """Read the name and mood that the home page saved in cookies."""
    name = " ".join(unquote(request.cookies.get("name", "")).split())[:20]
    if not only_letters(name):
        name = ""
    mood = request.cookies.get("mood", "")
    return {
        "name": name,
        "mood": mood if mood in MOODS else "",
        "public": request.cookies.get("public") == "yes",
    }


# Every decade has its own colour on the site
COLOURS = {
    1950: "#f2c14e", 1960: "#ffb84d", 1970: "#ff9457", 1980: "#ff85c2",
    1990: "#5fd3bc", 2000: "#7cc4ff", 2010: "#bfa3ff", 2020: "#c8f169",
}


@app.template_filter("colour")
def colour(year):
    return COLOURS.get(year // 10 * 10, "#ffb84d")


def load_bollywood():
    """Read bollywood.csv into {decade: [(number, title, artist), ...]}."""
    decades = {}
    with open(Path(__file__).with_name("bollywood.csv"), encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            songs = decades.setdefault(int(row["decade"]), [])
            songs.append((len(songs) + 1, row["title"].strip(), row["artist"].strip()))
    return dict(sorted(decades.items()))


BOLLYWOOD = load_bollywood()
HINDI_SINGERS = [
    line.strip() for line in
    Path(__file__).with_name("hindi_singers.txt").read_text(encoding="utf-8-sig").splitlines()
    if line.strip()
]
app.config.update(MOODS=MOODS, BOLLYWOOD=BOLLYWOOD)
app.register_blueprint(account_pages)
singer_lists = {"time": 0}


def get_singers():
    """The chart singers, refreshed from the database once an hour."""
    if time.time() - singer_lists["time"] > 3600:
        singer_lists.update(
            now=db.singers_now(), all_time=db.singers_all_time(),
            hits=db.week_songs(db.newest_chart())[:20], time=time.time(),
        )
    return singer_lists


@app.template_filter("youtube")
def youtube_link(song):
    title, artist = song[1:3]
    return "https://www.youtube.com/results?search_query=" + quote_plus(f"{title} {artist}")


@app.template_filter("nice_date")
def nice_date(day):
    return f"{day.day} {day:%B %Y}"


def player_link(link):
    playlist_id = link.split("/playlist/")[-1].split("?")[0]
    return f"https://open.spotify.com/embed/playlist/{playlist_id}"


def show_songs(key, page_path, year, big, heading, intro, name, songs, card_line,
               top_label="#1 song", big_class=""):
    """Show a list of songs. Clicking the button (POST) gets the playlist."""
    if not songs:
        abort(404)

    link = error = None
    if request.method == "POST":
        try:
            link = db.get_link(key)
            if not link and db.playlists_made_today() >= DAILY_LIMIT:
                error = "Today's limit for new playlists is reached. Please try again tomorrow."
            elif not link:
                link = create_playlist(name, songs)
                db.save_link(key, link)
        except SpotifyBusy as busy:
            error = f"Spotify is limiting new requests for now. Please try again in about {busy.wait}."
        except Exception:
            app.logger.exception("Playlist failed")
            link = None
            error = "The playlist could not be made. Please try again."

    visitor = get_visitor()
    if request.method == "GET" and visitor["public"] and visitor["name"] and visitor["mood"]:
        try:
            db.add_listener(visitor["name"], visitor["mood"], heading, page_path)
        except psycopg.Error:
            app.logger.exception("Could not save the listener")

    embed = player_link(link) if link else None
    return render_template(
        "songs.html", year=year, big=big, heading=heading, intro=intro, songs=songs,
        link=link, embed=embed, error=error, card_line=card_line,
        top_label=top_label, big_class=big_class, eras=ERAS, bollywood=BOLLYWOOD,
        visitor=visitor, moods=MOODS,
    )


@app.errorhandler(psycopg.OperationalError)
def database_down(problem):
    app.logger.error("Database problem: %s", problem)
    return render_template("offline.html"), 503


@app.route("/")
def home():
    try:
        listeners, latest = db.recent_listeners(), db.latest_playlist()
    except psycopg.Error:
        app.logger.exception("Could not load the listeners")
        listeners, latest = [], None
    return render_template(
        "home.html", eras=ERAS, bollywood=BOLLYWOOD, moods=MOODS, singers=get_singers(),
        listeners=listeners, first=FIRST_CHART, newest=db.newest_chart(),
        player=player_link(latest) if latest else None,
    )


@app.route("/explore")
def explore():
    try:
        listeners = db.recent_listeners()
    except psycopg.Error:
        app.logger.exception("Could not load the listeners")
        listeners = []
    singers = get_singers()

    return render_template(
        "explore.html", eras=ERAS, bollywood=BOLLYWOOD, popular=db.popular_weeks(),
        first=FIRST_CHART, newest=db.newest_chart(),
        moods=MOODS, listeners=listeners, singers=singers, hindi_singers=HINDI_SINGERS, error=request.args.get("error"),
    )


@app.route("/week", methods=["GET", "POST"])
def week():
    try:
        day = datetime.strptime(request.args.get("date", ""), "%Y-%m-%d").date()
    except ValueError:
        day = None
    if day is None or not FIRST_CHART <= day <= date.today():
        return redirect(url_for("explore", error="date"))

    chart = db.find_chart_date(day)
    songs = db.week_songs(chart)
    return show_songs(
        key=f"week:{chart}", page_path=f"/week?date={day}", year=day.year, big=day.year, heading=nice_date(day),
        intro=f"The Hot 100 for the chart week of {nice_date(chart)}.",
        name=f"{chart} Hot 100", songs=songs,
        card_line=f"The #1 song on {nice_date(day)}",
    )


@app.route("/year", methods=["GET", "POST"])
def year():
    number = request.args.get("year", type=int)
    if number is None or not FIRST_CHART.year <= number <= date.today().year:
        return redirect(url_for("explore", error="year"))

    return show_songs(
        key=f"year:{number}", page_path=f"/year?year={number}", year=number, big=number, heading=f"Top songs of {number}",
        intro="Epochify's own ranking. Songs earn points for every week on the Hot 100.",
        name=f"Top songs of {number}", songs=db.top_songs(number, number, 50),
        card_line=f"Epochify's top song of {number}",
    )


@app.route("/era/<slug>", methods=["GET", "POST"])
def era(slug):
    if slug not in ERAS:
        abort(404)
    name, first, last = ERAS[slug]
    last = min(last, date.today().year)

    return show_songs(
        key=f"era:{slug}", page_path=f"/era/{slug}", year=first, big=f"{first}s", heading=name,
        intro=f"The biggest songs from {first} to {last}, by points earned on the Hot 100.",
        name=f"{name}: biggest songs {first}-{last}",
        songs=db.top_songs(first, last, 100),
        card_line=f"My music era is {name}. Its top song",
    )


@app.route("/bollywood/<int:decade>", methods=["GET", "POST"])
def bollywood(decade):
    return show_songs(
        key=f"bollywood:{decade}", page_path=f"/bollywood/{decade}", year=decade, big=f"{decade}s", heading=f"Bollywood {decade}s",
        intro="Hindi film songs picked by Epochify. These are favourites, not a chart.",
        name=f"Bollywood {decade}s: Epochify picks", songs=BOLLYWOOD.get(decade),
        card_line=f"My Bollywood {decade}s pick", top_label="Featured pick",
    )


def our_picks(name):
    """Return (name, songs) for a singer in bollywood.csv."""
    real_name, songs = name, []
    for decade in reversed(BOLLYWOOD.values()):
        for _, title, artist in decade:
            match = next((a for a in artist.split(", ") if simple(a) == simple(name)), None)
            if match:
                real_name = match
                songs.append((len(songs) + 1, title, artist))
    return real_name, songs


@app.route("/singers")
def singers():
    return render_template("singers.html", singers=get_singers(), hindi_singers=HINDI_SINGERS)


@app.route("/singer", methods=["GET", "POST"])
def singer():
    name = " ".join(request.args.get("name", "").replace('"', "").split())[:60]
    if not simple(name):
        return redirect(url_for("singers"))

    # Hindi favourites come from Spotify. Everyone else is looked up on the charts first.
    songs = []
    if simple(name) not in {simple(s) for s in HINDI_SINGERS}:
        plain = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
        songs = db.singer_hits([name.lower(), plain.lower()])

    if songs:
        # Use the spelling from the charts
        for artist in (song[2] for song in songs):
            start = artist.lower().find(plain.lower())
            if start >= 0:
                name = artist[start:start + len(plain)]
                break
        year = songs[0][3]
        songs = [song[:3] for song in songs]
        intro = "Their Hot 100 hits, ranked by Epochify's points."
        label, card_line = "Biggest hit", "Their biggest Hot 100 hit"
    else:
        intro = "Songs from Spotify search, in Spotify's order. This isn't a chart."
        try:
            real_name, songs = spotify_singer(name)
        except Exception as problem:
            busy = isinstance(problem, SpotifyBusy)
            if not busy:
                app.logger.exception("Singer search failed")
            # Show the songs we have in bollywood.csv until Spotify is back
            real_name, songs = our_picks(name)
            intro = "Epochify's own picks, because Spotify search isn't available right now."
            if not songs:
                wait = problem.wait if busy else "a minute"
                return render_template("no_singer.html", name=name, problem=True, wait=wait), 503
        if not songs:
            return render_template("no_singer.html", name=name, problem=False), 404
        name, year = real_name, 1980
        label, card_line = "Start with", "I'm listening to"

    return show_songs(
        key=f"singer:{simple(name)}", page_path=url_for("singer", name=name), year=year,
        big=name, big_class="name", heading=name, intro=intro,
        name=f"{name}: Epochify mix", songs=songs, card_line=card_line, top_label=label,
    )


# ---------- My playlist ----------

MAX_PICKS = 30


@app.route("/mine")
def mine():
    return render_template("mine.html", limit=MAX_PICKS)


@app.post("/mine")
def make_mine():
    data = request.get_json()  # only accepts JSON sent by our own page
    name = " ".join(str(data.get("name", "")).split())[:40]
    if not name or not only_letters(name, " .'-&!0123456789") or re.search(r"\w\.\w", name):
        return {"error": "Please name your playlist, using only letters and numbers."}, 400

    songs = []
    picks = data.get("songs")
    for pick in picks[:MAX_PICKS] if isinstance(picks, list) else []:
        title, artist = str(pick.get("title", ""))[:150], str(pick.get("artist", ""))[:150]
        uri = str(pick.get("uri") or "")
        if not re.fullmatch(r"spotify:track:[A-Za-z0-9]{22}", uri):
            uri = None
        if title:
            songs.append((len(songs) + 1, title, artist, uri))
    if not songs:
        return {"error": "Add at least one song first."}, 400

    try:
        if db.playlists_made_today() >= DAILY_LIMIT:
            return {"error": "Today's limit for new playlists is reached. Please try again tomorrow."}, 429
        link = create_playlist(f"{name} (Epochify)", songs)
        code = secrets.token_urlsafe(8)
        db.save_link(f"mine:{code}", link)
    except SpotifyBusy as busy:
        return {"error": f"Spotify is limiting new requests for now. Please try again in about {busy.wait}. Your songs are saved in this browser."}, 503
    except Exception:
        app.logger.exception("Custom playlist failed")
        return {"error": "The playlist could not be made. Please try again."}, 502
    return {"page": url_for("made", code=code)}


@app.route("/mine/<code>")
def made(code):
    link = db.find_playlist(f"mine:{code}")
    if not link:
        abort(404)
    return render_template("made.html", link=link, embed=player_link(link))


if __name__ == "__main__":
    app.run(debug=True)
