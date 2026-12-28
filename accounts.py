"""Sign up, log in and mood sharing."""
import hashlib
import hmac
import os
import re
import secrets
from functools import wraps

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import database as db
from epochify import SpotifyBusy, playlist_songs, simple
from mailer import MailProblem, send_mail

pages = Blueprint("accounts", __name__)
NO_MATCH = "That email and password don't match an account. Check them, or sign up if you're new."
# Checked when an email is unknown, so both cases take the same time
FAKE_HASH = generate_password_hash("not a real password")


# ---------- Helpers ----------

def password_mark(password_hash):
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def current_user():
    """Return the logged-in user from the database, or None."""
    if "user" not in g:
        g.user = db.find_user(user_id=session["user_id"]) if "user_id" in session else None
        # Changing the password logs out every other device
        if g.user and session.get("mark") != password_mark(g.user[3]):
            g.user = None
        if g.user is None and "user_id" in session:
            session.clear()
    return g.user


def login_needed(page):
    @wraps(page)
    def check(*args, **options):
        if not current_user():
            flash("Please sign up or log in first.")
            return redirect(url_for("accounts.signup", next=request.path))
        return page(*args, **options)
    return check


def safe_next():
    """Only go to pages on this site after logging in."""
    target = request.args.get("next", "")
    return target if re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9/_-]*", target) else url_for("accounts.share")


def visitor_address():
    # Vercel puts the real address in this header
    return (request.headers.get("x-real-ip") if os.environ.get("VERCEL") else None) or request.remote_addr


def start_session(user):
    session.clear()
    session.permanent = True
    session["user_id"], session["name"], session["mark"] = user[0], user[1], password_mark(user[3])


def password_problem():
    password = request.form.get("password", "")
    if not 8 <= len(password) <= 128:
        return "Your password needs at least 8 characters."
    if password != request.form.get("again"):
        return "The two passwords don't match."


def new_code():
    """Return a 6-digit code and the scrambled version that we save."""
    code = f"{secrets.randbelow(1_000_000):06}"
    return code, scramble(code)


def scramble(code):
    digits = re.sub(r"\D", "", code)
    return hmac.new(current_app.secret_key.encode(), digits.encode(), hashlib.sha256).hexdigest()


def send_code(purpose, email, code):
    """Email a code. Returns an error message, or None if it was sent."""
    if db.too_many_attempts(f"mail:{email}", 4) or db.too_many_attempts("mail:everyone", 60):
        return "Too many codes were requested. Please wait 15 minutes."
    why = {
        "signup": "Enter this code to finish signing up for Epochify:",
        "reset": "Enter this code to choose a new Epochify password:",
    }[purpose]
    try:
        send_mail(email, f"Your Epochify code is {code}", (
            f"{why}\n\n{code}\n\nIt works for 15 minutes. "
            "If you didn't ask for this, you can ignore this email. Never share the code with anyone."
        ))
    except MailProblem as problem:
        current_app.logger.error("Email not sent: %s", problem)
        return "We couldn't send the email right now. Please try again in a few minutes."


def start_code(purpose, email, send=True, **details):
    """Save and send a code. This browser remembers which request is its own."""
    code, code_hash = new_code()
    error = send_code(purpose, email, code) if send else None
    if not error:
        session["code_id"] = secrets.token_urlsafe(16)
        db.add_code(session["code_id"], purpose, email, code_hash, **details)
    return error


def clean(field, limit):
    return " ".join(request.form.get(field, "").split())[:limit]


@pages.before_app_request
def same_site_only():
    """Refuse forms that were sent from another website."""
    origin = request.headers.get("Origin")
    if request.method == "POST" and origin and origin.split("://")[-1] != request.host:
        abort(403)


# ---------- Accounts ----------

