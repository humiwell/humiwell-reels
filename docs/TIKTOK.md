# TikTok robot

Posts the same videos as the YouTube Shorts robot to TikTok (@humiwell), at the same times:

- **Podcast**: version A at 11:45 UK, as soon as Instagram has posted it (the Instagram robot starts this robot
  straight after posting).
- **B-roll**: the Instagram winner at 18:00 UK on the day the results come in (trial + 3). The robot schedules it in
  Zernio ahead of time, so it goes out at 18:00 even if a GitHub run is late.
- Talking head and song lanes are off.

## Why Zernio

TikTok's own Content Posting API does not approve tools that only post to your own account ("a utility tool to help
upload contents to the account(s) you or your team manages" is listed as not acceptable). Zernio is a TikTok-audited
app, so its posts go out public. Set up on 13 Dec 2026: Zernio account (Google sign-in, humiwell.pvt.ltd),
TikTok connected through the TikTok for Business app (Zernio > Connections), key "humiwell-reels TikTok robot".

Secret: `ZERNIO_API_KEY` (Zernio > API Keys). A copy for the laptop is in `%USERPROFILE%\.humiwell\zernio.key`.

## Music

Our YouTube tracks are from the YouTube Audio Library, which is only cleared for YouTube, so they never go to TikTok.
TikTok business accounts can only use TikTok's **Commercial Music Library**. The robot attaches one of those tracks
to each post (`musicSoundInfo`), set per lane in config.yml under `tiktok:`:

- `sounds`: clip ids, rotated by date. `python -m tiktok sounds` lists calm ones from the UK chart.
- `sound_volume` (0-100) and, for podcasts, `voice_volume` (the video's own sound).
- B-roll videos are silent, so a B-roll post never goes out without a sound (an issue says so instead).

## Commands

`python -m tiktok run | plan | check | sounds | preview <batch> | draft <batch>` (also on the Actions tab,
"TikTok robot", Run workflow). `preview` asks TikTok whether the batch could post now and posts nothing. `draft`
sends the video to the TikTok app inbox as a draft (TikTok drops the caption and music on drafts).

## Safety

- One post per batch, ever: the batch is marked "posting" and saved to GitHub before the post is sent, and the post
  is sent with `Idempotency-Key: hw-tt-<batch>-<version>`, so a retry returns the same post instead of a new one.
- At most `max_posts_per_day` (4) a UK day; nothing older than `max_age_days`.
- `"tiktok": {"skip": true}` in a batch's manifest keeps it off TikTok. `"tiktok": {"caption": "..."}` overrides
  the caption.
- State: `state/tiktok.json`. Delete a batch's entry there to post it again.
