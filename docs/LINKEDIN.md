# LinkedIn robot (Humiwell Company Page)

Every day the LinkedIn robot posts the same two videos the YouTube Shorts robot picks, to the Humiwell
LinkedIn Company Page:

| Lane | Which video | When (UK time) |
|---|---|---|
| Podcast | the podcast Instagram posted | 11:45, straight after Instagram posts it |
| B-roll | the winning hook version from the Instagram trial (first posted version if there are no results after 5 days) | 18:00 on the day the results arrive |

At most 2 posts a day, never the same batch twice, nothing older than 3 days, and nothing from before the day it
went live (no backfill). It runs every hour at :35, and the Instagram robot also starts it as soon as a podcast
is posted. It lives in `linkedin/`, `.github/workflows/linkedin.yml` and the `linkedin:` block of `config.yml`.

It ships in practice mode (`dry_run: true`) and does nothing until the setup below is done. Until then each run
only says "LinkedIn not connected yet".

## What it posts

- **The video:** our own file (the one in the GitHub Release), with music mixed in. LinkedIn has its own tracks:
  the `linkedin/` folder of the private `humiwell/humiwell-music` repo (our Suno instrumentals). The podcast gets
  one fixed calm track quietly under the voice (`linkedin: podcast: track`, volume 0.07). B-roll gets a track from
  that folder, a different one each day. Instagram audio and the YouTube tracks are never used. If the folder or
  the podcast track is missing, the robot waits and says why. It never posts without music.
- **The caption,** first match wins:
  1. `"linkedin": {"caption": "..."}` in the batch's manifest, used exactly as written.
  2. A **LinkedIn caption** text property on the batch's Notion row, if that property exists and is filled in.
  3. Otherwise a tidy version of the Instagram caption: no emojis, no Instagram-only lines (link in bio,
     save this, send it to, tag a friend, follow for more, DM us), no "Comment WORD" line. When the Instagram
     caption had "Comment WORD for X", the robot adds a plain line with the direct link instead, for example
     "Free tool: 30g fibre counter at https://humiwell.co.uk/tools/fibre/" (the keyword list is copied from the
     comment bot into `linkedin/keywords.json`; a word not on that list gets no line). Then
     "Free wellness tools: https://humiwell.co.uk/tools/" and up to 3 hashtags.

  `python -m linkedin plan` (and the `check` step) lists the coming batches that have no LinkedIn caption yet,
  so you can write them ahead of time.
- `"linkedin": {"skip": true}` in a manifest keeps that batch off LinkedIn.

## Setup (for Sajjad, about 20 minutes plus LinkedIn's approval)

You paste secrets **only** into GitHub's secret boxes. Never into a chat, an issue or a file. This repo is public.

### 1. Turn on the login page (GitHub Pages)

The login needs a small page for LinkedIn to send you back to. It is already in this repo
(`docs/linkedin-login/index.html`).

1. Open <https://github.com/humiwell/humiwell-reels/settings/pages>.
2. Under **Build and deployment**, Source: **Deploy from a branch**. Branch: **main**, folder **/docs**. Click **Save**.
3. A minute later <https://humiwell.github.io/humiwell-reels/linkedin-login/> opens a page that says
   "LinkedIn Page login".

### 2. Make a LinkedIn app for the Page

LinkedIn wants the Community Management API in an app of its own, so make a new one (not the linkedin-poster app).

1. Open <https://www.linkedin.com/developers/apps/new> and sign in as a Humiwell Page admin.
2. **App name:** `Humiwell Page robot`. **LinkedIn Page:** pick Humiwell. Upload the Humiwell logo.
   Tick the legal box and click **Create app**.
3. **Settings** tab: next to the Humiwell Page click **Verify**, then **Generate URL**, open that URL and click
   **Verify**.
4. **Products** tab: click **Request access** on **Community Management API** and fill in the form
   (business email, Humiwell Private Ltd details). LinkedIn approves the **Development tier** after a review.
   It allows 100 calls a day, and the robot stops at 80.

### 3. Add the redirect URL

1. **Auth** tab, under **OAuth 2.0 settings**, click the pencil next to *Authorized redirect URLs for your app*,
   then **Add redirect URL**.
2. Paste exactly this, with the `/` at the end:

   ```
   https://humiwell.github.io/humiwell-reels/linkedin-login/
   ```

3. Click **Update**. Lower on the same tab, under *OAuth 2.0 scopes*, you should see
   `r_organization_social` and `w_organization_social` once the Community Management API is approved.

### 4. Copy the two app values into GitHub

Stay on the **Auth** tab. At the top are **Client ID** and **Primary Client Secret**. Each has a copy button.

1. Open <https://github.com/humiwell/humiwell-reels/settings/secrets/actions/new>.
   Name: `LINKEDIN_PAGE_CLIENT_ID`. Secret: click copy next to **Client ID** on LinkedIn and paste. **Add secret**.
2. Open the same link again. Name: `LINKEDIN_PAGE_CLIENT_SECRET`. Secret: click copy next to
   **Primary Client Secret** and paste. **Add secret**.

The robot also uses `GH_SECRETS_TOKEN` (already set for the Instagram token) to save the LinkedIn login as a
secret, and `YT_MUSIC_DEPLOY_KEY` (already set for YouTube) to read the music repo.

### 5. Find the Page number (org id)

