# YouTube Shorts robot

## What it does

The Shorts robot copies our Instagram reels to the Humiwell YouTube channel as Shorts.
It runs on GitHub every hour (Actions tab, "Shorts robot").

- **One Short per batch.** Never all the hook versions. Only a version Instagram really posted.
- **B-roll:** the winner (or early leader) from the Instagram results. The results come at 17:00 UK,
  3 days after the trial. The Short goes up at 18:00 that day.
  If there are no results 5 days after the trial, it uses the first version Instagram posted.
- **Talking head:** the winner too. Results come 2 days after the trial, so the Short goes up at 12:30 the day after.
- **Podcast:** the one version, at 11:45 on its date: the Instagram robot starts this robot as soon as it has posted
  the podcast, so the Short follows within a few minutes.
  A quiet music bed goes under the voice (volume 0.10). Caption and freebie link come from the Notion page.
  "Comment WORD for X" becomes "Get X: <freebie link>", since the DM bot does not work on YouTube.
- **Already posted by hand** (`"instagram": "posted_by_hand"` in the manifest, sent with
  `tools/send_podcast.py --posted-by-hand`): YouTube only, any time of day; the Instagram robot never sees them.
  `backfill` in config.yml lists the span; at most `backfill_daily_cap` (10) uploads per YouTube day.
- **Test copy:** Shorts robot, step `test-copy`, batch e.g. `pod-2026-12-10`: a PRIVATE copy made like the real
  Short (no state, no marker), so the real one still goes up. Delete it in YouTube Studio.
- **Song:** version A, at 19:15 on the trial day, once Instagram has posted it. It is marked as
  made with AI ("altered or synthetic content").
- **Music:** B-roll videos are silent, so the robot adds one calm track (fade in, fade out, normal YouTube loudness).
  Talking heads get a quiet music bed under the voice. Songs go up as they are.
  The music only comes from our own private repo of tracks. Never from Instagram.
- **Titles:** the hook, written normally instead of in capitals (UK, NHS and other short forms stay in capitals).
- **Descriptions:** the caption without the Instagram-only bits ("Comment WORD", "Save this", "Tag them",
  "link in bio" ...), then "Free tools and guides: humiwell.co.uk/tools/", then the first 3 hashtags.
- **Never twice:** a batch that has a YouTube video is never uploaded again. Before each upload the robot
  writes "uploading" to GitHub. If a run crashes mid-upload, the next run finds the video on the channel by a
  hidden tag (for example `hw-2026-12-12-F`) instead of uploading it again.
- **Results:** 2 days after each upload, the views, likes and comments go to `results/youtube/<batch>.json`
  and `results/youtube.csv`.
- **Notion:** if a calendar database has a link property called "YouTube", the Short's link goes there.

At most one upload per run, at most 4 a day (`max_uploads_per_day`), oldest batch first.
Batches older than 10 days, or before `start_date`, are left out.

## Setting it up (once)

You need about 30 minutes. Do every step signed in as the Google account that owns the Humiwell YouTube channel.

