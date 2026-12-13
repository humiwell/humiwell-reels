"""Gets the video ready for X: downloads it from the GitHub Release, checks its length, adds our own music and
turns it into the file X likes best (720x1280, H.264, AAC, 30 fps, faststart).

- B-roll is silent: one of our Suno tracks is added (music "add"), the same mixing as the LinkedIn robot.
- Podcast: a quiet bed under the voice (music "bed", bed_volume).
- Longer than x: max_seconds: VideoTooLong, the robot skips the post. Never trimmed.
Music comes only from our own tracks (the private humiwell/humiwell-music repo), never Instagram or TikTok sounds.
"""
import subprocess
from pathlib import Path

from shorts import media as M

WIDTH, HEIGHT, FPS = 720, 1280, 30


class VideoTooLong(Exception):
    def __init__(self, seconds, limit):
        super().__init__(f"the video is {seconds:.1f} s long and X allows {limit} s on this account")
        self.seconds, self.limit = seconds, limit


def transcode_command(src, out, has_audio=True):
    """720x1280 (padded, never cropped), 30 fps, H.264 high profile under 5 Mbps, AAC 128k 48 kHz, faststart."""
    vf = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
          f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black,fps={FPS},format=yuv420p,setsar=1")
    cmd = [M.ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-i", str(src), "-map", "0:v:0"]
    if has_audio:
        cmd += ["-map", "0:a:0"]
    cmd += ["-vf", vf, "-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "21",
            "-maxrate", "5M", "-bufsize", "10M", "-r", str(FPS)]
    cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"] if has_audio else ["-an"]
    return cmd + ["-movflags", "+faststart", str(out)]


def transcode(src, out, run=subprocess.run):
    info = M.probe(src, run)
    r = run(transcode_command(src, out, info["has_audio"]), capture_output=True, text=True)
    if r.returncode != 0:
        raise M.MediaError(f"ffmpeg (X version) failed: {r.stderr.strip()[-300:]}")
    return Path(out)


class XMedia(M.Media):
    """shorts.media.Media plus the length gate and the X transcode. Tests swap in a fake with the same prepare()."""

    def prepare(self, url, key, variant, mode, lane_cfg, track, max_seconds=140):
        src = M.download(url, self.work / f"{key}_{variant}_ig.mp4")
        info = M.probe(src)
        if info["duration"] > float(max_seconds):
            raise VideoTooLong(info["duration"], max_seconds)
        mixed = src
        if mode != "none":
            self.log(f"  adding music ({mode}): {Path(track).name}")
            mixed = M.add_music(src, track, self.work / f"{key}_{variant}_music.mp4", mode, self.y, lane_cfg,
                                log=self.log)
        return transcode(mixed, self.work / f"{key}_{variant}_x.mp4")
