"""Gets the video ready for YouTube: downloads it from the GitHub Release and adds music with ffmpeg.

- B-roll videos are silent: one music track is added (fade in, fade out, -14 LUFS, cut to the video length).
- Talking head: a quiet music bed goes under the voice (bed_volume), then the mix is set to -14 LUFS.
- Song: uploaded untouched.

Music comes only from our own folder of tracks (the private humiwell/humiwell-music repo, or
youtube.music.local_dir for testing). Instagram's licensed tracks are never used.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path

import requests

from reels.common import key_date

AUDIO_EXT = (".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg")
TRUE_PEAK = -1.5
LRA = 11


class MediaError(Exception):
    pass


# ---- music tracks -----------------------------------------------------------
def list_tracks(folder, exclude=()):
    """Every music file in the folder and its sub-folders. exclude: names of top-level sub-folders to leave out
    (YouTube leaves out linkedin/, whose tracks are only for the LinkedIn robot)."""
    if not folder or not Path(folder).is_dir():
        return []
    skip = {str(x).strip("/") for x in (exclude or ()) if str(x).strip("/")}

    def wanted(p):
        rel = p.relative_to(folder).parts
        return not (len(rel) > 1 and rel[0] in skip)
    return sorted((p for p in Path(folder).rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXT
                   and ".git" not in p.parts and wanted(p)), key=lambda p: p.name.lower())


def pick_track(tracks, key, remembered=None, fixed=None):
    """One track per batch, rotating by trial date so neighbouring days differ. A track already chosen
    for this batch (remembered, a file name) is kept, so a retry uses the same music.
    fixed: a lane's own track (file name, e.g. podcast-style Shorts always use 06-akatsuki-rising-the-mini-vandals.mp3). If it is
    not in the music repo, None (the robot waits and opens an issue rather than using another track).
    A folder in front of the name (linkedin/calm.mp3) is fine: only the file name is compared."""
    if not tracks:
        return None
    if fixed:
        fixed = Path(str(fixed)).name
        return next((t for t in tracks if t.name == fixed), None)
    if remembered:
        for t in tracks:
            if t.name == remembered:
                return t
    return tracks[date.fromisoformat(key_date(key)).toordinal() % len(tracks)]


def clone_music_repo(repo, token, dest, run=subprocess.run):
    """Shallow clone of the private music repo. The token goes in a git header from the environment,
    never in the command line or the log."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1",
               GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
               GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}")
    r = run(["git", "clone", "--depth", "1", "--quiet", f"https://github.com/{repo}.git", str(dest)],
            env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise MediaError(f"could not download the music repo {repo}: {(r.stderr or '').strip()[:200]}")
    return Path(dest)


def clone_music_repo_ssh(repo, private_key, dest, run=None):
    """Shallow clone of the private music repo with a read-only deploy key (secret YT_MUSIC_DEPLOY_KEY).
    The key is written to a private temp file for the clone only and deleted straight after."""
    run = run or subprocess.run
    keydir = Path(tempfile.mkdtemp(prefix="hw-key-"))
    try:
        keyfile = keydir / "id"
        key = private_key.replace("﻿", "").replace("\r\n", "\n").strip() + "\n"
        fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", newline="\n") as f:
            f.write(key)
        known = keydir / "known_hosts"
        ssh = (f'ssh -i "{keyfile.as_posix()}" -o IdentitiesOnly=yes -o BatchMode=yes '
               f'-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="{known.as_posix()}"')
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND=ssh)
        r = run(["git", "clone", "--depth", "1", "--quiet", f"git@github.com:{repo}.git", str(dest)],
                env=env, capture_output=True, text=True)
        if r.returncode != 0:
            raise MediaError(f"could not download the music repo {repo}: {(r.stderr or '').strip()[:200]}")
        return Path(dest)
    finally:
        shutil.rmtree(keydir, ignore_errors=True)


