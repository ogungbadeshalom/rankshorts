"""ffmpeg render pipeline: clips + titles -> 1080x1920 ranking Short.

Each clip is normalized to a uniform segment (scale-to-fit foreground over a
blurred, darkened scale-to-fill background). A persistent numbered list sits
on the left edge for the whole video; the current clip's title is revealed
next to its rank number while that clip plays, and every title is revealed
during the final seconds as a recap. Text is drawn with Pillow onto
transparent PNGs and composited with ffmpeg's overlay filter — no drawtext
needed, so it works on ffmpeg builds without libfreetype. Emoji in titles are
rendered via the system color-emoji font when available.
"""

import os
import shutil
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont

WIDTH = 1080
HEIGHT = 1920
FPS = 30
FADE = 0.18

TOP_TITLE_SIZE = 56
TOP_LINE1_Y = 80
TOP_LINE2_Y = 150

NUM_SIZE = 66
TITLE_SIZE = 44
LIST_X = 60
LIST_CENTER_Y = 950
LIST_SPACING = 170
LIST_SPAN = 900
RECAP_SECONDS = 2.5

WHITE = (255, 255, 255, 255)
BLACK = (0, 0, 0, 255)
RANK_COLORS = {
    1: (255, 201, 51, 255),   # gold
    2: (198, 200, 206, 255),  # silver
    3: (222, 148, 60, 255),   # bronze
}

FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    "/System/Library/Fonts/Supplemental/Tahoma Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:\\Windows\\Fonts\\arialbd.ttf",
]
EMOJI_FONT_CANDIDATES = [
    "/System/Library/Fonts/Apple Color Emoji.ttc",
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "C:\\Windows\\Fonts\\seguiemj.ttf",
]


def find_font():
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    raise RuntimeError(
        "No usable bold font found. Add a .ttf path to FONT_CANDIDATES in renderer.py"
    )


_emoji_font_cache = {}


def _emoji_font(size):
    if size in _emoji_font_cache:
        return _emoji_font_cache[size]
    font = None
    for path in EMOJI_FONT_CANDIDATES:
        if not os.path.exists(path):
            continue
        # Bitmap emoji fonts only open at their strike sizes; try nearest.
        for s in (size, 160, 137, 128, 109, 96, 72, 64, 48, 32):
            try:
                font = ImageFont.truetype(path, s)
                break
            except OSError:
                continue
        if font:
            break
    _emoji_font_cache[size] = font
    return font


def _is_emoji(ch):
    cp = ord(ch)
    return cp >= 0x1F000 or 0x2600 <= cp <= 0x2BFF or cp in (0xFE0F, 0x200D, 0x20E3)


