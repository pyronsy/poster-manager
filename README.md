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
- Archive tab: a title past its pull date is moved out of the inventory automatically when it has no posters in stock, or has posters but no waiting request and no given poster still to confirm. Managers can archive a title by hand or bring one back (a title brought back is left alone until it is archived again). The Archive tab is for managers only. Archived titles are hidden from the inventory and the layout planner, but crew can still request any title. A request for a title that is pulled or past its release date with none in stock gets a notice that management may void it, and a line longer than the stock gets a first-come-first-served notice. A manager can close a waiting request as "No stock remaining" on Active requests; the person sees an apology in their notifications. Who gets a poster: as many people as there are copies in stock are guaranteed one, counted from the front of the line as if everyone had asked for any design, and everyone after that is Short. People who asked for a specific design are given it first; people who asked for any design then get what is left, and their Mark as given list only offers the designs that still have copies. If someone inside that guaranteed group picked a design that has run out, they are told to change their design (they keep their place) or cancel; cancelling lets the next person in line in. A person can only switch to a design that has more copies than people already asking for it by name, and keeps their place when they switch. A request cancelled and asked for again within 30 minutes gets its old place back; after that it goes to the back of the line. Asking for a design that more people have chosen than there are copies shows the first-come-first-served notice. Managers can void a waiting request from Active requests when that kind of poster was never in inventory (tracked from now on, and rebuilt from current counts and given posters for older data)
- Weekly layout planner (**one-sheets only** by default, and a title that also has a standee, bus shelter or banner in stock is left out of the automatic suggestion (you can still pick its one-sheet by hand). To include those titles, tick "Include titles that also have Standees, Bus Shelters and Banners" when suggesting; it is off unless you tick it, is remembered for that week's layout, and a title's one-sheet is still used before its standee): suggests every case for the week, lets managers edit any case by hand, warns when the plan needs more copies than are in stock, and locks the week when it looks right
- A fixed 1 to 5 star traffic rating for each inside case, set by an admin in Settings (it stays as set until changed); the planner puts the most anticipated titles in the highest-rated cases
- Crew can ask for a title that is not in inventory (nothing is added to inventory; managers see it under Active requests). Only managers add titles.
- Crew poster requests: anyone can ask for a poster and pick a specific design by its saved picture (or any design), each movie has a separate line for each kind of poster (one-sheet, standee, bus shelter, banner), lines are first come, first served (ordered only by when each person asked), people past the number of copies in stock are shown as short, and a manager marks a poster as given (which takes one copy out of stock; Undo puts it back)
- Movie search through TMDB, add by photo of the poster (Google Cloud Vision), or add by hand
- Poster variants per movie (one-sheet, standee, bus shelter or banner; "non one-sheets" in the layout option means all the others), +/- counts, exact counts, "leave out of case rotation"
- An optional picture per variant: a manager pastes the web address of a picture of that design, the app saves a copy on the server, and the picture shows on the movie page and in the weekly layout. The copy is kept until that poster is deleted or its picture is changed
- Run status per movie (later release, upcoming, showing, leaving soon, pull now) and an Awaiting stock list
- Activity log of who changed what

Not built yet: live sync between devices, home-screen install.

## Profile

Everyone, including admins, can change the name shown to the crew on their **profile** page (the bell's neighbour at the top
right). The username used to sign in doesn't change. Admins and managers can still see it on the Crew page. Name changes are
recorded in the activity log. Password and (for admins) email changes are on the same page.

## Page design

Everyone has a **Design** link at the top right (next to their name) for their own page design. Admins also get **Page design and branding** under Settings for the site-wide default, which is all the sign-in page uses.