class Music:
    """Finds the music folder once per run: config local_dir, then YT_MUSIC_DIR, then the private repo
    (deploy key YT_MUSIC_DEPLOY_KEY first, else token YT_MUSIC_REPO_TOKEN).
    music.folder: only use this sub-folder of it (the LinkedIn robot uses linkedin/).
    music.exclude: sub-folders to leave out (YouTube leaves out linkedin/)."""

    def __init__(self, y, root, log=print):
        self.y, self.root, self.log = y, Path(root), log
        self._tracks = None
        self.problem = None
        self.cloned = None

    def tracks(self):
        if self._tracks is not None:
            return self._tracks
        m = self.y.get("music") or {}
        folder = None
        if m.get("local_dir"):
            folder = Path(m["local_dir"])
            if not folder.is_absolute():
                folder = self.root / folder
        elif os.environ.get("YT_MUSIC_DIR"):
            folder = Path(os.environ["YT_MUSIC_DIR"])
        elif m.get("repo") and (os.environ.get("YT_MUSIC_DEPLOY_KEY", "").strip()
                                or os.environ.get("YT_MUSIC_REPO_TOKEN", "").strip()):
            dest = Path(tempfile.mkdtemp(prefix="hw-music-"))
            self.cloned = dest
            try:
                if os.environ.get("YT_MUSIC_DEPLOY_KEY", "").strip():
                    folder = clone_music_repo_ssh(m["repo"], os.environ["YT_MUSIC_DEPLOY_KEY"], dest / "music")
                else:
                    folder = clone_music_repo(m["repo"], os.environ["YT_MUSIC_REPO_TOKEN"].replace("﻿", "").strip(),
                                              dest / "music")
            except MediaError as e:
                self.problem = str(e)
        else:
            self.problem = ("no music folder: the YT_MUSIC_DEPLOY_KEY secret is not set "
                            f"and {m.get('settings_name', 'youtube')}.music.local_dir is empty")
        sub = str(m.get("folder") or "").strip("/")
        if folder and sub:
            folder = folder / sub
        self._tracks = list_tracks(folder, m.get("exclude") or ()) if folder else []
        if folder and not self._tracks and not self.problem:
            where = m.get("repo") if not m.get("local_dir") else folder
            self.problem = f"no music files (mp3, m4a, wav) found in {where}" + (f" (folder {sub}/)" if sub else "")
        return self._tracks


