"""FastAPI backend for the offline karaoke app."""
from __future__ import annotations

import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError, sanitize_filename

from library import VIDEO_EXTS, Song, scan, search_songs

BACKEND_DIR = Path(__file__).resolve().parent
MUSIC_DIR = Path(os.environ.get("KARAOKE_MUSIC_DIR", BACKEND_DIR / "songs")).expanduser().resolve()
FRONTEND_DIST = BACKEND_DIR.parent / "frontend" / "dist"
MEDIA_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm"}
CHUNK = 256 * 1024
ANSI_RE = re.compile(r"\x1b?\[[0-9;]*m")

# Websites allowed to call this backend (the Vercel frontend and local pages)
ALLOWED_ORIGINS = [
    "https://frontend-two-taupe-38.vercel.app",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://localhost:5173",
]

state: dict = {"songs": {}}


def load(verbose: bool = False) -> int:
    state["songs"] = scan(MUSIC_DIR)
    if verbose:
        print(f"[karaoke] {len(state['songs'])} songs from {MUSIC_DIR}")
    return len(state["songs"])


@asynccontextmanager
async def lifespan(app: FastAPI):
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    load(verbose=True)
    yield


app = FastAPI(title="Offline Karaoke", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_song(sid: str) -> Song:
    song = state["songs"].get(sid)
    if song is None:
        raise HTTPException(404, "Song not found")
    return song


def find_by_youtube_id(vid: str) -> Path | None:
    for p in MUSIC_DIR.iterdir():
        if p.is_file() and p.suffix.lower() in VIDEO_EXTS and f"[{vid}]" in p.stem:
            return p
    return None


def base_opts() -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "js_runtimes": {"node": {}},          # uses Node.js (already installed)
        "remote_components": ["ejs:github"],  # YouTube challenge solver
    }


def clean_error(e: Exception) -> str:
    return ANSI_RE.sub("", str(e))[-300:]


class DownloadRequest(BaseModel):
    url: str
    artist: str = ""
    title: str = ""
    lyrics: str = ""


@app.get("/api/songs")
def list_songs(q: str = ""):
    load()  # always pick up files added or removed on disk
    results = search_songs(state["songs"], q)
    return {"songs": results, "total": len(state["songs"])}


@app.post("/api/download")
def download(req: DownloadRequest):
    url = req.url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "Paste a full link that starts with https://")
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)

    # 1) Read the video info (no download yet) to get its YouTube id
    try:
        with YoutubeDL(base_opts()) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as e:
        raise HTTPException(400, f"Could not read this link. {clean_error(e)}")
    if info is None or "entries" in info:
        raise HTTPException(400, "Use a link to one video, not a playlist.")
    vid = info["id"]

    # 2) Already downloaded? Just say so.
    existing = find_by_youtube_id(vid)
    if existing:
        load()
        return {"file": existing.name, "already": True}

    # 3) File name: "Artist - Title [youtubeid].mp4"
    title = sanitize_filename(req.title.strip()) or sanitize_filename(info.get("title") or "song")
    artist = sanitize_filename(req.artist.strip())
    name = f"{artist} - {title}" if artist else title
    name = f"{name} [{vid}]"
    outtmpl = str(MUSIC_DIR / f"{name}.%(ext)s")

    # Best quality first (needs ffmpeg to join video + sound),
    # then a ready-made single MP4 if ffmpeg is not available.
    attempts = [
        {"format": "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b", "merge_output_format": "mp4"},
        {"format": "b[ext=mp4]/b"},
    ]
    last_error = ""
    for extra in attempts:
        opts = {**base_opts(), **extra, "outtmpl": outtmpl}
        try:
            with YoutubeDL(opts) as ydl:
                ydl.download([url])
            break
        except DownloadError as e:
            last_error = clean_error(e)
    else:
        raise HTTPException(400, f"Download failed. {last_error}")

    saved = find_by_youtube_id(vid)
    if saved is None:
        raise HTTPException(500, "Download finished but the file was not found.")

    lyrics = req.lyrics.strip()
    if lyrics:
        saved.with_suffix(".txt").write_text(lyrics + "\n", encoding="utf-8")

    load(verbose=True)
    return {"file": saved.name, "already": False}


@app.post("/api/rescan")
def rescan():
    return {"count": load(verbose=True)}


@app.get("/api/songs/{sid}/lyrics")
def get_lyrics(sid: str):
    lyr = get_song(sid).lyrics
    if lyr is None:
        return {"synced": False, "lines": []}
    return {"synced": lyr.synced, "lines": lyr.lines}


@app.get("/api/songs/{sid}/video")
def stream_video(sid: str, request: Request):
    path = get_song(sid).video_path
    size = path.stat().st_size
    start, end, status = 0, size - 1, 200

    range_header = request.headers.get("range")
    if range_header:
        m = re.match(r"bytes=(\d*)-(\d*)", range_header)
        if m:
            s_part, e_part = m.groups()
            if s_part == "":                      # last N bytes
                start = max(size - int(e_part), 0)
            else:
                start = int(s_part)
                if e_part:
                    end = min(int(e_part), size - 1)
            if start >= size or start > end:
                raise HTTPException(416, "Range not satisfiable")
            status = 206

    length = end - start + 1

    def iter_file():
        with path.open("rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(length)}
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    media = MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return StreamingResponse(iter_file(), status_code=status, media_type=media, headers=headers)


if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")