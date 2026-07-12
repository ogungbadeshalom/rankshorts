"""yt-dlp wrapper: video link -> mp4 in media/downloads/.

Downloads are cached by URL (media/downloads/.links.json): fetching the same
link twice reuses the already-downloaded file.
"""

import json
import os
import threading
import uuid

import yt_dlp

DOWNLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "media", "downloads")
_INDEX_PATH = os.path.join(DOWNLOAD_DIR, ".links.json")
_index_lock = threading.Lock()


def _load_index():
    try:
        with open(_INDEX_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _remember(url, path):
    with _index_lock:
        idx = _load_index()
        idx[url] = os.path.basename(path)
        with open(_INDEX_PATH, "w", encoding="utf-8") as fh:
            json.dump(idx, fh, indent=1)


def _cached(url):
    with _index_lock:
        name = _load_index().get(url)
    if name:
        path = os.path.join(DOWNLOAD_DIR, name)
        if os.path.exists(path):
            return path
    return None


def download(url, progress=None):
    """Download a single link. Returns the local mp4 path.

    progress: optional callback(fraction, message) for this link.
    """
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    cached = _cached(url)
    if cached:
        if progress:
            progress(1.0, "cached")
        return cached
    token = uuid.uuid4().hex[:10]
    outtmpl = os.path.join(DOWNLOAD_DIR, f"{token}_%(id)s.%(ext)s")
    final = {}

    def hook(d):
        if d["status"] == "downloading" and progress:
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                progress(d.get("downloaded_bytes", 0) / total, "downloading")
        elif d["status"] == "finished":
            final["path"] = d.get("filename")

    opts = {
        "outtmpl": outtmpl,
        "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = ydl.prepare_filename(info)
        # After a merge the real file has an .mp4 extension.
        base, _ = os.path.splitext(path)
        if os.path.exists(base + ".mp4"):
            path = base + ".mp4"
        elif final.get("path") and os.path.exists(final["path"]):
            path = final["path"]
    if not path or not os.path.exists(path):
        raise RuntimeError(f"Download finished but file not found for {url}")
    _remember(url, path)
    if progress:
        progress(1.0, "done")
    return path
