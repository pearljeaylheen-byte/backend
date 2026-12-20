"""Scans the songs folder and holds the offline index."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

VIDEO_EXTS = {".mp4", ".webm", ".m4v"}
TIME_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
TAG_RE = re.compile(r"\[[^\]]*\]")
NAME_RE = re.compile(r"^(.+?)\s-\s(.+)$")
ID_SUFFIX_RE = re.compile(r"\s*\[[A-Za-z0-9_-]{11}\]$")  # YouTube id tag added by downloads


@dataclass
class Lyrics:
    synced: bool
    lines: list  # [{"t": float | None, "text": str}]


@dataclass
class Song:
    id: str
    title: str
    artist: str
    video_path: Path
    lyrics: Lyrics | None
    search_meta: str   # title + artist + filename
    search_text: str   # search_meta + all lyric words


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def parse_lrc(text: str) -> Lyrics:
    lines = []
    for raw in text.splitlines():
        stamps = TIME_RE.findall(raw)
        words = TAG_RE.sub("", raw).strip()
        for mins, secs in stamps:
            lines.append({"t": int(mins) * 60 + float(secs), "text": words})
    lines.sort(key=lambda l: l["t"])
    return Lyrics(synced=True, lines=lines)


def parse_txt(text: str) -> Lyrics:
    lines = [{"t": None, "text": l.strip()} for l in text.splitlines() if l.strip()]
    return Lyrics(synced=False, lines=lines)


def scan(root: Path) -> dict[str, Song]:
    songs: dict[str, Song] = {}
    if not root.is_dir():
        print(f"[karaoke] Songs folder not found: {root}")
        return songs

    for video in root.rglob("*"):
        if not video.is_file() or video.suffix.lower() not in VIDEO_EXTS:
            continue

        lyrics = None
        lrc, txt = video.with_suffix(".lrc"), video.with_suffix(".txt")
        if lrc.is_file():
            lyrics = parse_lrc(read_text(lrc))
        elif txt.is_file():
            lyrics = parse_txt(read_text(txt))

        stem = ID_SUFFIX_RE.sub("", video.stem)
        m = NAME_RE.match(stem)
        artist, title = (m.group(1), m.group(2)) if m else ("", stem)

        lyric_words = " ".join(l["text"] for l in lyrics.lines) if lyrics else ""
        meta = f"{title} {artist} {stem}".lower()
        rel = video.relative_to(root).as_posix()
        sid = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:16]

        songs[sid] = Song(
            id=sid,
            title=title,
            artist=artist,
            video_path=video,
            lyrics=lyrics,
            search_meta=meta,
            search_text=f"{meta} {lyric_words.lower()}",
        )

    return dict(sorted(songs.items(), key=lambda kv: kv[1].title.lower()))


def search_songs(songs: dict[str, Song], query: str) -> list[dict]:
    words = query.lower().split()
    out = []
    for s in songs.values():
        if all(w in s.search_text for w in words):
            out.append({
                "id": s.id,
                "title": s.title,
                "artist": s.artist,
                "has_lyrics": s.lyrics is not None,
                "synced": bool(s.lyrics and s.lyrics.synced),
                "matched_in_lyrics": bool(words) and not all(w in s.search_meta for w in words),
            })
    return out