- **Live preview:** the Design pages show a sample (text, buttons, a table and the section order) that changes as you pick options, and the page itself changes too. Nothing is saved until you press Save.
- **Look and feel:** light, dark or match the device; a colour theme (seven themes inspired by theatre chains such as AMC, Regal, Cinemark, Marcus, Alamo Drafthouse, Cineplex and Landmark, or any custom accent colour; they are rough approximations picked by eye, not official brand colours, and the chains aren't connected to this app); text size (small to extra large); spacing (compact, normal, roomy).
- **Page layout:** page width (narrow to full width), tables or cards everywhere (phones always get cards), and hiding the Poster, Design, Asked, Person or Given columns in tables.
- **Sections:** on Active requests, Request a Poster and a movie's page, each section can be moved up or down and hidden. Hidden sections are only hidden; nothing is removed.
- **Branding (admins):** the name shown in the top bar and a logo (PNG, JPEG, GIF or WebP up to 512 KB; SVG is refused).
- **Two levels:** the site design is the default. A person's own choices override it option by option ("Use the site's" leaves an option alone). An admin can turn personal page design off so everyone sees the site design.

- **Layout weeks run Friday to Thursday** so they line up with release dates. Layouts saved with Monday weeks are moved to the Friday of the same calendar week automatically.
- **Archive shows every request** for each archived title: given out (and whether it was received), short (no stock remaining, voided, or still waiting with nothing to give), and cancelled.

## Fix title link

On **Active requests** (managers), a title with no TMDB link shows **Fix title link**. It searches TMDB again and links the right page. For a title in inventory, nothing about the requests changes. For a title not in inventory, every waiting request typed in with that title is linked, each keeping its original date and place in line, and if the page is already in inventory they become normal requests there at their original times. A title not in inventory can also be connected to a title that is, by choosing it from the inventory list on the same page (useful when the spelling differs); the requests keep their original times and place in line.

## Notifications and confirming receipt

- Everyone has a **Notifications** bell (🔔) at the top right, next to their name. A number on it shows how many things are waiting. The number is **red** when a poster has been given to you and you haven't accepted it yet, and amber when posters are only ready to pick up.
- **Ready for you:** when a person is far enough up the line to get a copy and the movie's pull date has come, the poster shows
  here as ready, so they know to ask a manager for it.
- **Confirm you received it:** after a manager marks a poster as given, it shows here with an **Accept, I received it** button.
  Until the person accepts, it stays on their Request a Poster list and under "Given, waiting for the person to confirm" on
  **Active requests**, where a manager can still Undo it.
- **Accepting moves the request to Request History**, which is now the archive of confirmed requests. A confirmed request can't be undone.
- Posters given before this feature existed were archived automatically when the app was upgraded.
- Notifications are shown in the app only. Nothing is emailed.

## Giving posters out, and pull dates

- **Active requests are in three groups** (managers): 1) pulled titles waiting for distribution, 2) other titles in inventory, 3) titles not in inventory. Titles given out and waiting for the person to accept are listed after them.
- **Posters are only given on or after the movie's pull date.** On **Active requests**, a movie whose pull date is
  in the future, or not set, shows "Can't be given yet" instead of the **Mark as given** button, and the server refuses the
  request too. There is no override: change the pull date on the movie page if it is wrong.
- **Pull dates fill in by themselves from the layouts.** When a title has opened (its opening date has come) and has no pull
  date, and it was on a **locked** weekly layout but is not on the next locked week's layout, its pull date is set to
  the Friday of that next week, as long as that is on or after its opening date. The activity log records each automatic change.
  Dates set by hand are never replaced. Draft (unlocked) layouts are ignored, so lock each week's layout.
- The update runs when the inventory, Active requests or the layout lock is used, and when the app starts. It only looks at
  weeks that have already started, and it needs a locked layout for the week the title dropped off.

## Entering requests for other people, and older requests

- **Admins only** can add a request on behalf of someone else (to stop line-jumping or padding a line): on the request page for a
  movie, pick the person from **Add someone to the line**, or choose **Request for** on the "title not in inventory" page.
  Managers and crew can only ask for themselves, and the server refuses anything else.
- **Admins only** can also fill in **Date it was really asked** and, optionally, **Time of day**. Use it to enter requests made on paper or by
  message before the app was in use. That date, not today's, sets the request's place in line, so earlier asks come first.
  Leave the time blank and the request gets the current time of day, so two old requests entered for the same date keep the order you entered them. Times are the server's local time. Dates in the future or before the year 2000 are refused.
