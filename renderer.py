"""ffmpeg render pipeline: clips + titles -> 1080x1920 ranking Short.

Each clip is normalized to a uniform segment (scale-to-fit foreground over a
blurred, darkened scale-to-fill background). A persistent numbered list sits
on the left edge for the whole video; each clip's title is revealed next to
its rank number when its clip starts and stays visible afterwards. Text is
drawn with Pillow onto transparent PNGs and composited with ffmpeg's overlay
filter — no drawtext needed. Titles support per-substring colors ("runs") and
emoji (rendered via the system color-emoji font when available).

A title value may be a plain string or a list of runs:
    [{"t": "Ranking ", "c": "#ffffff"}, {"t": "Crazy", "c": "#ff3b3b"}]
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

TOP_TITLE_SIZE = 68
TOP_LINE1_Y = 55
TOP_LINE2_Y = 155
TOP_BAR_PAD = 45

NUM_SIZE = 66
TITLE_SIZE = 44
LIST_X = 60
LIST_CENTER_Y = 950
LIST_SPACING = 170
LIST_SPAN = 900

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


# ---------------------------------------------------------------- text runs

def _hex_rgba(c):
    if not c:
        return WHITE
    c = str(c).lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255)
    except (ValueError, IndexError):
        return WHITE


def norm_runs(value):
    """Plain string or [{t,c}]/[(t,c)] list -> [(text, rgba), ...]."""
    if value is None:
        return []
    if isinstance(value, str):
        return [(value, WHITE)] if value else []
    out = []
    for r in value:
        if isinstance(r, dict):
            t, c = r.get("t", ""), r.get("c")
        else:
            t, c = r[0], (r[1] if len(r) > 1 else None)
        if t:
            out.append((t, _hex_rgba(c)))
    return out


def runs_text(runs):
    return "".join(t for t, _ in runs)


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


def _segments(runs, draw, font, stroke_w):
    """Split runs into drawable segments with measured widths.

    Returns [(is_emoji, text, rgba, width, emoji_img), ...]
    """
    emoji_h = int(font.size * 1.05)
    segs = []
    for text, color in runs:
        for ch in text:
            e = _is_emoji(ch)
            if segs and segs[-1][0] == e and segs[-1][2] == color:
                segs[-1][1] += ch
            else:
                segs.append([e, ch, color])
    out = []
    for is_em, text, color in segs:
        if is_em:
            em = _render_emoji(text, emoji_h)
            out.append((True, text, color, (em.width + 8) if em else 0, em))
        else:
            w = draw.textlength(text, font=font) + stroke_w * 2
            out.append((False, text, color, w, None))
    return out


def draw_runs(img, draw, xy, runs, font, stroke_w, center_x=None, max_width=None):
    """Draw colored text runs (with emoji) at xy; optionally center/truncate."""
    items = _segments(runs, draw, font, stroke_w)

    if max_width and sum(i[3] for i in items) > max_width:
        ell_w = draw.textlength("…", font=font) + stroke_w * 2
        kept, acc = [], 0.0
        for is_em, text, color, w, em in items:
            if acc + w <= max_width - ell_w:
                kept.append((is_em, text, color, w, em))
                acc += w
                continue
            if not is_em:
                while text and (draw.textlength(text + "…", font=font)
                                + stroke_w * 2) > max_width - acc:
                    text = text[:-1]
                text = (text.rstrip() + "…") if text else "…"
            else:
                text, is_em, em = "…", False, None
            w = draw.textlength(text, font=font) + stroke_w * 2
            kept.append((False, text, color, w, None))
            break
        items = kept

    total = sum(i[3] for i in items)
    x, y = xy
    if center_x is not None:
        x = center_x - total / 2
    for is_em, text, color, w, em in items:
        if is_em and em:
            img.alpha_composite(em, (int(x), int(y) + 2))
        elif not is_em:
            draw.text((x, y), text, font=font, fill=color,
                      stroke_width=stroke_w, stroke_fill=BLACK)
        x += w
    return x


# ------------------------------------------------------------------ overlay

def make_list_overlay(out_path, font_path, top_lines, n, titles_by_rank,
                      revealed_ranks):
    """Top title + rank list; titles shown for every rank in revealed_ranks.

    top_lines: list of runs lists; titles_by_rank: {rank: runs}.
    """
    img = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    top_font = ImageFont.truetype(font_path, TOP_TITLE_SIZE)
    num_font = ImageFont.truetype(font_path, NUM_SIZE)
    title_font = ImageFont.truetype(font_path, TITLE_SIZE)

    lines = [lr for lr in top_lines[:2] if lr]
    if lines:
        last_y = TOP_LINE2_Y if len(lines) > 1 else TOP_LINE1_Y
        bar_h = last_y + TOP_TITLE_SIZE + TOP_BAR_PAD
        draw.rectangle([(0, 0), (WIDTH, bar_h)], fill=BLACK)
        for line_runs, y in zip(lines, (TOP_LINE1_Y, TOP_LINE2_Y)):
            draw_runs(img, draw, (0, y), line_runs, top_font, 6,
                      center_x=WIDTH // 2, max_width=WIDTH - 60)

    spacing = min(LIST_SPACING, LIST_SPAN / max(n - 1, 1))
    start_y = LIST_CENTER_Y - spacing * (n - 1) / 2
    for rank in range(1, n + 1):
        y = start_y + (rank - 1) * spacing
        num = f"{rank}."
        draw.text((LIST_X, y), num, font=num_font,
                  fill=RANK_COLORS.get(rank, WHITE),
                  stroke_width=5, stroke_fill=BLACK)
        title_runs = titles_by_rank.get(rank)
        if rank in revealed_ranks and title_runs:
            tx = LIST_X + draw.textlength(num, font=num_font) + 26
            ty = y + (NUM_SIZE - TITLE_SIZE) // 2 + 6
            draw_runs(img, draw, (tx, ty), title_runs, title_font, 5,
                      max_width=WIDTH - tx - 50)
    img.save(out_path)
    return out_path


# ------------------------------------------------------------------- ffmpeg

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


def render(clips, top_title, out_path, clip_duration=None, count_down=True,
           music=None, music_volume=0.25, mute_clips=False, progress=None):
    """clips: ordered list of {"path": ..., "title": ...}, worst -> best.

    top_title: "line1\\nline2" string, or a list of 1-2 runs lists.
    clip titles: plain strings or runs lists (see module docstring).
    clip_duration: max seconds per clip, or None to play each clip in full.
    progress: optional callback(fraction, message).
    """
    def report(frac, msg):
        if progress:
            progress(frac, msg)

    font = find_font()
    if isinstance(top_title, str):
        top_lines = [norm_runs(ln.strip())
                     for ln in top_title.splitlines() if ln.strip()][:2]
    else:
        top_lines = [norm_runs(line) for line in top_title][:2]

    n = len(clips)
    ranks = [n - i if count_down else i + 1 for i in range(n)]
    titles_by_rank = {ranks[i]: norm_runs(clips[i].get("title"))
                      for i in range(n)}

    with tempfile.TemporaryDirectory(prefix="rankshorts_") as workdir:
        segments = []
        revealed = set()
        for i, clip in enumerate(clips):
            rank = ranks[i]
            revealed.add(rank)  # titles accumulate; earlier ones stay visible
            report(i / (n + 1), f"Rendering clip {i + 1}/{n} (#{rank})")
            src_dur = probe_duration(clip["path"])
            if clip_duration:
                seg_dur = min(clip_duration, src_dur) if src_dur > 0.25 else clip_duration
            else:
                seg_dur = src_dur if src_dur > 0.25 else 5.0

            overlay = make_list_overlay(
                os.path.join(workdir, f"ov_{i:02d}.png"),
                font, top_lines, n, titles_by_rank, revealed)
            seg = os.path.join(workdir, f"seg_{i:02d}.mp4")
            render_segment(clip["path"], [(overlay, None)], seg, seg_dur, mute_clips)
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
