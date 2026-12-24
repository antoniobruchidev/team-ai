"""Small JPEG previews of stored files, cached on disk and made again when the file changes.

Files are written by sandboxed code, so nothing here renders them as anything but a JPEG:
images are decoded and downscaled, video gets one frame from ffmpeg, and every other kind
(or a file that cannot be decoded, or an SVG) gets a drawn icon.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import shutil
import tempfile
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageDraw, ImageOps

from app.raster import open_image

SIDE = 320  # long side, in pixels
QUALITY = 70
FFMPEG_TIMEOUT = 20  # seconds
MAX_PIXELS = 100_000_000  # PIL refuses to decode beyond twice this
# What ffmpeg may take a video for, by its content: the formats of the video names (storage.KINDS), none that names other
# files, such as a playlist.
FFMPEG_FORMATS = "mov,matroska,avi,mpeg,mpegts,mpegvideo,m4v"
FFMPEG_SLOTS = asyncio.Semaphore(2)
ICON_BG = {"audio": (58, 70, 110), "video": (70, 58, 100), "text": (60, 80, 72)}
ICON_DEFAULT_BG = (70, 70, 78)

Image.MAX_IMAGE_PIXELS = MAX_PIXELS


def _cache_name(st: os.stat_result, ident: str) -> tuple[str, str]:
    """(prefix shared by every version of this file, full name of the current version)."""
    prefix = hashlib.sha256(ident.encode()).hexdigest()[:32]
    return prefix, f"{prefix}-{st.st_mtime_ns}-{st.st_size}.jpg"


def _flatten(img: Image.Image) -> Image.Image:
    """RGB on white: JPEG has no alpha."""
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.getchannel("A"))
        return base
    return img.convert("RGB")


def _shrink(img: Image.Image) -> Image.Image:
    img = _flatten(img)
    img.thumbnail((SIDE, SIDE))
    return img


def icon(kind: str, label: str) -> Image.Image:
    """A flat tile with the file's extension (or its kind) on it."""
    img = Image.new("RGB", (SIDE, SIDE * 9 // 16), ICON_BG.get(kind, ICON_DEFAULT_BG))
    draw = ImageDraw.Draw(img)
    text = (label or kind).upper()[:8]
    box = draw.textbbox((0, 0), text)
    draw.text(((img.width - (box[2] - box[0])) / 2, (img.height - (box[3] - box[1])) / 2), text, fill=(235, 235, 240))
    return img


def _image_thumb(file: BinaryIO) -> Image.Image:
    with open_image(file) as src:
        src.draft("RGB", (SIDE * 2, SIDE * 2))  # JPEG decodes at a fraction of the size
        return _shrink(src)


async def _video_frame(file: BinaryIO) -> Image.Image | None:
    """One frame as a thumbnail, or None (no ffmpeg, an unreadable clip, a timeout)."""
    exe = shutil.which("ffmpeg")
    if exe is None:
        return None
    async with FFMPEG_SLOTS:
        # Seeking a second in skips a black first frame; a clip shorter than that gives nothing, so retry from 0.
        for seek in ("1", "0"):
            cmd = [exe, "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
                   "-protocol_whitelist", "file", "-format_whitelist", FFMPEG_FORMATS, "-ss", seek, "-i", f"/dev/fd/{file.fileno()}", "-frames:v", "1",
                   "-vf", f"scale='min({SIDE},iw)':-2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"]
            os.lseek(file.fileno(), 0, os.SEEK_SET)  # on macOS /dev/fd shares the place in the file
            proc = await asyncio.create_subprocess_exec(
                *cmd, pass_fds=[file.fileno()], stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), FFMPEG_TIMEOUT)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return None
            if out:
                try:
                    with open_image(io.BytesIO(out)) as frame:
                        return _shrink(frame)
                except Exception:  # noqa: BLE001 - a broken frame is as good as none
                    return None
    return None


def _write(cache: Path, prefix: str, name: str, img: Image.Image) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=cache)
    with os.fdopen(fd, "wb") as out:
        img.save(out, "JPEG", quality=QUALITY, optimize=True)
    target = cache / name
    os.replace(tmp, target)
    for old in cache.glob(prefix + "-*.jpg"):  # earlier versions of this file
        if old.name != name:
            old.unlink(missing_ok=True)
    return target


async def thumbnail(file: BinaryIO, filename: str, kind: str, ident: str, cache: Path) -> Path:
    """The cached JPEG for the open `file`, made when missing or when the file changed.
    `ident` names the file across versions (workflow, node and path)."""
    st = os.fstat(file.fileno())
    prefix, name = _cache_name(st, ident)
    target = cache / name
    if target.is_file():
        return target
    ext = os.path.splitext(filename)[1].lower()
    img: Image.Image | None = None
    if kind == "image" and ext != ".svg":
        try:
            img = await asyncio.to_thread(_image_thumb, file)
        except Exception:  # noqa: BLE001 - undecodable, too large, or a type PIL lacks: draw an icon
            img = None
    elif kind == "video":
        img = await _video_frame(file)
    if img is None:
        img = icon(kind, ext.lstrip("."))
    return await asyncio.to_thread(_write, cache, prefix, name, img)
