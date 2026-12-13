# The Pinterest robot

The Pinterest robot pins the same videos the other robots post, as video Pins on the Humiwell Pinterest business
account:

- the podcast reel at 11:45 UK, once Instagram has posted it, with our own calm Suno track quietly under the voices;
- the winning B-roll reel at 18:00 UK (picked by `shorts/pick.py` from the Instagram results), with one of our own
  Suno tracks added.

It uses Pinterest's own free API (v5), the same way the LinkedIn robot uses LinkedIn's own API. It never uses the
YouTube Audio Library, Instagram sounds or TikTok sounds. The music comes only from the `linkedin/` folder of the
private `humiwell/humiwell-music` repo, which holds our own Suno tracks.

Each Pin gets:

- **Title:** the reel's hook in sentence case (100 characters at most).
- **Description:** the Instagram caption as one plain paragraph, with the Instagram-only lines taken out ("Comment
  WORD", "Save this", "link in bio", emojis). Then the free tool line when the caption has a known keyword, then
  "Food-first ideas from Humaira, Nutrition Scientist at Humiwell.", then 2 to 4 hashtags (500 characters at most).
- **Link:** the matching free tool on humiwell.co.uk, using the same keyword list as the comment bot
  (`linkedin/keywords.json`). When there is no match, it links to https://humiwell.co.uk/tools/. UTM tags are added
  (`utm_source=pinterest`, `utm_medium=social`, `utm_campaign=humiwell_reels`, `utm_content=<batch>`).
- **Cover:** a still from the video at 1 second.

To write your own words for one batch, add this to the batch's `manifest.json` (every field is optional):
`"pinterest": {"title": "...", "description": "...", "link": "https://humiwell.co.uk/...", "skip": false}`.

## What Pinterest allows, and what that means for us

- **Trial access.** A new developer app starts with Trial access. Anything it makes is visible only to you, and
  Pinterest says Trial apps cannot make Pins on the live site.
- **The sandbox** (`https://api-sandbox.pinterest.com/v5`). The sandbox needs its own login. It can make boards and
  upload videos, but Pinterest's docs say "You can't create video Pins in Sandbox". While `api_base` points at the
  sandbox, the robot always runs in practice mode. You can still test the login, the boards, the words, the music
  and the video upload there.
- **Standard access.** Real video Pins need Standard access, so apply for it as soon as the app is made (step 6).
- **Logins.** An access token lasts 30 days and a refresh token lasts 60 days. Each renewal gives a NEW refresh token,
  and the robot saves it straight away as a GitHub secret. It renews 7 days before the access token runs out, so the
  login keeps going for as long as the robot runs.
- **Videos.** Pinterest takes MP4 files (H.264) from 4 seconds to 5 minutes long. A 9:16 shape (1080 x 1920) is
  recommended. Our reels already fit.

## Owner steps (once)

1. **Business account.** Log in to the Humiwell Pinterest account and check that it is a business account (Settings,
   then Account management). If it is not, convert it there for free.
2. **Board.** You can make the "Healthy habits" board yourself in Pinterest, or let the robot make it (step 8).
3. **Developer app.** Go to developers.pinterest.com, open My apps, and press Connect app or Create app. Use
   Humiwell's name and website, and the address of the privacy policy page on humiwell.co.uk.
4. **Redirect URI.** In the app's settings, add this redirect URI exactly as written, including the slash at the
   end: `http://localhost:8085/`
   If Pinterest refuses an `http://` address, add `https://localhost:8085/` instead and set
   `redirect_url: "https://localhost:8085/"` in the `pinterest:` block. When you log in, your browser then shows an
   error page. That is fine: copy the whole address from the address bar and paste it into the terminal.
5. **Secrets.** In GitHub, open humiwell-reels, then Settings, then Secrets and variables, then Actions. Add
   `PINTEREST_APP_ID` and `PINTEREST_APP_SECRET` (from the app page). `GH_SECRETS_TOKEN` and `YT_MUSIC_DEPLOY_KEY`
   are already there for the other robots.
6. **Apply for Standard access.** On the app page, press Upgrade. Describe the use case: "Humiwell pins its own short
   wellbeing videos to its own business account, twice a day, from our publishing robot." Upload a short demo video
   that shows the login (step 7 in a terminal, the Pinterest Give access page, then "Logged in") and a `test-upload`
   or `preview` run. Pinterest accepts a screen recording of a terminal, even when you are the only user.
7. **Log in.** On your own computer, in the humiwell-reels folder, run:

   ```
   gh auth login
   python -m pinterest auth
   ```

   The command opens Pinterest. Log in as the Humiwell business account and press Give access. The command catches
   the code on `http://localhost:8085/` and saves `PINTEREST_REFRESH_TOKEN` and `PINTEREST_ACCESS_TOKEN` as GitHub
   secrets with `gh secret set`. It never prints them. If `PINTEREST_APP_ID` and `PINTEREST_APP_SECRET` are not set
   in your terminal, it asks for them and saves them too. The command logs in to whichever `api_base` the
   `pinterest:` block names, so a sandbox login only works on the sandbox and a live login only works live.
8. **Board.** Run the Pinterest robot workflow in GitHub Actions with step **boards-create**. It lists the boards and
   makes "Healthy habits" if it is missing. Copy the id it prints into `board_id:` in the `pinterest:` block.

## How to test

All of these pin nothing.

- `python -m pinterest plan` shows what goes next and when. On GitHub, use step **plan**.
- `python -m pinterest check` checks the settings, the login, the account type, the board and the music.
- `python -m pinterest preview 2026-12-10` writes the video with music, the cover and the words into
  `pinterest-preview/`. On GitHub, step **preview** gives them back as a download.
- `python -m pinterest test-upload 2026-12-10` uploads the video and waits until Pinterest has processed it, but makes
  no Pin. This works on the sandbox too.
- To try new settings without changing config.yml, put a `pinterest:` block in a file and run
  `PINTEREST_CONFIG=my-test.yml python -m pinterest plan`.

## Switching from the sandbox to the live site

Do this once Pinterest has approved Standard access.

1. In the `pinterest:` block, set `api_base: "https://api.pinterest.com/v5"`.
2. Run `python -m pinterest auth` again. Sandbox logins do not work on the live site.
3. Run step **boards-create** again. Live boards have different ids from sandbox boards, so put the new id in
   `board_id:`.
4. Run step **check**, then one **preview** and look at it.
5. Set `dry_run: false`. Nothing older than the first live day is pinned (no backfill), unless you set
   `start_date`.

## If something goes wrong

The robot opens a GitHub issue and never pins the same video twice. Before each Pin it saves a "posting" note to
GitHub. If it then gets no clear answer from Pinterest, it marks the batch "unsure" and asks you to check the board,
and it never sends that Pin again by itself. To pin a batch again, delete its entry in `state/pinterest.json`.
That file holds only dates and ids, never a token.
