"""ffmpeg render pipeline: clips + titles -> 1080x1920 ranking Short.

Each clip is normalized to a uniform segment (scale-to-fit foreground over a
blurred, darkened scale-to-fill background) with the top title, rank number and
clip title baked in, then segments are concatenated and optional music is mixed.
"""

import os
import shutil
import subprocess
import tempfile
import textwrap

WIDTH = 1080
HEIGHT = 1920
FPS = 30
FADE = 0.18

TOP_TITLE_SIZE = 56
TOP_LINE1_Y = 80
TOP_LINE2_Y = 150
RANK_SIZE = 160
RANK_X = 60
RANK_Y = 220
CLIP_TITLE_SIZE = 62
CLIP_TITLE_Y = HEIGHT - 460
CLIP_TITLE_LINE_SPACING = 76
CLIP_TITLE_WRAP = 26

FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    "/System/Library/Fonts/Supplemental/Tahoma Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:\\Windows\\Fonts\\arialbd.ttf",
]


def find_font():
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    raise RuntimeError(
        "No usable bold font found. Add a .ttf path to FONT_CANDIDATES in renderer.py"
    )


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed ({' '.join(cmd[:6])}...):\n{proc.stderr[-2000:]}"
        )
    return proc


def probe_duration(path):
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True,
    )
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return 0.0


def has_audio(path):
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
        capture_output=True, text=True,
    )
    return "audio" in proc.stdout


def wrap_title(title, width=CLIP_TITLE_WRAP, max_lines=2):
    lines = textwrap.wrap(title.strip(), width=width)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: width - 1] + "…"
    return lines


class _TextFiles:
    """drawtext textfile= sidesteps filter-graph escaping of user input."""

    def __init__(self, workdir):
        self.workdir = workdir
        self.count = 0

    def make(self, text):
        self.count += 1
        path = os.path.join(self.workdir, f"text_{self.count}.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


def _drawtext(font, textfile, size, color, border, x, y):
    return (
        f"drawtext=fontfile='{font}':textfile='{textfile}'"
        f":fontsize={size}:fontcolor={color}"
        f":borderw={border}:bordercolor=black:x={x}:y={y}"
    )


def render_segment(clip_path, out_path, top_lines, rank, clip_title,
                   duration, mute, font, texts):
    src_dur = probe_duration(clip_path)
    seg_dur = min(duration, src_dur) if src_dur > 0.25 else duration
    fade_out_start = max(seg_dur - FADE, 0)

    draws = [
        _drawtext(font, texts.make(top_lines[0]), TOP_TITLE_SIZE, "white", 6,
                  "(w-text_w)/2", TOP_LINE1_Y),
    ]
    if len(top_lines) > 1 and top_lines[1]:
        draws.append(_drawtext(font, texts.make(top_lines[1]), TOP_TITLE_SIZE,
                               "white", 6, "(w-text_w)/2", TOP_LINE2_Y))
    draws.append(_drawtext(font, texts.make(f"#{rank}"), RANK_SIZE,
                           "yellow", 8, RANK_X, RANK_Y))
    for i, line in enumerate(wrap_title(clip_title)):
        draws.append(_drawtext(font, texts.make(line), CLIP_TITLE_SIZE,
                               "white", 6, "(w-text_w)/2",
                               CLIP_TITLE_Y + i * CLIP_TITLE_LINE_SPACING))

    vf = (
        f"[0:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={WIDTH}:{HEIGHT},boxblur=20:2,eq=brightness=-0.2[bg];"
        f"[0:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,"
        + ",".join(draws)
        + f",fade=t=in:st=0:d={FADE},fade=t=out:st={fade_out_start:.3f}:d={FADE},"
        f"fps={FPS},format=yuv420p[v]"
    )

    cmd = ["ffmpeg", "-y", "-i", clip_path]
    if mute or not has_audio(clip_path):
        cmd += ["-f", "lavfi", "-t", f"{seg_dur:.3f}",
                "-i", "anullsrc=r=44100:cl=stereo"]
        af = "[1:a]anull[a]"
    else:
        af = (
            f"[0:a]aresample=44100,aformat=channel_layouts=stereo,"
            f"afade=t=in:st=0:d={FADE},afade=t=out:st={fade_out_start:.3f}:d={FADE},"
            f"apad[a]"
        )
    cmd += [
        "-filter_complex", vf + ";" + af,
        "-map", "[v]", "-map", "[a]",
        "-t", f"{seg_dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-movflags", "+faststart",
        out_path,
    ]
    run(cmd)


def add_music(video_path, music_path, out_path, volume=0.25):
    total = probe_duration(video_path)
    fade_start = max(total - 1.0, 0)
    run([
        "ffmpeg", "-y", "-i", video_path,
        "-stream_loop", "-1", "-i", music_path,
        "-filter_complex",
        f"[1:a]aresample=44100,aformat=channel_layouts=stereo,"
        f"volume={volume}[m];"
        f"[0:a][m]amix=inputs=2:duration=first:normalize=0,"
        f"afade=t=out:st={fade_start:.3f}:d=1[a]",
        "-map", "0:v", "-map", "[a]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-t", f"{total:.3f}",
        out_path,
    ])


def render(clips, top_title, out_path, clip_duration=5.0, count_down=True,
           music=None, music_volume=0.25, mute_clips=False, progress=None):
    """clips: ordered list of {"path": ..., "title": ...}, worst -> best.

    progress: optional callback(fraction, message).
    """
    def report(frac, msg):
        if progress:
            progress(frac, msg)

    font = find_font()
    top_lines = [ln.strip() for ln in top_title.splitlines() if ln.strip()][:2]
    if not top_lines:
        top_lines = [""]

    n = len(clips)
    with tempfile.TemporaryDirectory(prefix="rankshorts_") as workdir:
        texts = _TextFiles(workdir)
        segments = []
        for i, clip in enumerate(clips):
            rank = n - i if count_down else i + 1
            report(i / (n + 1), f"Rendering clip {i + 1}/{n} (#{rank})")
            seg = os.path.join(workdir, f"seg_{i:02d}.mp4")
            render_segment(clip["path"], seg, top_lines, rank,
                           clip.get("title", ""), clip_duration,
                           mute_clips, font, texts)
            segments.append(seg)

        report(n / (n + 1), "Joining segments")
        concat_list = os.path.join(workdir, "concat.txt")
        with open(concat_list, "w") as fh:
            for seg in segments:
                fh.write(f"file '{seg}'\n")
        joined = os.path.join(workdir, "joined.mp4")
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0",
             "-i", concat_list, "-c", "copy", joined])

        if music:
            report((n + 0.5) / (n + 1), "Mixing music")
            add_music(joined, music, out_path, music_volume)
        else:
            shutil.move(joined, out_path)

    report(1.0, "Done")
    return out_path
