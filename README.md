# Poster Manager

Tracks movie poster inventory for a theater: which posters you have, how many, and where each movie is in its run.
Crew poster requests are built in (see "What's built").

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

## Troubleshooting

**Settings or accounts disappear when the container restarts.** The settings and data folders aren't saved outside the container.
Managers see a red warning on every page when that is the case, and Settings shows where the data really is.

1. Make sure both folder lines are under `volumes:`. Lines under `environment:` are silently treated as settings, not folders,
   and nothing is saved. A correct example, using the published image:

   ```yaml
   services:
     posters:
       image: ghcr.io/your-name/poster-manager:main
       restart: unless-stopped
       ports:
         - "8010:8000"
       environment:
         - TZ=America/New_York
       volumes:
         - ./data/posters:/config
         - ./data/postersdata:/data
   ```
2. Extract the zip first and run Docker from the extracted folder. Don't run it from inside the zip.
3. Start it with `docker compose up -d` (or `docker compose up --build`) from the folder that holds `docker-compose.yml`.
   After that, `config` and `data` folders should appear next to that file, and `config.json` appears inside `config` after first start.
   Don't start it with Docker Desktop's Run button on the image, or from a different compose file: those don't use the
   `./config:/config` and `./data:/data` lines.
4. If you use Portainer, Synology Container Manager or similar, relative paths like `./data` may point somewhere
   unexpected. Replace `./data:/data` with a full path to a folder you choose (on Windows, for example
   `C:/Users/you/poster-data:/data`).
5. On Windows, Docker Desktop must be allowed to use the drive the folder is on (Docker Desktop, Settings,
   Resources, File sharing, or use the WSL 2 backend), and the folder shouldn't be on a network drive.

Useful checks:
- `docker compose logs posters` shows "[poster-manager] settings folder ..." and "data folder ..." lines saying whether
  `/config` and `/data` are writable and connected to folders on your computer.
- `docker compose config` prints the compose file as Docker reads it, and reports typos.
- `docker compose down` keeps your data. Only deleting the `config` and `data` folders removes it.

## Backups

Everything lives in two folders next to `docker-compose.yml`: `config/` (settings and the login key) and `data/` (the database and saved pictures). Copy both to back up; put them back to restore.
Stop the app first for the safest copy.

## Settings file

Everything you set in the app (TMDB key, area names, label timing, planner numbers) is saved in `config/config.json`,
a plain text file in the settings folder (`/config` in Docker). It is created on first start. Updating from an earlier version moves an existing `config.json` and login key over from the data folder automatically. To edit it by hand, stop the app first, keep the
quotes and commas, then start it again; if the file has a typo the Settings page says so and the app uses the defaults.
Delete the file to go back to the defaults. It can contain your TMDB key, so don't post it anywhere.
Installs from earlier versions carry their saved settings over automatically.

## Poster pictures

Managers can paste an image link on any poster variant. The app downloads the picture and keeps its own copy in
`data/images/` (so it still shows if the other website changes or goes offline). A copy is deleted automatically when
the variant or its movie is deleted, or when the picture is replaced or removed; if two variants use the same picture,
it stays until both are gone. The pictures are in `data/images/`, which is part of your backup.

Because the server fetches whatever address a manager types, it only accepts JPEG, PNG, GIF and WebP pictures up to 8 MB,
only the standard web ports, and refuses links to private addresses on your own network. If your pictures live on
something at home (a NAS, say), open `config/config.json`, set `"allow_private_image_hosts"` to `true`, and restart.

## What's built

- Manager and crew logins; managers create accounts and reset passwords; new people choose their own password at first sign-in
- First-run setup wizard, and a Settings page for managers (TMDB key, poster cases)
- Poster cases: how many inside and outdoor cases you have, an editable name for each area, and a nickname for each case (all under Settings)
- Weekly layout planner: suggests every case for the week, lets managers edit any case by hand, warns when the plan needs more copies than are in stock, and locks the week when it looks right
- A fixed 1 to 5 star traffic rating for each inside case, set by an admin in Settings (it stays as set until changed); the planner puts the most anticipated titles in the highest-rated cases
- Crew can ask for a title that is not in inventory (nothing is added to inventory; managers see it under Active requests). Only managers add titles.
- Crew poster requests: anyone can ask for a poster and pick a specific design by its saved picture (or any design), each movie has a separate line for one-sheets and for standees, lines are first come, first served (ordered only by when each person asked), people past the number of copies in stock are shown as short, and a manager marks a poster as given (which takes one copy out of stock; Undo puts it back)
- Movie search through TMDB, or add by hand
- Poster variants per movie (one-sheet or standee), +/- counts, exact counts, "leave out of case rotation"
- An optional picture per variant: a manager pastes the web address of a picture of that design, the app saves a copy on the server, and the picture shows on the movie page and in the weekly layout. The copy is kept until that poster is deleted or its picture is changed
- Run status per movie (later release, upcoming, showing, leaving soon, pull now) and an Awaiting stock list
- Activity log of who changed what

Not built yet: live sync between devices, home-screen install.

## Where things live

| To change... | Edit |
|---|---|
| What a page looks like | `app/templates/*.html` |
| Colors and spacing | `app/static/style.css` |
| When "upcoming" / "leaving soon" start | the two numbers at the top of `app/status.py` |
| What a page does | `app/main.py` |
| Database layout | `app/schema.sql` |
| When "upcoming" / "leaving soon" start, and how the planner weighs titles | Settings, or the numbers in `config/config.json` |
| The planner's ranking rules (not just its numbers) | `app/planner.py` |
| Starting case counts offered by the wizard | `DEFAULT_COUNTS` in `app/cases.py` |
| Settings saved in the app (TMDB key, area names, label timing, planner numbers) | `config/config.json` |

## Before putting it on the internet

This is a test build. Keep it on your home or theater network until these are added: HTTPS (via a reverse proxy),
limits on repeated wrong-password attempts, and a backup routine.