def _render_emoji(text, height):
    font = _emoji_font(height)
    if not font:
        return None
    pad = font.size
    canvas = Image.new("RGBA", (pad * (len(text) + 2), pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    try:
        d.text((pad // 2, pad // 2), text, font=font, embedded_color=True)
    except TypeError:
        d.text((pad // 2, pad // 2), text, font=font)
    box = canvas.getbbox()
    if not box:
        return None
    canvas = canvas.crop(box)
    w = max(1, round(canvas.width * height / canvas.height))
    return canvas.resize((w, height), Image.LANCZOS)


def draw_mixed_text(img, draw, xy, text, font, fill, stroke_width):
    """draw.text that renders emoji runs via the color-emoji font."""
    x, y = xy
    runs = []
    for ch in text:
        e = _is_emoji(ch)
        if runs and runs[-1][0] == e:
            runs[-1][1] += ch
        else:
            runs.append([e, ch])
    for is_em, run in runs:
        if is_em:
            em = _render_emoji(run, int(font.size * 1.05))
            if em:
                img.alpha_composite(em, (int(x), int(y) + 2))
                x += em.width + 8
        else:
            draw.text((x, y), run, font=font, fill=fill,
                      stroke_width=stroke_width, stroke_fill=BLACK)
            x += draw.textlength(run, font=font) + stroke_width * 2
    return x


def _fit_text(draw, text, font, max_width):
    if draw.textlength(text, font=font) <= max_width:
        return text
    while text and draw.textlength(text + "…", font=font) > max_width:
        text = text[:-1]
    return text.rstrip() + "…"


def make_list_overlay(out_path, font_path, top_lines, n, titles_by_rank,
                      reveal_rank=None, reveal_all=False):
    """Top title + rank list; titles shown for reveal_rank (or all)."""
    img = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    top_font = ImageFont.truetype(font_path, TOP_TITLE_SIZE)
    num_font = ImageFont.truetype(font_path, NUM_SIZE)
    title_font = ImageFont.truetype(font_path, TITLE_SIZE)

    for line, y in zip(top_lines[:2], (TOP_LINE1_Y, TOP_LINE2_Y)):
        if line:
            draw.text((WIDTH // 2, y), line, font=top_font, fill=WHITE,
                      stroke_width=6, stroke_fill=BLACK, anchor="ma")

    spacing = min(LIST_SPACING, LIST_SPAN / max(n - 1, 1))
    start_y = LIST_CENTER_Y - spacing * (n - 1) / 2
    for rank in range(1, n + 1):
        y = start_y + (rank - 1) * spacing
        num = f"{rank}."
        draw.text((LIST_X, y), num, font=num_font,
                  fill=RANK_COLORS.get(rank, WHITE),
                  stroke_width=5, stroke_fill=BLACK)
        if (reveal_all or rank == reveal_rank) and titles_by_rank.get(rank):
            tx = LIST_X + draw.textlength(num, font=num_font) + 26
            ty = y + (NUM_SIZE - TITLE_SIZE) // 2 + 6
            title = _fit_text(draw, titles_by_rank[rank], title_font,
                              WIDTH - tx - 50)
            draw_mixed_text(img, draw, (tx, ty), title, title_font, WHITE, 5)
    img.save(out_path)
    return out_path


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


def render_segment(clip_path, overlays, out_path, seg_dur, mute):
    """overlays: list of (png_path, enable_expr_or_None), composited in order."""
    fade_out_start = max(seg_dur - FADE, 0)

    parts = [
        f"[0:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={WIDTH}:{HEIGHT},boxblur=20:2,eq=brightness=-0.2[bg]",
        f"[0:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease[fg]",
        "[bg][fg]overlay=(W-w)/2:(H-h)/2[v0]",
    ]
    cmd = ["ffmpeg", "-y", "-i", clip_path]
    label = "v0"
    for j, (png, enable) in enumerate(overlays):
        cmd += ["-i", png]
        nxt = f"v{j + 1}"
        en = f":enable='{enable}'" if enable else ""
        parts.append(f"[{label}][{j + 1}:v]overlay=0:0{en}[{nxt}]")
        label = nxt
    parts.append(
        f"[{label}]fade=t=in:st=0:d={FADE},fade=t=out:st={fade_out_start:.3f}:d={FADE},"
        f"fps={FPS},format=yuv420p[v]"
    )

    audio_idx = 1 + len(overlays)
    if mute or not has_audio(clip_path):
        cmd += ["-f", "lavfi", "-t", f"{seg_dur:.3f}",
                "-i", "anullsrc=r=44100:cl=stereo"]
        af = f"[{audio_idx}:a]anull[a]"
    else:
        af = (
            f"[0:a]aresample=44100,aformat=channel_layouts=stereo,"
            f"afade=t=in:st=0:d={FADE},afade=t=out:st={fade_out_start:.3f}:d={FADE},"
            f"apad[a]"
        )
    cmd += [
        "-filter_complex", ";".join(parts) + ";" + af,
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
    ranks = [n - i if count_down else i + 1 for i in range(n)]
    titles_by_rank = {ranks[i]: clips[i].get("title", "") for i in range(n)}

    with tempfile.TemporaryDirectory(prefix="rankshorts_") as workdir:
        segments = []
        for i, clip in enumerate(clips):
            rank = ranks[i]
            report(i / (n + 1), f"Rendering clip {i + 1}/{n} (#{rank})")
            src_dur = probe_duration(clip["path"])
            seg_dur = min(clip_duration, src_dur) if src_dur > 0.25 else clip_duration

            normal = make_list_overlay(
                os.path.join(workdir, f"ov_{i:02d}.png"),
                font, top_lines, n, titles_by_rank, reveal_rank=rank)
            overlays = [(normal, None)]
            if i == n - 1:
                # Final seconds of the last clip: reveal the whole list.
                split = seg_dur - min(RECAP_SECONDS, seg_dur * 0.5)
                recap = make_list_overlay(
                    os.path.join(workdir, "ov_recap.png"),
                    font, top_lines, n, titles_by_rank, reveal_all=True)
                overlays = [(normal, f"lt(t,{split:.3f})"),
                            (recap, f"gte(t,{split:.3f})")]

            seg = os.path.join(workdir, f"seg_{i:02d}.mp4")
            render_segment(clip["path"], overlays, seg, seg_dur, mute_clips)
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