# ---- ffmpeg -------------------------------------------------------------------
def ffmpeg_bin():
    return os.environ.get("FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"


def ffprobe_bin():
    ff = os.environ.get("FFMPEG")
    if ff:
        cand = Path(ff).with_name("ffprobe" + Path(ff).suffix)
        if cand.exists():
            return str(cand)
    return shutil.which("ffprobe") or "ffprobe"


def probe(path, run=subprocess.run):
    """{"duration": seconds, "has_audio": bool, "video_codec": str}"""
    r = run([ffprobe_bin(), "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name",
             "-of", "json", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        raise MediaError(f"ffprobe could not read {Path(path).name}: {r.stderr.strip()[:200]}")
    info = json.loads(r.stdout)
    streams = info.get("streams") or []
    return {"duration": float(info["format"]["duration"]),
            "has_audio": any(s.get("codec_type") == "audio" for s in streams),
            "video_codec": next((s.get("codec_name") for s in streams if s.get("codec_type") == "video"), None)}


def _loudnorm(lufs, measured=None):
    f = f"loudnorm=I={lufs}:TP={TRUE_PEAK}:LRA={LRA}"
    if measured:
        f += (f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
              f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
              f":offset={measured['target_offset']}:linear=true")
    else:
        f += ":print_format=json"
    return f


def audio_filter(mode, duration, y, lane_cfg, measured=None):
    """The ffmpeg filter graph. mode "add" = music only (B-roll), "bed" = music under the video's own sound.
    The fades come before loudnorm so the final level is measured with them in place."""
    m = y.get("music") or {}
    fin, fout = float(m.get("fade_in", 0.3)), float(m.get("fade_out", 0.8))
    lufs = float(m.get("lufs", -14))
    d = f"{duration:.3f}"
    out_start = f"{max(0.0, duration - fout):.3f}"
    fades = f"afade=t=in:st=0:d={fin},afade=t=out:st={out_start}:d={fout}"
    music = f"[1:a]atrim=0:{d},asetpts=PTS-STARTPTS,aresample=48000,{fades}"
    if mode == "add":
        return f"{music},{_loudnorm(lufs, measured)},aresample=48000[a]"
    if mode == "bed":
        vol = float(lane_cfg.get("bed_volume", 0.10))
        return (f"{music},volume={vol}[bed];[0:a]aresample=48000[voice];"
                f"[voice][bed]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                f"{_loudnorm(lufs, measured)},aresample=48000[a]")
    raise ValueError(f"unknown music mode {mode}")


def mux_command(video, track, out, mode, duration, y, lane_cfg, measured=None):
    """Second pass (or the measuring first pass when out is None): video stream copied, AAC 192k audio."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(video), "-stream_loop", "-1", "-i", str(track),
           "-filter_complex", audio_filter(mode, duration, y, lane_cfg, measured)]
    if out is None:
        return cmd + ["-map", "[a]", "-t", f"{duration:.3f}", "-f", "null", "-"]
    return cmd + ["-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                  "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out)]


def parse_loudnorm(stderr):
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr or "")
    if not blocks:
        raise MediaError("ffmpeg did not report loudness")
    return json.loads(blocks[-1])


def add_music(video, track, out, mode, y, lane_cfg, run=subprocess.run, log=print):
    """Two-pass loudnorm: measure, then apply exactly. Returns the output path."""
    info = probe(video, run)
    if mode == "bed" and not info["has_audio"]:
        log("  talking-head video has no sound of its own, so the music is added on its own instead")
        mode = "add"
    dur = info["duration"]
    first = run(mux_command(video, track, None, mode, dur, y, lane_cfg), capture_output=True, text=True)
    if first.returncode != 0:
        raise MediaError(f"ffmpeg (measure) failed: {first.stderr.strip()[-300:]}")
    measured = parse_loudnorm(first.stderr)
    second = run(mux_command(video, track, out, mode, dur, y, lane_cfg, measured), capture_output=True, text=True)
    if second.returncode != 0:
        raise MediaError(f"ffmpeg failed: {second.stderr.strip()[-300:]}")
    return Path(out)


def download(url, dest, session=None):
    s = session or requests
    with s.get(url, stream=True, timeout=120, allow_redirects=True) as r:
        if r.status_code != 200:
            raise MediaError(f"could not download {url}: HTTP {r.status_code}")
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return Path(dest)


class Media:
    """What the robot needs from this module, in one object so tests can swap in a fake."""

    def __init__(self, y, root, log=print):
        self.y, self.log = y, log
        self.music = Music(y, root, log)
        self.work = Path(tempfile.mkdtemp(prefix="hw-shorts-"))

    def tracks(self):
        return self.music.tracks()

    def cleanup(self):
        """Deletes the downloaded and mixed videos (and a cloned music repo) at the end of a run."""
        shutil.rmtree(self.work, ignore_errors=True)
        if self.music.cloned:
            shutil.rmtree(self.music.cloned, ignore_errors=True)

    def prepare(self, url, key, variant, mode, lane_cfg, track):
        """Downloads the video and adds music if needed. Returns the file to upload."""
        src = download(url, self.work / f"{key}_{variant}_ig.mp4")
        if mode == "none":
            return src
        out = self.work / f"{key}_{variant}_youtube.mp4"
        self.log(f"  adding music ({mode}): {Path(track).name}")
        return add_music(src, track, out, mode, self.y, lane_cfg, log=self.log)
