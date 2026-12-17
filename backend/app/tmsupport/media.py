# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/media.py)
#   Purpose   : Ticket attachments in object storage (documents bucket, tmsupport/ prefix) and the
#               ffmpeg helpers: audio extraction, video thumbnail, duration.
#   Data flow : DF-10
#   Input     : media bytes received from Telegram/LINE
#   Output    : stored objects + unguessable tokens for LINE media URLs
#   Used by   : tmsupport/bot.py, tmsupport/delivery.py, tmsupport/line.py, api/v1/tmsupport.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import asyncio
import re
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.storage import ObjectStorage, get_storage

log = get_logger(__name__)

PREFIX = "tmsupport/media/"
TOKEN_RE = re.compile(r"^[0-9a-f]{32}\.[a-z0-9]{2,4}$")
SUFFIX = {"image": ".jpg", "video": ".mp4", "video_note": ".mp4", "voice": ".ogg", "audio": ".m4a"}
CONTENT_TYPE = {".jpg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4", ".ogg": "audio/ogg",
                ".oga": "audio/ogg", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}
FFMPEG_TIMEOUT = 120


@dataclass
class StoredMedia:
    storage_key: str
    media_token: str
    content_type: str
    size_bytes: int
    thumbnail_token: str | None = None
    duration_ms: int | None = None


def storage() -> ObjectStorage:
    return get_storage()


def bucket() -> str:
    return get_settings().s3_bucket_documents


def key_for(token: str) -> str:
    return f"{PREFIX}{token}"


def new_token(suffix: str) -> str:
    return secrets.token_hex(16) + suffix


async def _run(*args: str) -> tuple[int, bytes]:
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, b""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=FFMPEG_TIMEOUT)
    except TimeoutError:
        proc.kill()
        return 124, b""
    return proc.returncode or 0, out


async def extract_audio(data: bytes, suffix: str) -> bytes:
    """16 kHz mono WAV (loudness-normalised) from a video, for transcription."""
    with tempfile.TemporaryDirectory(prefix="tmsupport_") as tmp:
        src, dst = Path(tmp) / f"input{suffix}", Path(tmp) / "audio.wav"
        src.write_bytes(data)
        code, _ = await _run("ffmpeg", "-nostdin", "-y", "-i", str(src), "-vn", "-ar", "16000", "-ac", "1",
                             "-af", "loudnorm=I=-16:LRA=11:TP=-1.5", str(dst))
        if code != 0 or not dst.exists():
            raise RuntimeError("ffmpeg could not extract the video audio")
        return dst.read_bytes()


async def video_thumbnail(data: bytes, suffix: str) -> bytes | None:
    with tempfile.TemporaryDirectory(prefix="tmsupport_") as tmp:
        src, dst = Path(tmp) / f"input{suffix}", Path(tmp) / "thumb.jpg"
        src.write_bytes(data)
        code, _ = await _run("ffmpeg", "-nostdin", "-y", "-i", str(src), "-frames:v", "1", str(dst))
        return dst.read_bytes() if code == 0 and dst.exists() else None


async def duration_ms(data: bytes, suffix: str) -> int | None:
    with tempfile.TemporaryDirectory(prefix="tmsupport_") as tmp:
        src = Path(tmp) / f"input{suffix}"
        src.write_bytes(data)
        code, out = await _run("ffprobe", "-v", "error", "-show_entries", "format=duration",
                               "-of", "default=noprint_wrappers=1:nokey=1", str(src))
        try:
            return max(1, int(float(out.decode().strip()) * 1000)) if code == 0 else None
        except ValueError:
            return None


async def store(media_type: str, data: bytes, suffix: str | None = None, content_type: str | None = None) -> StoredMedia:
    suffix = suffix if suffix in CONTENT_TYPE else SUFFIX.get(media_type, ".bin")
    token = new_token(suffix)
    ctype = content_type or CONTENT_TYPE.get(suffix, "application/octet-stream")
    objects = storage()
    await objects.aput_bytes(bucket(), key_for(token), data, ctype)
    stored = StoredMedia(storage_key=key_for(token), media_token=token, content_type=ctype, size_bytes=len(data))
    if media_type in {"video", "video_note"}:
        thumb = await video_thumbnail(data, suffix)
        if thumb:
            stored.thumbnail_token = new_token(".jpg")
            await objects.aput_bytes(bucket(), key_for(stored.thumbnail_token), thumb, "image/jpeg")
    if media_type in {"video", "video_note", "voice", "audio"}:
        stored.duration_ms = await duration_ms(data, suffix)
    return stored


async def load(token: str) -> bytes:
    return await storage().aget_bytes(bucket(), key_for(token))


def public_url(token: str) -> str:
    return f"{get_settings().tmsupport_media_base_url}/webhooks/line/media/{token}"
