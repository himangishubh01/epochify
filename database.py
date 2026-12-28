import json
import os
import sys

import psycopg
from dotenv import load_dotenv

load_dotenv()


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"])


def create_tables():
    with connect() as conn:
        # One row for every song on every weekly chart
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chart_songs (
                chart_date DATE NOT NULL,
                rank SMALLINT NOT NULL,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                PRIMARY KEY (chart_date, rank, title, artist)  -- ranks can tie
            )
        """)
        # One row per hit song, with every credited name, so singers are quick to find
        conn.execute(r"""
            CREATE MATERIALIZED VIEW IF NOT EXISTS chart_hits AS
            SELECT title, artist,
                   SUM(101 - rank) AS points,
                   MIN(EXTRACT(YEAR FROM chart_date))::int AS first_year,
                   lower(artist) || regexp_split_to_array(
                       lower(artist), '\s+(?:featuring|feat\.?|with|and|x|&)\s+|\s*,\s*'
                   ) AS names
            FROM chart_songs
            GROUP BY title, artist
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS chart_hits_names ON chart_hits USING GIN (names)")
        # Playlists we already made. The key looks like week:2002-10-05,
        # year:2005 or era:90s
        conn.execute("""
            CREATE TABLE IF NOT EXISTS saved_playlists (
                key TEXT PRIMARY KEY,
                link TEXT NOT NULL,
                times_requested INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        # Visitors who chose to appear in the public "Recent listeners" list
        conn.execute("""
            CREATE TABLE IF NOT EXISTS listeners (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                name TEXT NOT NULL,
                mood TEXT NOT NULL,
                label TEXT NOT NULL,
                path TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        # Songs already found on Spotify, so each one is only searched for once.
        # An empty uri means Spotify didn't have it.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS known_tracks (
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                uri TEXT NOT NULL,
                PRIMARY KEY (title, artist)
            )
        """)
        # Singer searches from the last few days
        conn.execute("""
            CREATE TABLE IF NOT EXISTS singer_searches (
                key TEXT PRIMARY KEY,
                name TEXT,
                songs JSONB NOT NULL,
                searched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        # When Spotify says "too many requests", we wait until this time
        conn.execute("""
            CREATE TABLE IF NOT EXISTS spotify_pause (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                until TIMESTAMPTZ NOT NULL
            )
        """)
        # Accounts. Only a scrambled hash of each password is saved.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                is_owner BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        # Codes sent by email. A new account is only created once its code is entered.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS email_codes (
                id TEXT PRIMARY KEY,
                purpose TEXT NOT NULL,
                email TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                name TEXT,
                password_hash TEXT,
                tries INTEGER NOT NULL DEFAULT 0,
                expires_at TIMESTAMPTZ NOT NULL
            )
        """)
        # Songs that people shared for each mood
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mood_songs (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
                mood TEXT NOT NULL,
                song_key TEXT NOT NULL,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                approved BOOLEAN NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (user_id, mood, song_key)
            )
        """)
        # Spotify playlists that people shared for a mood
        conn.execute("""
            CREATE TABLE IF NOT EXISTS shared_playlists (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
                spotify_id TEXT NOT NULL,
                mood TEXT NOT NULL,
                title TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                show_name BOOLEAN NOT NULL DEFAULT FALSE,
                approved BOOLEAN NOT NULL DEFAULT FALSE,
                songs JSONB,
                songs_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (user_id, spotify_id)
            )
        """)
        # Recent sign up and log in tries, to slow down password guessing
        conn.execute("""
            CREATE TABLE IF NOT EXISTS attempts (
                who TEXT NOT NULL,
                tried_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS attempts_who ON attempts (who, tried_at)")
        # Bring over playlists from the first version of Epochify
        old_table = conn.execute("SELECT to_regclass('playlists')").fetchone()[0]
        if old_table:
            conn.execute("""
                INSERT INTO saved_playlists (key, link, times_requested, created_at)
                SELECT 'week:' || to_char(chart_date, 'YYYY-MM-DD'),
                       link, times_requested, created_at
                FROM playlists
                ON CONFLICT (key) DO NOTHING
            """)


# ---------- Charts ----------

def newest_chart():
    with connect() as conn:
        return conn.execute("SELECT MAX(chart_date) FROM chart_songs").fetchone()[0]


def find_chart_date(day):
    """Return the chart that covers this day, or the newest one we have."""
    with connect() as conn:
        return conn.execute("""
            SELECT COALESCE(
                (SELECT MIN(chart_date) FROM chart_songs WHERE chart_date >= %s),
                (SELECT MAX(chart_date) FROM chart_songs)
            )
        """, (day,)).fetchone()[0]


def week_songs(chart_date):
    """Return (rank, title, artist) for one weekly chart."""
    with connect() as conn:
        return conn.execute("""
            SELECT rank, title, artist
            FROM chart_songs
            WHERE chart_date = %s
            ORDER BY rank, title
        """, (chart_date,)).fetchall()


def top_songs(first_year, last_year, limit):
    """Rank songs over many weeks. #1 earns 100 points and #100 earns 1.

    HAVING keeps only songs that charted outside the Christmas season
    (November to mid January), which removes the yearly holiday songs.
    """
    with connect() as conn:
        return conn.execute("""
            SELECT ROW_NUMBER() OVER (ORDER BY SUM(101 - rank) DESC, title, artist),
                   title, artist
            FROM chart_songs
            WHERE chart_date >= make_date(%s, 1, 1)
              AND chart_date < make_date(%s, 1, 1)
            GROUP BY title, artist
            HAVING BOOL_OR(to_char(chart_date, 'MMDD') BETWEEN '0120' AND '1031')
            ORDER BY 1
            LIMIT %s
        """, (first_year, last_year + 1, limit)).fetchall()


# ---------- Singers ----------

def singer_hits(names, limit=50):
    """Return (rank, title, artist, first_year) for any of these lowercase names."""
    with connect() as conn:
        return conn.execute("""
            SELECT ROW_NUMBER() OVER (ORDER BY points DESC, title), title, artist, first_year
            FROM chart_hits
            WHERE names && %s::text[]
            ORDER BY 1
            LIMIT %s
        """, (names, limit)).fetchall()


def singers_now(limit=24):
    """The biggest names on the Hot 100 over the last 12 months of charts."""
    with connect() as conn:
        rows = conn.execute("""
            SELECT artist
            FROM chart_songs
            WHERE chart_date > (SELECT MAX(chart_date) FROM chart_songs) - 365
              AND to_char(chart_date, 'MMDD') BETWEEN '0120' AND '1031'
              AND artist !~* ' (featuring|&|x|with) |,'
            GROUP BY artist
            ORDER BY SUM(101 - rank) DESC
            LIMIT %s
        """, (limit,)).fetchall()
    return [row[0] for row in rows]


def singers_all_time(limit=24):
    with connect() as conn:
        rows = conn.execute("""
            SELECT artist
            FROM chart_hits
            GROUP BY artist
            ORDER BY SUM(points) DESC
            LIMIT %s
        """, (limit,)).fetchall()
    return [row[0] for row in rows]


# ---------- Playlists ----------

def get_link(key):
    """Return the saved link and count the request, or None if it's new."""
    with connect() as conn:
        row = conn.execute("""
            UPDATE saved_playlists
            SET times_requested = times_requested + 1
            WHERE key = %s
            RETURNING link
        """, (key,)).fetchone()
    return row[0] if row else None


def save_link(key, link):
    with connect() as conn:
        conn.execute("""
            INSERT INTO saved_playlists (key, link)
            VALUES (%s, %s)
            ON CONFLICT (key) DO NOTHING
        """, (key, link))


def playlists_made_today():
    with connect() as conn:
        return conn.execute("""
            SELECT COUNT(*) FROM saved_playlists
            WHERE created_at > NOW() - INTERVAL '24 hours'
        """).fetchone()[0]


def find_playlist(key):
    """Return the link without counting a request."""
    with connect() as conn:
        row = conn.execute(
            "SELECT link FROM saved_playlists WHERE key = %s", (key,)
        ).fetchone()
    return row[0] if row else None


def latest_playlist():
    """The newest playlist Epochify made, for the player on the home page."""
    with connect() as conn:
        row = conn.execute("""
            SELECT link FROM saved_playlists
            WHERE key NOT LIKE 'mine:%' ORDER BY created_at DESC LIMIT 1
        """).fetchone()
    return row[0] if row else None


def popular_weeks():
    with connect() as conn:
        return conn.execute("""
            SELECT substr(key, 6)::date, times_requested
            FROM saved_playlists
            WHERE key LIKE 'week:%'
            ORDER BY times_requested DESC, key
            LIMIT 5
        """).fetchall()


# ---------- Fewer Spotify requests ----------

def get_known_tracks(songs):
    """Return {(title, artist): uri} for the songs we have searched for before."""
    with connect() as conn:
        rows = conn.execute("""
            SELECT title, artist, uri
            FROM known_tracks
            JOIN unnest(%s::text[], %s::text[]) AS wanted (title, artist) USING (title, artist)
        """, ([s[1] for s in songs], [s[2] for s in songs])).fetchall()
    return {(title, artist): uri for title, artist, uri in rows}


def save_known_tracks(found):
    with connect() as conn, conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO known_tracks (title, artist, uri)
            VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING
        """, [(title, artist, uri) for (title, artist), uri in found.items()])


def get_singer_search(key):
    """Return (name, songs, is_fresh), or None if we never searched."""
    with connect() as conn:
        return conn.execute("""
            SELECT name, songs, searched_at > NOW() - INTERVAL '3 days'
            FROM singer_searches
            WHERE key = %s
        """, (key,)).fetchone()


def save_singer_search(key, name, songs):
    with connect() as conn:
        conn.execute("""
            INSERT INTO singer_searches (key, name, songs)
            VALUES (%s, %s, %s)
            ON CONFLICT (key) DO UPDATE
            SET name = EXCLUDED.name, songs = EXCLUDED.songs, searched_at = NOW()
        """, (key, name, json.dumps(songs)))


def pause_seconds():
    """How long Spotify still wants us to wait."""
    with connect() as conn:
        row = conn.execute("""
            SELECT EXTRACT(EPOCH FROM until - NOW())::int FROM spotify_pause WHERE until > NOW()
        """).fetchone()
    return row[0] if row else 0


def set_pause(seconds):
    with connect() as conn:
        conn.execute("""
            INSERT INTO spotify_pause (id, until)
            VALUES (1, NOW() + make_interval(secs => %s))
            ON CONFLICT (id) DO UPDATE SET until = EXCLUDED.until
        """, (seconds,))


# ---------- Listeners ----------

def add_listener(name, mood, label, path):
    """Save a visitor, unless it's a repeat or today's list is full."""
    with connect() as conn:
        conn.execute("DELETE FROM listeners WHERE created_at < NOW() - INTERVAL '30 days'")
        conn.execute("""
            INSERT INTO listeners (name, mood, label, path)
            SELECT %(name)s, %(mood)s, %(label)s, %(path)s
            WHERE NOT EXISTS (
                SELECT 1 FROM listeners
                WHERE name = %(name)s AND path = %(path)s
                  AND created_at > NOW() - INTERVAL '1 hour'
            )
            AND (
                SELECT COUNT(*) FROM listeners
                WHERE created_at > NOW() - INTERVAL '24 hours'
            ) < 300
        """, {"name": name, "mood": mood, "label": label, "path": path})


def recent_listeners():
    with connect() as conn:
        return conn.execute("""
            SELECT name, mood, label, path
            FROM listeners
            ORDER BY id DESC
            LIMIT 5
        """).fetchall()


# ---------- Accounts ----------

def add_user(name, email, password_hash):
    """Return the new user's id, or None if the email is already used."""
    with connect() as conn:
        row = conn.execute("""
            INSERT INTO users (name, email, password_hash)
            VALUES (%s, %s, %s)
            ON CONFLICT (email) DO NOTHING
            RETURNING id
        """, (name, email, password_hash)).fetchone()
    return row[0] if row else None


def find_user(email=None, user_id=None):
    """Return (id, name, email, password_hash, is_owner), or None."""
    with connect() as conn:
        return conn.execute("""
            SELECT id, name, email, password_hash, is_owner
            FROM users WHERE email = %s OR id = %s
        """, (email, user_id)).fetchone()


def set_password(email, password_hash):
    """Save a new password and return the user."""
    with connect() as conn:
        conn.execute("UPDATE users SET password_hash = %s WHERE email = %s", (password_hash, email))
    return find_user(email=email)


def add_code(code_id, purpose, email, code_hash, name=None, password_hash=None):
    """Save a code for 15 minutes, replacing any older one with this id."""
    with connect() as conn:
        conn.execute("DELETE FROM email_codes WHERE expires_at < NOW() - INTERVAL '1 hour'")
        conn.execute("""
            INSERT INTO email_codes (id, purpose, email, code_hash, name, password_hash, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, NOW() + INTERVAL '15 minutes')
        """, (code_id, purpose, email, code_hash, name, password_hash))


def renew_code(code_id, code_hash):
    """Put a new code on a request. Returns (purpose, email), or None."""
    with connect() as conn:
        return conn.execute("""
            UPDATE email_codes
            SET code_hash = %s, tries = 0, expires_at = NOW() + INTERVAL '15 minutes'
            WHERE id = %s RETURNING purpose, email
        """, (code_hash, code_id)).fetchone()


def find_code(code_id, purpose):
    with connect() as conn:
        row = conn.execute(
            "SELECT email FROM email_codes WHERE id = %s AND purpose = %s", (code_id, purpose)
        ).fetchone()
    return row[0] if row else None


def use_code(code_id, purpose, code_hash):
    """Return (email, name, password_hash) if the code is right, or None.

    Each code works once, for 15 minutes and 5 tries.
    """
    with connect() as conn:
        allowed = conn.execute("""
            UPDATE email_codes SET tries = tries + 1
            WHERE id = %s AND purpose = %s AND tries < 5 AND expires_at > NOW()
            RETURNING id
        """, (code_id, purpose)).fetchone()
        if not allowed:
            return None
        return conn.execute("""
            DELETE FROM email_codes WHERE id = %s AND code_hash = %s
            RETURNING email, name, password_hash
        """, (code_id, code_hash)).fetchone()


def delete_user(user_id):
    with connect() as conn:
        conn.execute("DELETE FROM users WHERE id = %s", (user_id,))


def make_owner(email):
    with connect() as conn:
        return conn.execute(
            "UPDATE users SET is_owner = TRUE WHERE email = %s", (email,)
        ).rowcount == 1


def too_many_attempts(who, limit):
    """Count this try, and say whether there were too many in 15 minutes."""
    with connect() as conn:
        conn.execute("DELETE FROM attempts WHERE tried_at < NOW() - INTERVAL '1 day'")
        conn.execute("INSERT INTO attempts (who) VALUES (%s)", (who,))
        count = conn.execute("""
            SELECT COUNT(*) FROM attempts
            WHERE who = %s AND tried_at > NOW() - INTERVAL '15 minutes'
        """, (who,)).fetchone()[0]
    return count > limit


def clear_attempts(who):
    with connect() as conn:
        conn.execute("DELETE FROM attempts WHERE who = %s", (who,))


# ---------- Moods ----------

def match_chart_song(title, artists):
    """Return (title, artist) as the charts spell them, or None."""
    with connect() as conn:
        return conn.execute("""
            SELECT title, artist FROM chart_hits
            WHERE lower(title) = lower(%s) AND names && %s::text[]
            ORDER BY points DESC LIMIT 1
        """, (title, artists)).fetchone()


def suggest_songs(text):
    """Chart songs whose title starts with this text."""
    start = text.replace("\\", "").replace("%", "").replace("_", "")
    with connect() as conn:
        return conn.execute("""
            SELECT title, artist FROM chart_hits
            WHERE title ILIKE %s ORDER BY points DESC LIMIT 6
        """, (start + "%",)).fetchall()


def add_mood_song(user_id, mood, song_key, title, artist, reason, approved):
    """Return "added", "repeat" or "full" (3 songs for each mood)."""
    with connect() as conn:
        conn.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
        keys = [row[0] for row in conn.execute(
            "SELECT song_key FROM mood_songs WHERE user_id = %s AND mood = %s", (user_id, mood)
        )]
        if song_key in keys:
            return "repeat"
        if len(keys) >= 3:
            return "full"
        conn.execute("""
            INSERT INTO mood_songs (user_id, mood, song_key, title, artist, reason, approved)
            VALUES (%s, %s, %s, %s, %s, %s, %s OR EXISTS (
                SELECT 1 FROM mood_songs WHERE song_key = %s AND approved
            ))
        """, (user_id, mood, song_key, title, artist, reason, approved, song_key))
    return "added"


def my_mood_songs(user_id):
    with connect() as conn:
        return conn.execute("""
            SELECT id, mood, title, artist, reason, approved
            FROM mood_songs WHERE user_id = %s ORDER BY id DESC
        """, (user_id,)).fetchall()


def delete_mood_song(user_id, song_id):
    with connect() as conn:
        conn.execute("DELETE FROM mood_songs WHERE id = %s AND user_id = %s", (song_id, user_id))


def mood_board():
    """Return {mood: [(rank, title, artist, people), ...]}, top 10 for each mood."""
    with connect() as conn:
        rows = conn.execute("""
            SELECT mood, place, title, artist, people FROM (
                SELECT mood, MIN(title) AS title, MIN(artist) AS artist, COUNT(*) AS people,
                       ROW_NUMBER() OVER (
                           PARTITION BY mood ORDER BY COUNT(*) DESC, MIN(id)
                       ) AS place
                FROM mood_songs WHERE approved
                GROUP BY mood, song_key
            ) AS ranked
            WHERE place <= 10 ORDER BY mood, place
        """).fetchall()
    board = {}
    for mood, *song in rows:
        board.setdefault(mood, []).append(tuple(song))
    return board


def add_shared_playlist(user_id, spotify_id, mood, title, note, show_name, approved):
    """Return "added", "repeat" or "full" (5 playlists for each person)."""
    with connect() as conn:
        conn.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
        ids = [row[0] for row in conn.execute(
            "SELECT spotify_id FROM shared_playlists WHERE user_id = %s", (user_id,)
        )]
        if spotify_id in ids:
            return "repeat"
        if len(ids) >= 5:
            return "full"
        conn.execute("""
            INSERT INTO shared_playlists (user_id, spotify_id, mood, title, note, show_name, approved)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (user_id, spotify_id, mood, title, note, show_name, approved))
    return "added"


def list_shared_playlists(user_id=None, everything=False):
    """Return (id, mood, title, note, name, approved).

    Visitors get approved playlists, and names only from people who agreed.
    With user_id: that person's own. With everything: all, for the owner.
    """
    with connect() as conn:
        return conn.execute("""
            SELECT p.id, p.mood, p.title, p.note,
                   CASE WHEN p.show_name OR %(everything)s THEN u.name ELSE '' END, p.approved
            FROM shared_playlists p JOIN users u ON u.id = p.user_id
            WHERE %(everything)s OR p.user_id = %(user_id)s
               OR (%(user_id)s::bigint IS NULL AND p.approved)
            ORDER BY CASE WHEN %(everything)s THEN p.approved END, p.id DESC
            LIMIT 200
        """, {"everything": everything, "user_id": user_id}).fetchall()


def get_shared_playlist(playlist_id):
    """Return the playlist as a dictionary, or None."""
    with connect() as conn:
        row = conn.execute("""
            SELECT p.user_id, p.spotify_id, p.mood, p.title, p.note,
                   CASE WHEN p.show_name THEN u.name ELSE '' END,
                   p.approved, p.songs, COALESCE(p.songs_at > NOW() - INTERVAL '3 days', FALSE)
            FROM shared_playlists p JOIN users u ON u.id = p.user_id
            WHERE p.id = %s
        """, (playlist_id,)).fetchone()
    names = ("user_id", "spotify_id", "mood", "title", "note", "name", "approved", "songs", "fresh")
    return dict(zip(names, row)) if row else None


def save_playlist_songs(playlist_id, songs):
    with connect() as conn:
        conn.execute(
            "UPDATE shared_playlists SET songs = %s, songs_at = NOW() WHERE id = %s",
            (json.dumps(songs), playlist_id),
        )


def delete_shared_playlist(user_id, playlist_id):
    with connect() as conn:
        conn.execute("DELETE FROM shared_playlists WHERE id = %s AND user_id = %s", (playlist_id, user_id))


def set_playlist_approved(playlist_id, approved):
    with connect() as conn:
        conn.execute("UPDATE shared_playlists SET approved = %s WHERE id = %s", (approved, playlist_id))


def owner_report():
    """Totals and the latest shares, for the owner's private page."""
    with connect() as conn:
        people = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        totals = dict(conn.execute("SELECT mood, COUNT(*) FROM mood_songs GROUP BY mood").fetchall())
        latest = conn.execute("""
            SELECT m.id, u.name, m.mood, m.title, m.artist, m.reason, m.approved
            FROM mood_songs m JOIN users u ON u.id = m.user_id
            ORDER BY m.approved, m.id DESC LIMIT 200
        """).fetchall()
    return people, totals, latest


def set_approved(song_id, approved):
    """Show or hide a song on the mood board, for everyone who shared it."""
    with connect() as conn:
        conn.execute("""
            UPDATE mood_songs SET approved = %s
            WHERE song_key = (SELECT song_key FROM mood_songs WHERE id = %s)
        """, (approved, song_id))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "owner":
        done = make_owner(sys.argv[2].strip().lower())
        print("Done! This account can open /owner." if done else "No account has that email. Sign up first.")
    else:
        create_tables()
        print("Tables are ready!")
