"""RankShorts — Flask server + job management.

Run: python app.py  ->  http://localhost:5000
"""

import os
import threading
import time
import uuid

from flask import Flask, jsonify, render_template, request, send_from_directory
from werkzeug.utils import secure_filename

import renderer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MEDIA_DIR = os.path.join(BASE_DIR, "media")
DOWNLOAD_DIR = os.path.join(MEDIA_DIR, "downloads")
OUTPUT_DIR = os.path.join(MEDIA_DIR, "output")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024

jobs = {}
jobs_lock = threading.Lock()


def new_job(kind):
    job_id = uuid.uuid4().hex[:12]
    with jobs_lock:
        jobs[job_id] = {
            "kind": kind, "state": "running", "progress": 0.0,
            "message": "starting", "result": None, "error": None,
            "created": time.time(),
        }
    return job_id


def update_job(job_id, **fields):
    with jobs_lock:
        if job_id in jobs:
            jobs[job_id].update(fields)


def media_rel(path):
    return os.path.relpath(path, MEDIA_DIR)


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/fetch")
def fetch():
    links = (request.get_json(force=True) or {}).get("links", [])
    links = [l.strip() for l in links if l and l.strip()]
    if not links:
        return jsonify({"error": "no links given"}), 400

    job_id = new_job("fetch")
    update_job(job_id, items=[{"url": u, "state": "pending", "progress": 0.0,
                               "path": None, "error": None} for u in links])

    def work():
        import downloader  # deferred: yt-dlp import is slow
        items = jobs[job_id]["items"]
        ok = 0
        for i, item in enumerate(items):
            item["state"] = "downloading"
            update_job(job_id, message=f"Downloading {i + 1}/{len(items)}",
                       progress=i / len(items))
            try:
                def prog(frac, msg, item=item):
                    item["progress"] = frac
                item["path"] = media_rel(downloader.download(item["url"], prog))
                item["state"] = "done"
                item["progress"] = 1.0
                ok += 1
            except Exception as exc:  # per-link errors don't kill the batch
                item["state"] = "error"
                item["error"] = str(exc)[:500]
        state = "done" if ok == len(items) else ("error" if ok == 0 else "done")
        update_job(job_id, state=state, progress=1.0,
                   message=f"{ok}/{len(items)} downloaded",
                   error=None if ok else "all downloads failed")

    threading.Thread(target=work, daemon=True).start()
    return jsonify({"job_id": job_id})


@app.post("/upload")
def upload():
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "no file"}), 400
    name = f"{uuid.uuid4().hex[:10]}_{secure_filename(file.filename)}"
    dest_dir = DOWNLOAD_DIR
    if request.form.get("kind") == "music":
        dest_dir = os.path.join(MEDIA_DIR, "music")
        os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, name)
    file.save(path)
    return jsonify({"path": media_rel(path)})


@app.post("/render")
def render_route():
    data = request.get_json(force=True) or {}
    top_title = (data.get("top_title") or "").strip()
    clips = []
    for c in data.get("clips") or []:
        title = (c.get("title") or "").strip()
        path = c.get("path")
        link = (c.get("link") or "").strip()
        if title and (path or link):
            clips.append({"path": path, "link": link, "title": title,
                          "title_runs": c.get("title_runs")})
    if not top_title:
        return jsonify({"error": "top title is required"}), 400
    if not clips:
        return jsonify({"error": "each clip needs a title plus a link or uploaded file"}), 400

    for c in clips:
        if not c["path"]:
            continue
        c["abs"] = os.path.normpath(os.path.join(MEDIA_DIR, c["path"]))
        if not c["abs"].startswith(MEDIA_DIR + os.sep) or not os.path.exists(c["abs"]):
            return jsonify({"error": f"clip not found: {c['path']}"}), 400

    music = data.get("music")
    if music:
        music = os.path.normpath(os.path.join(MEDIA_DIR, music))
        if not music.startswith(MEDIA_DIR + os.sep) or not os.path.exists(music):
            return jsonify({"error": "music file not found"}), 400

    raw_dur = data.get("clip_duration")
    clip_duration = float(raw_dur) if raw_dur else None  # None = full clip
    count_down = bool(data.get("count_down", True))
    music_volume = max(0.0, min(1.0, float(data.get("music_volume") or 0.25)))
    mute_clips = bool(data.get("mute_clips", False))

    job_id = new_job("render")
    out_path = os.path.join(OUTPUT_DIR, f"short_{job_id}.mp4")

    def work():
        try:
            pending = [c for c in clips if not c.get("abs")]
            for i, c in enumerate(clips):
                if c.get("abs"):
                    continue
                import downloader  # deferred: yt-dlp import is slow
                update_job(job_id, progress=0.02 + 0.28 * i / len(clips),
                           message=f"Fetching clip {i + 1}/{len(clips)}")
                c["abs"] = downloader.download(c["link"])
            base = 0.3 if pending else 0.0
            top_runs = data.get("top_title_runs")
            renderer.render(
                [{"path": c["abs"], "title": c.get("title_runs") or c["title"]}
                 for c in clips],
                top_runs if top_runs else top_title, out_path,
                clip_duration=clip_duration, count_down=count_down,
                music=music, music_volume=music_volume, mute_clips=mute_clips,
                progress=lambda f, m: update_job(
                    job_id, progress=base + (1 - base) * f, message=m),
            )
            update_job(job_id, state="done", progress=1.0, message="Done",
                       result=media_rel(out_path))
        except Exception as exc:
            update_job(job_id, state="error", message="Render failed",
                       error=str(exc)[:2000])

    threading.Thread(target=work, daemon=True).start()
    return jsonify({"job_id": job_id})


@app.get("/status/<job_id>")
def status(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify({"error": "unknown job"}), 404
        return jsonify(job)


@app.get("/media/<path:relpath>")
def media(relpath):
    return send_from_directory(MEDIA_DIR, relpath)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
