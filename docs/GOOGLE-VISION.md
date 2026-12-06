# Setting up Google Cloud Vision for "Add by photo"

"Add by photo" sends a picture of a poster to Google Cloud Vision's **web detection** (reverse image search). To use it you need
a Google Cloud account, a project with the Cloud Vision API turned on, and an **API key** to paste into the app.

Google changes its console now and then, so a button may be named a little differently. The steps stay the same.
Prices and free allowances are Google's and can change: check <https://cloud.google.com/vision/pricing> before you start.
At last check the first 1,000 web-detection searches each month were free.

**What you need:** a Google account, a credit or debit card (Google requires billing to be turned on even for the free allowance),
and about 10 minutes. The card is only charged if you go past the free allowance.

## 1. Create a project

1. Go to <https://console.cloud.google.com> and sign in.
2. Accept the terms if it asks.
3. Click the project picker at the top (it may say "Select a project" or show a project name), then **New project**.
4. Name it something like `poster-manager` and click **Create**. Make sure it is the selected project afterwards.

## 2. Turn on billing

The Vision API refuses requests until the project has a billing account.

1. Open the menu (three lines, top left), then **Billing**.
2. Click **Link a billing account** (or **Create account** if it is your first), and follow the prompts to add a card.
   New accounts may get a free trial credit as well.
3. Make sure your `poster-manager` project is linked to that billing account.

## 3. Set a budget alert (recommended)

This emails you if spending ever starts. The app's own monthly limit is the real guard, and this is a second one.

1. **Billing**, then **Budgets & alerts**, then **Create budget**.
2. Name it, choose your project, and set a small amount such as `$5`.
3. Keep the default alert thresholds and save.

## 4. Enable the Cloud Vision API

1. Menu, then **APIs & Services**, then **Library**.
2. Search for **Cloud Vision API**, open it, and click **Enable**.

## 5. Create the API key

1. Menu, then **APIs & Services**, then **Credentials**.
2. Click **Create credentials**, then **API key**.
3. A key appears (it starts with `AIza`). Copy it and keep it private. Anyone with it can spend your allowance.

## 6. Restrict the key (strongly recommended)

An unrestricted key works for every Google service on the project. Restrict it so a leaked key can only do this one job.

1. On the Credentials page, click the key's name (or **Edit API key**).
2. Under **API restrictions**, choose **Restrict key**, tick **Cloud Vision API**, and save.
3. Optional: under **Application restrictions**, choose **IP addresses** and enter the public IP address of the server running
   the app. Only needed if your address doesn't change. Skip this if your home IP changes often, or the key will stop working
   when it does.

Changes can take a few minutes to take effect.

## 7. Give the key to the app

1. Sign in to Poster Manager as an **admin** and open **Settings**, then **Photo search (Google Cloud Vision)**.
2. Paste the key into **Google Cloud Vision key**.
3. Set **Photo searches allowed per month**. The default is **900**, which keeps you under the 1,000 free searches.
4. Click **Save**.

The app shows "N of 900 used this month" on the same page and on the **Add by photo** page. Each photo counts one search, even if
Google finds nothing. The count restarts each calendar month (UTC). Google's own month may not line up exactly,
so leave some room under 1,000.

You can also set the key outside the app, in `.env` or the compose file, as `GOOGLE_VISION_API_KEY`. A key saved in Settings
takes priority. The TMDB key is also needed: photo search uses it to turn Google's guesses into real movies.

## 8. Try it

On a phone or computer, open **Inventory**, then **Add a movie**, then **Add by photo of the poster**, and photograph or choose a clear,
straight-on picture of a whole poster. Pick the right match from the list. It is added with the matched picture, saved on a design
called "From photo".

### Optional: test the key from the server

This uses one search of your allowance. Replace `YOUR_KEY` and use any public poster picture address:

```
curl -s -X POST "https://vision.googleapis.com/v1/images:annotate" \
  -H "Content-Type: application/json" -H "X-Goog-Api-Key: YOUR_KEY" \
  -d '{"requests":[{"image":{"source":{"imageUri":"https://example.com/poster.jpg"}},"features":[{"type":"WEB_DETECTION"}]}]}'
```

A reply containing `webDetection` means the key works. An `error` block says what is wrong (see below).

## Problems

| What the app or Google says | What to check |
|---|---|
| "Google didn't accept the Vision key" | The key was copied with something cut off or an extra space, or it was deleted. Copy it again from Credentials. If you restricted it by IP address, the server's address may have changed. |
| "Google refused the request" (403) | The Cloud Vision API isn't enabled for the project (step 4), or billing isn't linked (step 2). Also check that the key's API restriction includes Cloud Vision. |
| "Google says too many photos were sent" (429) | Wait a minute and try again. |
| "Photo search isn't set up yet" | No key is saved. An admin adds it in Settings. |
| "This month's photo search limit is used up" | The app stopped at its own limit. An admin can raise it in Settings, but check Google's pricing for what it costs beyond the free allowance. |
| "Couldn't reach Google" | The server has no internet access to `vision.googleapis.com`, or a firewall is blocking it. |
| "No movie matched that photo" | Retake the photo: whole poster in frame, straight on, less glare. Or search by title. |

## Keeping it safe and cheap

- The key lives in `config/config.json` on the server. Don't post that file anywhere, and don't send the key in messages.
- If a key leaks, go to Credentials, delete it, create a new one, and paste the new one into Settings.
- Look at **Billing** now and then. With the 900 limit and a budget alert, a surprise bill is unlikely.
- Photos are sent to Google for the search. The app doesn't keep them.
