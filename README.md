# Poster Manager

Tracks movie poster inventory for a theater: which posters you have, how many, and where each movie is in its run.
Crew poster requests are the next step (see "What's built").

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

All data is in the `data/` folder next to `docker-compose.yml` (the database and `config.json`). Copy that folder to back up; put it back to restore.
Stop the app first for the safest copy.

## Settings file

Everything you set in the app (TMDB key, area names, label timing, planner numbers) is saved in `data/config.json`,
a plain text file next to the database. It is created on first start. To edit it by hand, stop the app first, keep the
quotes and commas, then start it again; if the file has a typo the Settings page says so and the app uses the defaults.
Delete the file to go back to the defaults. It can contain your TMDB key, so don't post it anywhere.
Installs from earlier versions carry their saved settings over automatically.

## Poster pictures

Managers can paste an image link on any poster variant. The app downloads the picture and keeps its own copy in
`data/images/` (so it still shows if the other website changes or goes offline). A copy is deleted automatically when
the variant or its movie is deleted, or when the picture is replaced or removed; if two variants use the same picture,
it stays until both are gone. The `data/images/` folder is part of your backup.

Because the server fetches whatever address a manager types, it only accepts JPEG, PNG, GIF and WebP pictures up to 8 MB,
only the standard web ports, and refuses links to private addresses on your own network. If your pictures live on
something at home (a NAS, say), open `data/config.json`, set `"allow_private_image_hosts"` to `true`, and restart.

## What's built

- Manager and crew logins; managers create accounts and reset passwords; new people choose their own password at first sign-in
- First-run setup wizard, and a Settings page for managers (TMDB key, poster cases)
- Poster cases: how many inside and outdoor cases you have, an editable name for each area, and a nickname for each case (all under Settings)
- Weekly layout planner: suggests every case for the week, lets managers edit any case by hand, warns when the plan needs more copies than are in stock, and locks the week when it looks right
- Staff star ratings (1 to 5) of each inside case's traffic; the planner puts the most anticipated titles in the highest-rated cases
- Movie search through TMDB, or add by hand
- Poster variants per movie (one-sheet or bus shelter), +/- counts, exact counts, "leave out of case rotation"
- An optional picture per variant: a manager pastes the web address of a picture of that design, the app saves a copy on the server, and the picture shows on the movie page and in the weekly layout. The copy is kept until that poster is deleted or its picture is changed
- Run status per movie (later release, upcoming, showing, leaving soon, pull now) and an Awaiting stock list
- Activity log of who changed what

Not built yet: crew poster requests, live sync between devices, home-screen install.

## Where things live

| To change... | Edit |
|---|---|
| What a page looks like | `app/templates/*.html` |
| Colors and spacing | `app/static/style.css` |
| When "upcoming" / "leaving soon" start | the two numbers at the top of `app/status.py` |
| What a page does | `app/main.py` |
| Database layout | `app/schema.sql` |
| When "upcoming" / "leaving soon" start, and how the planner weighs titles | Settings, or the numbers in `data/config.json` |
| The planner's ranking rules (not just its numbers) | `app/planner.py` |
| Starting case counts offered by the wizard | `DEFAULT_COUNTS` in `app/cases.py` |
| Settings saved in the app (TMDB key, area names, label timing, planner numbers) | `data/config.json` |

## Before putting it on the internet

This is a test build. Keep it on your home or theater network until these are added: HTTPS (via a reverse proxy),
limits on repeated wrong-password attempts, and a backup routine.
