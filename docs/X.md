# X robot

Posts the same videos as the TikTok robot to Humiwell's X account, at the same times:

- **Podcast**: version A at 11:45 UK, as soon as Instagram has posted it.
- **B-roll**: the Instagram winner at 18:00 UK on the day the results come in (trial + 3). If a run happens up to
  `lookahead_minutes` before the slot, the robot schedules the post in Zernio for exactly 18:00.
- Talking head and song lanes are off.

It posts through Zernio, the same service the TikTok robot uses, with the same `ZERNIO_API_KEY` secret.

## What each post looks like

- **Video**: the Instagram file, made into the shape X likes best: 720x1280, H.264, AAC sound, 30 frames a second.
- **Music**: our own Suno tracks only, from the private humiwell/humiwell-music repo (the same tracks and mixing as
  LinkedIn). B-roll gets one track added (it is silent). Podcasts get a quiet track under the voice. Never YouTube
  Audio Library, Instagram or TikTok sounds. No music found means no post, and an issue says why.
- **Text**: made from the Instagram caption. The Instagram-only lines (Comment WORD, Save this, link in bio) go,
  emojis and long dashes go, and links go (a post with a link costs $0.20 instead of $0.015). The robot keeps whole
  sentences from the start, so the hook and the first benefit stay, then adds 1 or 2 hashtags and ends with
  "Free tools: link in bio". It always fits in X's 280 characters.
  To write your own text for one batch, add `"x": {"caption": "..."}` to its manifest.
- **Length**: free X accounts take videos up to 140 seconds (`max_seconds`). A longer video is never trimmed: the
  robot skips it and opens one issue for it.

## Owner steps (once)

1. In Zernio (zernio.com, the same account as TikTok), open **Connections** and connect **X**. Log in as Humiwell
   and allow everything on the X screen.
2. In Zernio, open **Billing**. Every X post is paid: $0.015 a post, $0.20 if it has a link. Add a card (monthly
   billing) or top up the prepaid balance. Two posts a day is about $0.90 a month.
3. Run the **X robot** workflow on the Actions tab with step **check**. It lists the X account and its id.
4. Add the `x:` block to config.yml (see below) with that id as `account_id`. Leave `dry_run: true` for the first
   day and look at the logs. Then set `dry_run: false`.
5. Add `x.yml` to the clock's job list (clock/src/clock.js) so it starts every 15 minutes with the other robots.

## The settings (config.yml, `x:` block)

No `x:` block at all means the robot is off and says so. The main settings:

- `dry_run`: true = practice mode, it shows what it would post and posts nothing.
- `start_date`: only batches with a trial date on or after this day go to X.
- `max_posts_per_day` (2), `max_seconds` (140), `monthly_post_cap` (70 posts a UK month, then it waits for the 1st).
- `allow_links`: false keeps links out of the text (cheaper posts).
- `broll`, `podcast`: slot time, which version (`pick`), music `add`, `bed` or `none`.

## When Zernio says no to money (402)

A 402 from Zernio means billing is not set up or the balance is empty. Nothing was posted. The robot stops all X
posting, opens one issue ("X posting needs Zernio billing") and does not try again by itself. After fixing billing,
run the workflow with step **resume** (or `python -m x resume`) and close the issue. The batch that was stopped
posts again at the next run if it is still due.

## Commands

`python -m x run | plan | check | preview <batch> | resume` (also on the Actions tab, "X robot", Run workflow).

- `plan` lists what goes next, with each video's length and the X text for the next three.
- `check` shows the settings, the Zernio key, the X account and the music. Posts nothing.
- `preview <batch>` makes the X video (with music) and the text into `x-preview/`, which the workflow offers as a
  download. It posts nothing and sends nothing to Zernio. (Zernio's own dryRun check only works for TikTok.)

## How to test

1. On a laptop: `.venv/Scripts/python -m pytest -q tests/test_x.py` (a pretend Zernio, nothing is sent).
2. On GitHub: run the workflow with step **plan**, then **preview** for one batch and watch the downloaded video.
3. With the `x:` block in and `dry_run: true`, let it run for a day and read the logs ("[DRY RUN] would post ...").
4. Set `dry_run: false`.

## Safety

- One post per batch, ever: the batch is marked "posting" and saved to GitHub before the post is sent, and the post
  is sent with `Idempotency-Key: hw-x-<batch>-<version>`, so a retry returns the same post instead of a new one.
- X refuses the same text twice. If that happens the batch is marked failed with an issue.
- `"x": {"skip": true}` in a batch's manifest keeps it off X.
- State: `state/x.json`. Delete a batch's entry there to post it again.