- A dated request for a title that isn't in inventory keeps its date when the title is later added.
- Every entry is recorded in the activity log, including the date given.
- People who are inactive or waiting to be verified can't be chosen.

## Add a movie by photo

On **Add a movie**, managers press **Add by photo of the poster** and take (or choose) a picture of a poster. The app sends
it to Google Cloud Vision's web detection (reverse image search), turns what Google says it is into guesses at the title, looks those
up in TMDB, and shows the best matches. The manager picks the right one, enters how many copies they have, and it is added. Nothing is added without that choice.
The picture link Google matched is also kept: the app downloads it (the same safety checks as pasted links) and saves it on a
poster design called **From photo** with that many copies. If the first link fails it tries up to two more. If none can be saved, the
movie and design are still added, with a message saying no picture was saved. Photographing a poster whose picture is already on a design
adds the copies to that design instead of making a second one. Rename the design on the movie page.

Step-by-step setup is in [docs/GOOGLE-VISION.md](docs/GOOGLE-VISION.md). In short (an admin does this once, under **Settings, Photo search**):
1. In Google Cloud, create or pick a project, enable the **Cloud Vision API**, and turn on billing (Google requires it, even though the first 1,000 searches a month are free).
2. Create an **API key** (APIs & Services, Credentials) and restrict it to the Cloud Vision API.
3. Paste the key in Settings. Also set the monthly limit (900 by default), so the app stops before the free allowance runs out.
   Check Google's current prices at https://cloud.google.com/vision/pricing.

Notes: each photo uses one search, even when Google finds nothing. The count is by calendar month (UTC). Photos are sent to Google
and are not kept by this app. On phones the page shrinks big photos before sending. The key is saved in `config.json`, or you can set
`GOOGLE_VISION_API_KEY` in the environment. TMDB is still needed for the matching step.

## Creating accounts

- **Self sign-up:** the sign-in page links to **Create a crew account**. The person picks a username and password, but the
  account is **unverified**: it can't sign in until a manager or admin presses **Verify** on the Crew page (or **Reject**
  to remove it). Unverified accounts are deleted automatically after 7 days.
- **Limit:** at most 25 unverified accounts can wait at once. When the list is full, the sign-up page says so, and only a
  manager or admin can add people (verifying or rejecting someone frees a place).
- Verified crew can browse and request posters; they can't open Crew, Settings or the manager pages. Managers and admins are
  created by an admin (Crew page, or by changing a crew member's role). Accounts made by hand are verified from the start.
- Admins can turn self sign-up off under **Settings, Self sign-up**.

## Locked accounts and password resets

- **3 wrong passwords lock an account.** Counting is per account and resets after a good sign-in. A locked account can't
  sign in, even with the right password, until it is unlocked.
- **Crew and managers:** an admin opens **Crew**, sees a *Locked* tag, and presses **Unlock and reset password**. That shows
  a temporary password, which the person replaces at their next sign-in. Managers can't unlock.
- **Admins:** every admin must have an email address (asked at first-time setup and when you create an admin; add it on your profile if
  you started before this existed). When an admin is locked, a one-hour, one-time reset link is emailed to them
  (at most one every 5 minutes). The link opens a page where they choose a new password, which also unlocks the account.
- **Email server:** first-time setup has an optional *Email server* section, and Settings has an **Email for password resets**
  section. Enter the web address people use for the site (reset links are built from it, not from whatever address a
  visitor typed), the SMTP server, port, connection type, username, password and the "from" address. A test email goes to
  you when you save. The password is kept in `config.json`; keep that file private.
- **No email server, or can't reach the inbox?** On the server run
  `docker compose exec posters python -m app.unlock <username>`. It unlocks the account and prints a
  temporary password. This is the "Locked out" route.
- Anyone who knows a username can lock that account by guessing wrong passwords on purpose. That is the
  price of locking; the person gets back in with the steps above.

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

To reach it from outside your network, follow [docs/REMOTE-ACCESS.md](docs/REMOTE-ACCESS.md). This is still a test build, so read its security notes first. Still missing: HTTPS (via a reverse proxy),
and a backup routine.
