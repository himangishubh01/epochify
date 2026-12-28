<div align="center">

[![Epochify: what was playing the week you were born?](docs/banner.png)](https://epochify.vercel.app)

### [▶ Try it live: epochify.vercel.app](https://epochify.vercel.app)

![Python](https://img.shields.io/badge/Python-3.11+-ff7aa8?style=for-the-badge&logo=python&logoColor=white&labelColor=170a35)
![Flask](https://img.shields.io/badge/Flask-3-bfa3ff?style=for-the-badge&logo=flask&logoColor=white&labelColor=170a35)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon-7cc4ff?style=for-the-badge&logo=postgresql&logoColor=white&labelColor=170a35)
![Spotify API](https://img.shields.io/badge/Spotify-Web_API-5fd3bc?style=for-the-badge&logo=spotify&logoColor=white&labelColor=170a35)
![Vercel](https://img.shields.io/badge/Live_on-Vercel-c8f169?style=for-the-badge&logo=vercel&logoColor=white&labelColor=170a35)

**Pick any date since 1958, see that week's Hot 100, and turn it into a Spotify playlist.**

[What you can do](#-what-you-can-do) · [How it's built](#%EF%B8%8F-how-its-built) · [Run it yourself](#-run-it-yourself) · [Credits](#-credits)

![A tour of Epochify: the home page, an era, a singer, Bollywood mode and the mood board](docs/demo.gif)

</div>

## 🎧 What you can do

| | |
|---|---|
| 📅 **Travel in time** | Weekly charts from 1958 to today, plus the top songs of any year or era |
| 🎬 **Bollywood mode** | Hand-picked Hindi film songs from the 1960s to the 2020s |
| 🎤 **Find a singer** | Hot 100 hits from the database, or songs from Spotify search |
| ➕ **Build a playlist** | Add songs from any page and create the playlist in Spotify |
| 💜 **Share by mood** | Tell others what you play when you're happy, sad, nostalgic or overwhelmed |
| 🧭 **Find your era** | A short quiz, and a card you can save and share |

### Every era has its own colour

![The 80s page in pink, with a banner, a song table and a share card](docs/era.png)

### It works on phones too

![Four phone screens: home, the 90s, picking an era, and moods](docs/phones.png)

## 🛠️ How it's built

| Part | Tool |
|---|---|
| Backend | Python, Flask |
| Database | PostgreSQL on Neon |
| Music | Spotify Web API, through Spotipy |
| Pages | Jinja, HTML, CSS and plain JavaScript |
| Email codes | Gmail SMTP |
| Hosting | Vercel, updated on every push |

A few details I'm happy with:

- Over 350,000 chart rows are loaded with `COPY` and ranked with SQL window functions.
- Every date maps to its chart week, so one playlist is shared by everyone who picks that week.
- Songs found on Spotify are remembered, so repeat playlists need far fewer requests. When Spotify asks the app to slow down, it waits and tells the visitor.
- Passwords are hashed, email codes expire after 15 minutes, and repeated login attempts are blocked.

## 🚀 Run it yourself

You need Python 3.11 or newer, a [Neon](https://neon.com) database and a [Spotify developer app](https://developer.spotify.com/dashboard) with the redirect URI `http://127.0.0.1:8888/callback`.

1. Install the packages:

   ```
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill in your own values. The file explains where each one comes from.

3. Create the tables and load the charts:

   ```
   python database.py
   python import_charts.py
   ```

4. Start the site and open http://127.0.0.1:5000:

   ```
   python app.py
   ```

Run `python import_charts.py` again whenever you want the newest charts.

<details>
<summary><b>📁 What each file does</b></summary>

| File | What it does |
|---|---|
| `app.py` | Pages for dates, years, eras, singers and playlists |
| `accounts.py` | Sign up, log in, moods and shared playlists |
| `database.py` | All the SQL |
| `epochify.py` | Everything that talks to Spotify |
| `mailer.py` | Sends the email codes |
| `import_charts.py` | Loads the chart history |
| `bollywood.csv`, `hindi_singers.txt` | Lists you can edit |
| `main.py` | The first version: a script that scrapes one chart and makes one playlist |

</details>

## 🙏 Credits

- Chart history from [utdata/rwd-billboard-data](https://github.com/utdata/rwd-billboard-data) (MIT). The Hot 100 is Billboard's chart.
- The first script came from the "Musical Time Machine" exercise in a Python course. The website, database, accounts and mood features were added afterwards, with help from Claude.

This is a personal, non-commercial learning project. It isn't affiliated with Spotify, YouTube or Billboard.
