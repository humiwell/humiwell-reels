"""ffmpeg commands, music rotation, the private music repo clone, and (if ffmpeg is installed) a real mux."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from shorts import media, settings

Y = settings.youtube_settings({})


def test_broll_command_copies_video_and_adds_faded_music():
    cmd = media.mux_command("in.mp4", "track.mp3", "out.mp4", "add", 10.6, Y, Y["broll"],
                            measured={"input_i": "-20", "input_tp": "-3", "input_lra": "5", "input_thresh": "-30",
                                      "target_offset": "0.1"})
    s = " ".join(cmd)
    assert cmd[cmd.index("-c:v") + 1] == "copy"
    assert cmd[cmd.index("-c:a") + 1] == "aac" and cmd[cmd.index("-b:a") + 1] == "192k"
    assert cmd[cmd.index("-t") + 1] == "10.600"
    assert cmd.index("-stream_loop") < cmd.index("track.mp3")          # a short track loops
    f = cmd[cmd.index("-filter_complex") + 1]
    assert "afade=t=in:st=0:d=0.3" in f and "afade=t=out:st=9.800:d=0.8" in f
    assert "loudnorm=I=-14" in f and "measured_I=-20" in f and "linear=true" in f
    assert cmd.index("0:v:0") < cmd.index("[a]")                       # video stream first
    assert "[0:a]" not in f                                            # B-roll's own (silent) sound is not used
    assert s.endswith("out.mp4")


def test_measure_pass_writes_nothing():
    cmd = media.mux_command("in.mp4", "t.mp3", None, "add", 10, Y, Y["broll"])
    assert cmd[-3:] == ["-f", "null", "-"] and "print_format=json" in cmd[cmd.index("-filter_complex") + 1]


def test_talking_head_bed_keeps_voice_and_lowers_music():
    f = media.audio_filter("bed", 49.2, Y, Y["talking_head"])
    assert "volume=0.1[bed]" in f and "[0:a]" in f
    assert "amix=inputs=2:duration=first" in f and "normalize=0" in f    # voice is not turned down by the mix
    assert f.index("amix") < f.index("loudnorm")
    with pytest.raises(ValueError):
        media.audio_filter("loud", 10, Y, {})


def test_parse_loudnorm():
    err = 'blah\n[Parsed_loudnorm_3 @ 0x1] \n{\n\t"input_i" : "-21.03",\n\t"input_tp" : "-4.1",\n' \
          '\t"input_lra" : "2.0",\n\t"input_thresh" : "-31.2",\n\t"target_offset" : "0.3"\n}\n'
    assert media.parse_loudnorm(err)["input_i"] == "-21.03"
    with pytest.raises(media.MediaError):
        media.parse_loudnorm("no json here")


def test_track_rotation_is_stable_and_remembered(tmp_path):
    for n in ("b.mp3", "a.m4a", "c.wav", "notes.txt"):
        (tmp_path / n).write_bytes(b"x")
    tracks = media.list_tracks(tmp_path)
    assert [t.name for t in tracks] == ["a.m4a", "b.mp3", "c.wav"]
    one = media.pick_track(tracks, "2026-12-12")
    assert media.pick_track(tracks, "2026-12-12") == one
    assert media.pick_track(tracks, "2026-12-13") != one                 # neighbouring days differ
    assert media.pick_track(tracks, "th-2026-12-13", remembered="c.wav").name == "c.wav"
    assert media.pick_track([], "2026-12-12") is None


def test_music_from_local_dir(tmp_path):
    (tmp_path / "x.mp3").write_bytes(b"x")
    y = settings.youtube_settings({"youtube": {"music": {"local_dir": str(tmp_path)}}})
    m = media.Music(y, tmp_path)
    assert [t.name for t in m.tracks()] == ["x.mp3"] and m.problem is None


def test_music_missing_says_why(tmp_path, monkeypatch):
    monkeypatch.delenv("YT_MUSIC_REPO_TOKEN", raising=False)
    monkeypatch.delenv("YT_MUSIC_DEPLOY_KEY", raising=False)
    monkeypatch.delenv("YT_MUSIC_DIR", raising=False)
    m = media.Music(Y, tmp_path)
    assert m.tracks() == [] and "YT_MUSIC_DEPLOY_KEY" in m.problem


def test_music_deploy_key_is_used_first_and_deleted(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, env=None, **kw):
        keyfile = Path(env["GIT_SSH_COMMAND"].split('"')[1])
        seen["cmd"], seen["key"], seen["keyfile"] = cmd, keyfile.read_text(), keyfile
        Path(cmd[-1]).mkdir(parents=True)
        (Path(cmd[-1]) / "a.mp3").write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(media.subprocess, "run", fake_run)
    monkeypatch.delenv("YT_MUSIC_DIR", raising=False)
    monkeypatch.setenv("YT_MUSIC_DEPLOY_KEY", "﻿-----BEGIN KEY-----\r\nabc\r\n-----END KEY-----\r\n")
    monkeypatch.setenv("YT_MUSIC_REPO_TOKEN", "tok")
    m = media.Music(Y, tmp_path)
    assert [t.name for t in m.tracks()] == ["a.mp3"] and m.problem is None
    assert seen["cmd"][-2] == "git@github.com:humiwell/humiwell-music.git"
    assert seen["key"] == "-----BEGIN KEY-----\nabc\n-----END KEY-----\n"
    assert "abc" not in " ".join(seen["cmd"])
    assert not seen["keyfile"].exists()                                  # key file removed after the clone
    shutil.rmtree(m.cloned, ignore_errors=True)


def test_music_repo_token_never_on_the_command_line(tmp_path):
    seen = {}

    def fake_run(cmd, env=None, **kw):
        seen["cmd"], seen["env"] = cmd, env
        return subprocess.CompletedProcess(cmd, 0, "", "")
    media.clone_music_repo("humiwell/humiwell-music", "secret-token-123", tmp_path / "m", run=fake_run)
    assert "secret-token-123" not in " ".join(seen["cmd"])
    assert seen["cmd"][-2] == "https://github.com/humiwell/humiwell-music.git"
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert seen["env"]["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic ")


def _ffmpeg():
    ff = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if not ff:
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        found = sorted(local.glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe")) if local.exists() else []
        ff = str(found[-1]) if found else None
    return ff


@pytest.mark.skipif(not _ffmpeg(), reason="ffmpeg is not installed here")
def test_real_ffmpeg_mux_and_bed(tmp_path, monkeypatch):
    ff = _ffmpeg()
    monkeypatch.setenv("FFMPEG", ff)
    run = lambda *a: subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", *a], check=True)  # noqa: E731
    run("-f", "lavfi", "-i", "color=c=green:s=108x192:r=30:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(tmp_path / "silent.mp4"))
    run("-f", "lavfi", "-i", "color=c=blue:s=108x192:r=30:d=4", "-f", "lavfi", "-i", "sine=f=300:d=4",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(tmp_path / "voice.mp4"))
    run("-f", "lavfi", "-i", "sine=f=440:d=1.5", str(tmp_path / "short-track.mp3"))     # shorter than the video
    for name, mode, lane in (("silent", "add", Y["broll"]), ("voice", "bed", Y["talking_head"])):
        out = media.add_music(tmp_path / f"{name}.mp4", tmp_path / "short-track.mp3", tmp_path / f"{name}_yt.mp4",
                              mode, Y, lane, log=lambda *_: None)
        info = media.probe(out)
        assert info["has_audio"] and info["video_codec"] == "h264"
        assert abs(info["duration"] - 4.0) < 0.1
        r = subprocess.run([ff, "-hide_banner", "-nostats", "-i", str(out), "-map", "0:a", "-af", "ebur128",
                            "-f", "null", "-"], capture_output=True, text=True)
        integrated = float(r.stderr.rsplit("I:", 1)[1].split("LUFS")[0])
        assert -15.5 < integrated < -12.5, integrated
