"""Grab. - YouTube downloader (yt-dlp + Flask).
Run:  pip install flask yt-dlp   (and install ffmpeg)   then   python app.py
"""
import os, re, uuid, shutil, threading
from flask import Flask, request, jsonify, send_file, abort
import yt_dlp
from yt_dlp.utils import download_range_func

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "downloads")
shutil.rmtree(OUT, ignore_errors=True)
os.makedirs(OUT)

app = Flask(__name__)
jobs = {}


def clean(msg):
    return re.sub(r"\x1b\[[0-9;]*m", "", str(msg))


def secs(v):
    """Accept seconds or [hh:]mm:ss -> float (or None)."""
    if v in (None, ""):
        return None
    t = 0.0
    for p in str(v).split(":"):
        t = t * 60 + float(p)
    return t


def hb(n):
    for u in ("B", "KiB", "MiB", "GiB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TiB"


ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")  # set to your Netlify URL


@app.after_request
def cors(r):
    r.headers["Access-Control-Allow-Origin"] = ORIGIN
    r.headers["Access-Control-Allow-Headers"] = "Content-Type"
    r.headers["Access-Control-Allow-Methods"] = "GET,POST,OPTIONS"
    return r


@app.get("/")
def index():
    return "Grab. backend is running"


@app.post("/api/info")
def info():
    url = (request.get_json(silent=True) or {}).get("url", "").strip()
    if not url:
        return jsonify(error="Paste a URL first."), 400
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "noplaylist": True, "skip_download": True}) as y:
            d = y.extract_info(url, download=False)
    except Exception as e:
        return jsonify(error=clean(e)), 400
    heights = sorted(
        {f["height"] for f in d.get("formats", []) if f.get("height") and f.get("vcodec") not in (None, "none")},
        reverse=True,
    )
    return jsonify(
        title=d.get("title", ""),
        thumbnail=d.get("thumbnail", ""),
        duration=d.get("duration") or 0,
        uploader=d.get("uploader") or "",
        heights=heights,
        ffmpeg=bool(shutil.which("ffmpeg")),
    )


def run(jid, b):
    job = jobs[jid]
    folder = os.path.join(OUT, jid)
    os.makedirs(folder)

    def hook(d):
        if d["status"] == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate")
            job["status"] = "downloading"
            job["speed"] = hb(d["speed"]) + "/s" if d.get("speed") else ""
            job["eta"] = d.get("eta")
            if tot:
                job["indet"] = False
                job["pct"] = (job["done"] + d["downloaded_bytes"] / tot) / job["total"] * 100
            else:
                job["indet"] = True
        elif d["status"] == "finished":
            job["done"] += 1

    def pp(d):
        if d["status"] == "started":
            job.update(status="processing", pct=100, indet=True)

    opts = {
        "outtmpl": os.path.join(folder, "%(title).80s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "windowsfilenames": True,
        "progress_hooks": [hook],
        "postprocessor_hooks": [pp],
    }
    if b.get("mode") == "audio":
        q = str(b.get("abr", "192"))
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": b.get("format", "mp3"),
            "preferredquality": "0" if q == "best" else q,
        }]
    else:
        h = b.get("height")
        opts["format"] = f"bv*[height<={int(h)}]+ba/b[height<={int(h)}]" if h else "bv*+ba/b"
        opts["format_sort"] = ["res", "vcodec:h264", "acodec:aac"]
        opts["merge_output_format"] = "mp4"
        job["total"] = 2

    try:
        s, e = secs(b.get("start")), secs(b.get("end"))
        if s or e:
            opts["download_ranges"] = download_range_func(None, [(s or 0, e if e else float("inf"))])
            opts["force_keyframes_at_cuts"] = True
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([b["url"]])
        files = [f for f in os.listdir(folder) if not f.endswith((".part", ".ytdl", ".temp"))]
        best = max(files, key=lambda f: os.path.getsize(os.path.join(folder, f)))
        job.update(status="done", pct=100, file=best)
    except Exception as ex:
        job.update(status="error", error=clean(ex))


@app.post("/api/download")
def download():
    b = request.get_json(silent=True) or {}
    if not b.get("url"):
        return jsonify(error="Missing url"), 400
    jid = uuid.uuid4().hex[:10]
    jobs[jid] = {"status": "starting", "pct": 0, "done": 0, "total": 1, "indet": True}
    threading.Thread(target=run, args=(jid, b), daemon=True).start()
    return jsonify(id=jid)


@app.get("/api/progress/<jid>")
def progress(jid):
    return jsonify(jobs.get(jid, {"status": "error", "error": "Unknown job"}))


@app.get("/api/file/<jid>")
def file(jid):
    j = jobs.get(jid)
    if not j or j.get("status") != "done":
        abort(404)
    return send_file(os.path.join(OUT, jid, j["file"]), as_attachment=True)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)))