1. **Google Cloud project.** Go to [console.cloud.google.com](https://console.cloud.google.com).
   Top bar, project picker, *New project*. Name: `humiwell-shorts`. Create, then select it.
2. **Turn on the YouTube API.** *APIs & Services*, *Library*, search "YouTube Data API v3", click it, *Enable*.
3. **Sign-in screen.** Search for *Google Auth Platform*, click *Get started*.
   App name: `Humiwell Shorts robot`. Support email: yours. Audience: **External**. Contact email: yours. Finish.
4. **Publish the app.** *Google Auth Platform*, *Audience*, *Publish app*, confirm. It now says "In production".
   No verification is needed for our own use. (Without this step the sign-in stops working after 7 days.)
5. **Make a client.** *Google Auth Platform*, *Clients*, *Create client*. Type: **Desktop app**.
   Name: `Humiwell Shorts laptop`. Create, then **Download JSON**.
   Keep this file in your Downloads folder. **Never put it in the repo or send it to anyone.**
6. **Sign in once on the laptop.** Open a terminal in the `humiwell-reels` folder and run:

   ```
   .venv\Scripts\python -m shorts auth "C:\Users\h\Downloads\client_secret_....json"
   ```

   The browser opens. Pick the Google account, then **pick the Humiwell channel**.
   Google shows "Google hasn't verified this app" once: click *Advanced*, then *Go to Humiwell Shorts robot*.
   Tick every box and click *Continue*.
   The terminal then shows the channel name and id, and saves 3 GitHub secrets for you
   (`YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`). They are never shown on screen.
7. **Put the channel id in config.yml.** On GitHub, open `config.yml`, pencil icon, and under `youtube:` set
   `channel_id: "UC..."` (the id the terminal showed). *Commit changes*.
   Now the robot only ever uploads to that channel.
8. **Not made for kids.** In [YouTube Studio](https://studio.youtube.com): *Settings*, *Channel*, *Advanced settings*,
   choose "No, set this channel as not made for kids". Save.
9. **Music.** In YouTube Studio, *Audio Library*. Filter on **Attribution not required**.
   Download 8 to 10 calm instrumentals (piano, acoustic, lo-fi). Then on GitHub make a **private** repo called
   `humiwell-music` (owner humiwell) and upload the mp3 files to it (*Add file*, *Upload files*).
   Any mix of mp3, m4a or wav works. The robot rotates through them by date.
10. **Let the robot read the music.** Done on 9 Dec 2026 with a **deploy key**: a read-only key that only opens
    `humiwell-music` and never expires. Its public half is in humiwell-music, *Settings*, *Deploy keys*
    ("Shorts robot (read-only)"). Its private half is the `YT_MUSIC_DEPLOY_KEY` secret in this repo.
    To redo it (in Git Bash, from any folder):
    `ssh-keygen -t ed25519 -N "" -C shorts-robot -f k && gh repo deploy-key add k.pub --repo humiwell/humiwell-music --title "Shorts robot (read-only)" && gh secret set YT_MUSIC_DEPLOY_KEY --repo humiwell/humiwell-reels < k && rm k k.pub`
    (A fine-grained token in the `YT_MUSIC_REPO_TOKEN` secret also still works, but it expires.)
11. **Notion (optional).** In the Notion databases *Reels*, *Talking heads* and *Songs*, add a property of type
    **URL** called exactly `YouTube`. The robot fills it with each Short's link. Without it, nothing happens.

Check it worked: Actions tab, "Shorts robot", *Run workflow*, step **token-check**. The log should say
"Signed in to 'Humiwell' (UC...)".

## Going live

The robot ships in practice mode (`dry_run: true`) and uploads as **private**.

1. Watch a few runs in practice mode first. Each log shows the title, description and tags it would use.
   To see the next batches any time: `.venv\Scripts\python -m shorts plan` on the laptop.
2. In `config.yml` set `dry_run: false` (keep `privacy: private`). The next due Short is uploaded as private.
3. Look at the first one or two in YouTube Studio: title, description, music, and that it shows as a Short.
4. Happy? Set `privacy: public`. From then on Shorts go up public.

## Stopping it

| I want to... | Do this |
|---|---|
| Stop uploads but keep checking | `dry_run: true` in config.yml |
| Stop the robot completely | `enabled: false` under `youtube:` in config.yml, or Actions tab, "Shorts robot", `...`, *Disable workflow* |
| Stop one kind only | for example `song: {enabled: false, ...}` |
| Skip one batch | add `"youtube": {"skip": true}` to its `manifest.json` before its upload time |
| Remove the robot's access | [myaccount.google.com/permissions](https://myaccount.google.com/permissions), *Humiwell Shorts robot*, *Remove access* |

## Choosing a title or description yourself

Add a `youtube` block to the batch's `manifest.json`. It wins over the automatic one:

```json
"youtube": {"title": "Fibre beats protein for most of us", "description": "Your own text here."}
```

Titles: up to 100 characters, no `<` or `>`. Descriptions: up to 5,000 characters.
`"youtube": {"skip": true}` keeps that batch off YouTube.

## What each issue means

| Issue title | What happened | What you do |
|---|---|---|
| YouTube sign-in needs redoing | Google no longer accepts the saved sign-in | Run step 6 again, then close the issue |
| YouTube channel does not match | Signed in to a different channel than `channel_id` | Fix `channel_id`, or redo step 6 picking the right channel |
| YouTube music tracks missing | A B-roll or talking-head Short needs music, but there are no tracks | Steps 9 and 10. Nothing goes up silent meanwhile |
| YouTube upload failed for ... | 3 tries did not work | Read the error. Check YouTube Studio for the Short first |
| YouTube rejected / failed the Short for ... | YouTube refused the video after upload | Look at it in YouTube Studio |

If YouTube's daily limit is reached, the robot waits until the limit resets (midnight Pacific time, 08:00 UK) on its own. No issue.

## Files

| Path | What it is |
|---|---|
| `shorts/` | The code |
| `state/youtube.json` | The Shorts robot's memory. Do not edit unless asked |
| `results/youtube/`, `results/youtube.csv` | Views, likes and comments after 2 days |
| `.github/workflows/shorts.yml` | The hourly run |

## Commands on the laptop

```
.venv\Scripts\python -m shorts validate      check the settings and show what goes next
.venv\Scripts\python -m shorts plan          the next 10 batches: version, reason, time, title
.venv\Scripts\python -m shorts titles        title and description for every batch
.venv\Scripts\python -m shorts auth <json>   the one-time sign-in (step 6)
```