@pages.route("/signup", methods=["GET", "POST"])
def signup():
    if current_user():
        return redirect(url_for("accounts.account"))
    error, name, email = None, clean("name", 30), clean("email", 200).lower()
    if request.method == "POST":
        if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            error = "Please enter your name and a valid email."
        elif password_problem():
            error = password_problem()
        elif db.too_many_attempts(f"signup:{visitor_address()}", 10):
            error = "Too many tries. Please wait 15 minutes."
        elif db.find_user(email=email):
            error = "That email already has an account. Please log in instead."
        else:
            password_hash = generate_password_hash(request.form["password"])
            error = start_code("signup", email, name=name, password_hash=password_hash)
            if not error:
                return redirect(url_for("accounts.verify", next=request.args.get("next")))
    return render_template("signup.html", error=error, name=name, email=email)


@pages.route("/verify", methods=["GET", "POST"])
def verify():
    """Check the code from the email, then create the account."""
    code_id = session.get("code_id", "")
    email = db.find_code(code_id, "signup")
    if not email:
        flash("Please sign up again to get a new code.")
        return redirect(url_for("accounts.signup"))
    error = None
    if request.method == "POST":
        details = db.use_code(code_id, "signup", scramble(request.form.get("code", "")))
        if details:
            email, name, password_hash = details
            if db.add_user(name, email, password_hash):
                start_session(db.find_user(email=email))
                return redirect(safe_next())
            flash("That email already has an account. Please log in.")
            return redirect(url_for("accounts.login"))
        error = "That code isn't right, or it has expired. You can ask for a new one."
    return render_template("verify.html", error=error, email=email)


@pages.post("/code/again")
def code_again():
    """Send a new code for the sign up or reset in this browser."""
    code, code_hash = new_code()
    row = db.renew_code(session.get("code_id", ""), code_hash)
    if not row:
        return redirect(url_for("accounts.signup"))
    purpose, email = row
    known = purpose == "signup" or db.find_user(email=email)
    flash((send_code(purpose, email, code) if known else None) or "We sent a new code. The old one no longer works.")
    page = "accounts.verify" if purpose == "signup" else "accounts.reset"
    return redirect(url_for(page, next=request.args.get("next")))


@pages.route("/forgot", methods=["GET", "POST"])
def forgot():
    error, email = None, clean("email", 200).lower()
    if request.method == "POST":
        if not email:
            error = "Please enter your email."
        elif db.too_many_attempts(f"forgot:{visitor_address()}", 10):
            error = "Too many tries. Please wait 15 minutes."
        else:
            # The next page looks the same whether or not the account exists
            error = start_code("reset", email, send=bool(db.find_user(email=email)))
            if not error:
                return redirect(url_for("accounts.reset"))
    return render_template("forgot.html", error=error, email=email)


@pages.route("/reset", methods=["GET", "POST"])
def reset():
    """Check the code from the email, then save the new password."""
    code_id = session.get("code_id", "")
    email = db.find_code(code_id, "reset")
    if not email:
        flash("Please ask for a new code.")
        return redirect(url_for("accounts.forgot"))
    error = None
    if request.method == "POST":
        error = password_problem()
        if not error:
            if db.use_code(code_id, "reset", scramble(request.form.get("code", ""))):
                user = db.set_password(email, generate_password_hash(request.form["password"]))
                if user:
                    db.clear_attempts(f"login:{email}")
                    start_session(user)
                    flash("Your new password is saved. Other devices have been logged out.")
                    return redirect(url_for("accounts.account"))
            error = "That code isn't right, or it has expired. You can ask for a new one."
    return render_template("reset.html", error=error, email=email)


@pages.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("accounts.account"))
    error, email = None, clean("email", 200).lower()
    if request.method == "POST":
        password = request.form.get("password", "")[:128]
        blocked = db.too_many_attempts(f"login:{email}", 8)
        blocked = db.too_many_attempts(f"address:{visitor_address()}", 40) or blocked
        if blocked:
            error = "Too many tries. Please wait 15 minutes."
        else:
            user = db.find_user(email=email)
            if check_password_hash(user[3] if user else FAKE_HASH, password) and user:
                db.clear_attempts(f"login:{email}")
                start_session(user)
                return redirect(safe_next())
            error = NO_MATCH
    return render_template("login.html", error=error, email=email)


