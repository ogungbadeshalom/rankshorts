# RankShorts

A local web app that compiles ranking-style YouTube Shorts (1080×1920). You
provide a 2-line top title plus 5–6 video links or local files, each with its
own short title. The app downloads the clips, shows a live layout preview, and
renders a finished vertical video with a constant top title, a big rank number
per clip, and each clip's title on screen.

## Requirements

- Python 3.10+
- **ffmpeg** (with ffprobe) on your PATH:
  - macOS: `brew install ffmpeg`
  - Ubuntu/Debian: `sudo apt install ffmpeg`
  - Windows: `winget install ffmpeg` (or download from ffmpeg.org)

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5000

## Usage

1. Enter the top title (2 lines) — it stays on screen the whole video.
2. Add clips **worst first, best last**. For each row either paste a
   YouTube/TikTok/Instagram link or upload a local video, and type its title.
3. Click **Fetch links** to download any pasted links (per-link status shown).
4. Adjust options: seconds per clip, countdown numbering, mute clip audio,
   optional background music (uploaded file, looped at low volume).
5. Click **Render video** — progress is shown; when done the video plays
   inline with a download link. Output lands in `media/output/`.

## Layout spec

- Vertical 9:16, 1080×1920, 30 fps, H.264 + AAC 44.1 kHz stereo.
- Clips are scale-to-fit over a blurred, darkened scale-to-fill background, so
  any input aspect ratio works.
- Top title: bold white with black outline, centered near the top.
- Rank number: large yellow `#N`, upper-left. Countdown by default
  (first clip = highest number, last clip = #1).
- Clip title: centered in the lower third, word-wrapped to ≤2 lines.
- ~0.18 s fade between clips; optional music bed at ~25% volume with a 1 s
  fade-out at the end.

## Files

```
app.py                # Flask server + background job management
renderer.py           # ffmpeg pipeline (also importable standalone)
downloader.py         # yt-dlp wrapper: link -> mp4 in media/downloads/
templates/index.html  # UI: form, live preview, progress, result player
media/downloads/      # fetched/uploaded clips
media/output/         # rendered videos
```

## Content note

Reposted clips without transformation or a license risk demonetization or
strikes on YouTube. The tool is source-agnostic — prefer licensed, original,
or permitted clips for a monetizable channel.