1. Open the Humiwell Page on LinkedIn as an admin (**Admin view**).
2. The address looks like `https://www.linkedin.com/company/105512345/admin/dashboard/`.
   The number after `/company/` is the org id.
3. Put it in `config.yml`, `linkedin:` block: `org_id: "105512345"` (in quotes). Commit.

### 6. Log in (press Allow)

1. Within an hour of steps 4 and 5 the robot opens an issue **Log in to LinkedIn for the Humiwell Page**.
   (Or run the workflow with step `login-link`, it prints the link.)
2. Click the link in it. Log in as a Humiwell Page admin and press **Allow**.
3. You come back to GitHub with a new issue **LinkedIn Page login code** already filled in. Press the green
   **Create** button. Do not change the text.
4. About a minute later the robot answers "Logged in", removes the code from the issue and closes both issues.
   The login is saved as the `LINKEDIN_PAGE_TOKEN` secret, never in a file.

If the login page does not open (GitHub Pages not on yet), copy the whole address from the browser bar after
pressing Allow, open a new issue titled `LinkedIn Page login code`, paste the address as the text and create it.
The code works once and only for 30 minutes.

### 7. Music

Put the LinkedIn tracks (our own Suno instrumentals, no singing) in the `linkedin/` folder of
`humiwell/humiwell-music`. Name the podcast bed track to match `linkedin: podcast: track` in `config.yml`
(now `linkedin/01-humiwell-new-light.mp3`, Suno track "Humiwell New Light" take 2, picked by Sajjad on 13 Dec 2026), or change that line to another file name.

### 8. Test, then go live

1. **Actions** tab, **LinkedIn robot**, **Run workflow**, step `check`. It reads the Page once, lists the music
   and shows the plan. It posts nothing.
2. Step `preview`, batch e.g. `pod-2026-12-14`. When it finishes, download the **linkedin-preview** file at the
   bottom of the run: the video with LinkedIn music and the caption. Nothing is posted.
3. Step `test-post`, the batch, and type `POST` in the confirm box. That one batch goes on the Page for real
   (public), through the normal robot path, so it is never posted again.
4. Go live: in `config.yml` set `linkedin: dry_run: false`. The first live run remembers the date
   (`live_since` in `state/linkedin.json`) and nothing due before that day is ever posted.

To stop it: `linkedin: enabled: false`.

## The login

LinkedIn logins last about 60 days. The robot asks LinkedIn once a day whether the login still works, and opens a
reminder issue 10 days before it runs out. Pressing the link in that issue and **Allow** again is all it takes.
If LinkedIn ever gives this app a refresh token, the robot saves it as `LINKEDIN_PAGE_REFRESH_TOKEN` and renews
the login by itself.

## What each issue means

| Issue | What happened | What to do |
|---|---|---|
| Log in to LinkedIn for the Humiwell Page | The app is set up but there is no login yet | Click the link, press Allow, press Create |
| LinkedIn Page login runs out on DATE | About 10 days left on the login | Same as above, before that date |
| LinkedIn Page login has run out | Nothing posts until you log in again | Same as above |
| LinkedIn Page login is not valid | LinkedIn cancelled the login (password change, or you are no longer a Page admin) | Same as above |
| LinkedIn music missing | The `linkedin/` music folder or the podcast track is not there | Add the tracks (step 7). Nothing posts without music |
| LinkedIn post unclear for BATCH | The post was sent but LinkedIn gave no clear answer | Look at the Page. If it is not there, delete that batch's entry in `state/linkedin.json` to post it again. The robot never resends by itself |
| LinkedIn post failed for BATCH | LinkedIn refused the post, so nothing was posted | Read the error, fix it, then delete that batch's entry in `state/linkedin.json` to try again |
| LinkedIn upload failed for BATCH | The video could not be made or uploaded 3 times. Nothing was posted | Same as above |

## Safety rules it follows

- The batch is marked "posting" and saved to GitHub **before** the post call. No save, no post.
- Upload steps may be tried again (nothing is public yet). The post call is sent once and never repeated.
- At most `max_posts_per_day: 2`, never older than `max_age_days: 5`.
- Every LinkedIn call is counted per UK day (`calls` in `state/linkedin.json`); it stops at
  `daily_call_limit: 80`, and the last call is always kept for the post itself.
- Tokens are never written to files or logs, and are scrubbed from error messages.

## Commands

```
python -m linkedin run             one robot run
python -m linkedin plan [N]        what goes next, and which batches still need a LinkedIn caption
python -m linkedin check           settings, login, one read of the Page, music, plan (posts nothing)
python -m linkedin preview <batch> the LinkedIn video and caption into linkedin-preview/ (posts nothing)
python -m linkedin test-post <batch>  post that batch now (public)
python -m linkedin login-link      the login link
```

## Catch-up of older videos (from 13 Dec 2026)
`linkedin: catch_up:` in config.yml posts the older B-roll winners and podcasts (already on Instagram and YouTube)
that came before LinkedIn went live, oldest first, through the normal path (same winner, music, caption and
never-twice record). It is spread out on purpose: only 08:00 to 21:00 UK, at least 2 hours after any LinkedIn post,
never in the hour before a normal slot, at most 5 a day, and always keeping 30 of the day's LinkedIn calls for
the normal posts. Catch-up posts never count towards `max_posts_per_day`. `plan` lists what is still queued.
Set `span: ""` to stop it.