@pages.post("/logout")
def logout():
    session.clear()
    return redirect("/")


@pages.route("/account")
@login_needed
def account():
    user = current_user()
    return render_template(
        "account.html", user=user, songs=db.my_mood_songs(user[0]),
        playlists=db.list_shared_playlists(user_id=user[0]), moods=current_app.config["MOODS"]
    )


@pages.post("/account/delete")
@login_needed
def delete_account():
    user = current_user()
    if db.too_many_attempts(f"login:{user[2]}", 8):
        flash("Too many tries. Please wait 15 minutes.")
    elif check_password_hash(user[3], request.form.get("password", "")[:128]):
        db.delete_user(user[0])
        session.clear()
        flash("Your account and everything you shared have been deleted.")
        return redirect(url_for("accounts.signup"))
    else:
        flash("That password isn't right, so nothing was deleted.")
    return redirect(url_for("accounts.account") + "#delete")


# ---------- Moods ----------

def check_song(title, artist):
    """Return (title, artist, known), using our own spelling when we know the song."""
    first = re.split(r"\s+(?:featuring|feat\.?|with|and|x|&)\s+|\s*,\s*", artist.lower())[0]
    match = db.match_chart_song(title, [artist.lower(), first])
    if match:
        return *match, True
    for songs in current_app.config["BOLLYWOOD"].values():
        for _, our_title, our_artist in songs:
            singers = [simple(name) for name in our_artist.split(", ")] + [simple(our_artist)]
            if simple(our_title) == simple(title) and (simple(first) in singers or simple(artist) in singers):
                return our_title, our_artist, True
    return title, artist, False


@pages.route("/moods")
def board():
    return render_template(
        "moods.html", board=db.mood_board(), playlists=db.list_shared_playlists(), moods=current_app.config["MOODS"])


@pages.route("/moods/share", methods=["GET", "POST"])
@login_needed
def share():
    moods = current_app.config["MOODS"]
    # The form's mood wins over the one in the page address
    error, mood = None, request.form.get("mood") or request.args.get("mood", "")
    title, artist, reason = clean("title", 100), clean("artist", 100), clean("reason", 140)
    if request.method == "POST":
        if mood not in moods:
            error = "Please choose a mood."
        elif not simple(title) or not simple(artist):
            error = "Please add the song and the singer."
        else:
            title, artist, known = check_song(title, artist)
            main = re.split(r"\s+(?:Featuring|Feat\.?|With|And|X|&)\s+|\s*,\s*", artist, flags=re.IGNORECASE)[0]
            result = db.add_mood_song(
                current_user()[0], mood, f"{simple(title)}|{simple(main)}", title, artist, reason, known
            )
            if result == "added":
                flash(f"Thank you! {title} is saved." + ("" if known else " It will appear on the mood board after a quick check."))
                return redirect(url_for("accounts.share", mood=mood))
            error = "You already shared that song for this mood." if result == "repeat" else (
                f"You already shared 3 songs for {moods[mood][1]}. Remove one from your account to change it.")
    return render_template(
        "share.html", moods=moods, mood=mood, title=title, artist=artist, reason=reason, error=error
    )


@pages.route("/moods/suggest")
def suggest():
    text = request.args.get("q", "").strip()[:60]
    if len(text) < 2:
        return []
    ours = [
        (title, artist) for songs in current_app.config["BOLLYWOOD"].values()
        for _, title, artist in songs if title.lower().startswith(text.lower())
    ]
    return [{"title": t, "artist": a} for t, a in (ours + db.suggest_songs(text))[:8]]


