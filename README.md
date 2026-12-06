# Poster Manager

Tracks movie poster inventory for a theater: which posters you have, how many, and where each movie is in its run.
Poster case planning and crew poster requests are the next steps (see "What's built").

Written in Python with plain web pages. There is no build step and no JavaScript framework, so changing a page means editing one `.html` file.

## Run it

1. Install Docker Desktop (or Docker on your server/NAS).
2. Optional: copy `.env.example` to `.env` to set your time zone.
3. Start it:

   ```
   docker compose up --build
   ```
4. Open http://localhost:8000. A three-step setup wizard runs on the first visit:
   create the manager account, paste your free TMDB key (https://www.themoviedb.org/settings/api)
   to turn on movie search, then say how many poster cases you have. Steps 2 and 3 can be skipped
   and done later under Settings; without a key you type movies in.
   To use it from phones on your network, open `http://<that computer's address>:8000` instead.

Stop with Ctrl+C. To run it in the background: `docker compose up -d`.

## Run the automated checks

```
docker compose --profile test run --rm test
```

Everything should pass. If anything fails after you change something, the failing test names what broke.

## Backups

All data is in the `data/` folder next to `docker-compose.yml`. Copy that folder to back up; put it back to restore.
Stop the app first for the safest copy.

## What's built

- Manager and crew logins; managers create accounts and reset passwords; new people choose their own password at first sign-in
- First-run setup wizard, and a Settings page for managers (TMDB key, poster cases)
- Poster cases: how many inside and outdoor cases you have, an editable name for each area, and a nickname for each case (all under Settings)
- Movie search through TMDB, or add by hand
- Poster variants per movie (one-sheet or bus shelter), +/- counts, exact counts, "leave out of case rotation"
- Run status per movie (later release, upcoming, showing, leaving soon, pull now) and an Awaiting stock list
- Activity log of who changed what

Not built yet: weekly case layouts, crew poster requests, live sync between devices, home-screen install.

## Where things live

| To change... | Edit |
|---|---|
| What a page looks like | `app/templates/*.html` |
| Colors and spacing | `app/static/style.css` |
| When "upcoming" / "leaving soon" start | the two numbers at the top of `app/status.py` |
| What a page does | `app/main.py` |
| Database layout | `app/schema.sql` |
| Starting case counts offered by the wizard | `DEFAULT_COUNTS` in `app/cases.py` |
| Settings saved in the app (like the TMDB key) | the `settings` table in `data/posters.db` |

## Before putting it on the internet

This is a test build. Keep it on your home or theater network until these are added: HTTPS (via a reverse proxy),
limits on repeated wrong-password attempts, and a backup routine.