@pages.post("/moods/remove/<int:song_id>")
@login_needed
def remove(song_id):
    db.delete_mood_song(current_user()[0], song_id)
    return redirect(url_for("accounts.account"))


# ---------- Shared playlists ----------

def playlist_id_from(link):
    """Find the playlist's id in a Spotify link, or return None."""
    match = re.fullmatch(
        r"(?:https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?playlist/|spotify:playlist:)"
        r"([A-Za-z0-9]{22})(?:[/?#].*)?", link.strip()
    )
    return match[1] if match else None


@pages.route("/shared")
def shared():
    return render_template("shared.html", playlists=db.list_shared_playlists(), moods=current_app.config["MOODS"])


@pages.route("/shared/new", methods=["GET", "POST"])
@login_needed
def share_playlist():
    moods, user = current_app.config["MOODS"], current_user()
    error, mood = None, request.form.get("mood") or request.args.get("mood", "")
    link, title, note = clean("link", 300), clean("title", 60), clean("note", 140)
    if request.method == "POST":
        spotify_id = playlist_id_from(link)
        if mood not in moods:
            error = "Please choose a mood."
        elif not spotify_id:
            error = "Please paste a full Spotify playlist link, like https://open.spotify.com/playlist/..."
        elif not simple(title):
            error = "Please give your playlist a name."
        else:
            result = db.add_shared_playlist(
                user[0], spotify_id, mood, title, note, request.form.get("show_name") == "yes", user[4]
            )
            if result == "added":
                flash(f"Thank you! {title} is saved." + (
                    "" if user[4] else " Everyone will see it after a quick check."))
                return redirect(url_for("accounts.account") + "#playlists")
            error = "You already shared that playlist." if result == "repeat" else (
                "You already shared 5 playlists. Remove one from your account to add another.")
    return render_template(
        "share_playlist.html", moods=moods, mood=mood, link=link, title=title, note=note, error=error
    )


@pages.route("/shared/<int:playlist_id>")
def shared_playlist(playlist_id):
    playlist = db.get_shared_playlist(playlist_id)
    user = current_user()
    # Before it's approved, only its owner and the site's owner can open it
    if not playlist or not (playlist["approved"] or (user and (user[4] or user[0] == playlist["user_id"]))):
        abort(404)
    songs, problem = playlist["songs"] or [], None
    if not playlist["fresh"]:
        try:
            songs = playlist_songs(playlist["spotify_id"])
            db.save_playlist_songs(playlist_id, songs)
        except SpotifyBusy as busy:
            problem = f"Spotify is limiting new requests. Please try again in about {busy.wait}."
        except Exception:
            current_app.logger.exception("Could not read a shared playlist")
            problem = "Epochify couldn't read this list. The playlist may be private."
    return render_template(
        "shared_playlist.html", playlist=playlist, songs=songs, problem=problem,
        mood=current_app.config["MOODS"][playlist["mood"]],
    )


@pages.post("/shared/remove/<int:playlist_id>")
@login_needed
def remove_playlist(playlist_id):
    db.delete_shared_playlist(current_user()[0], playlist_id)
    return redirect(url_for("accounts.account") + "#playlists")


# ---------- The owner's private page ----------

@pages.route("/owner", methods=["GET", "POST"])
def owner():
    user = current_user()
    if not user or not user[4]:
        abort(404)
    if request.method == "POST":
        number, show = request.form.get("id", type=int), request.form.get("show") == "yes"
        if request.form.get("kind") == "playlist":
            db.set_playlist_approved(number, show)
            return redirect(url_for("accounts.owner") + "#playlists")
        db.set_approved(number, show)
        return redirect(url_for("accounts.owner") + "#shared")
    people, totals, latest = db.owner_report()
    return render_template(
        "owner.html", people=people, totals=totals, latest=latest,
        playlists=db.list_shared_playlists(everything=True), moods=current_app.config["MOODS"]
    )
