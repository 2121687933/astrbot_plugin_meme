"""从消息里把图片捞出来：本地路径、file://、base64、http 链接都要认。"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

MAX_IMAGE_MB = 8.0
MIN_IMAGE_BYTES = 512

IMAGE_MAGIC = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"BM", ".bmp"),
)


class ImageError(Exception):
    """抓图失败，消息可以直接给用户看。"""


@dataclass
class Found:
    comp: object
    ref: str


def _comp_type(comp) -> str:
    raw = getattr(comp, "type", "")
    if hasattr(raw, "value"):
        raw = raw.value
    return str(raw or "").lower()


def iter_images(event) -> list:
    """找出消息里所有图片组件。"""

    try:
        chain = getattr(event.message_obj, "message", None) or []
    except Exception:
        return []
    return [comp for comp in chain if _comp_type(comp) == "image"]


def has_image(event) -> bool:
    return bool(iter_images(event))


def guess_ext(head: bytes, fallback: str = ".jpg") -> str:
    for magic, ext in IMAGE_MAGIC:
        if head.startswith(magic):
            return ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return fallback


def file_sha1(path: Path) -> str:
    hasher = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _file_uri_to_path(uri: str) -> str:
    path = uri[len("file://") :]
    if path.startswith("localhost/"):
        path = path[len("localhost/") :]
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return path


def _pick_ref(comp) -> str:
    for name in ("path", "file", "url"):
        value = getattr(comp, name, "") or ""
        if not isinstance(value, str):
            continue
        value = value.strip()
        if value:
            return value
    return ""


def _decode_b64(raw: str) -> bytes:
    payload = raw.split(",", 1)[1] if raw.startswith("data:") else raw
    payload = re.sub(r"\s+", "", payload)
    if not payload:
        return b""
    pad = (-len(payload)) % 4
    if pad:
        payload += "=" * pad
    try:
        return base64.b64decode(payload, validate=False)
    except Exception:
        return b""


async def _download(url: str, dest: Path, *, limit: int, timeout: float) -> Path:
    import aiohttp

    headers = {"User-Agent": "Mozilla/5.0 (AstrBot meme collector)"}
    try:
        async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as sess:
            async with sess.get(url) as resp:
                if resp.status != 200:
                    raise ImageError(f"图下不来（HTTP {resp.status}）")
                written = 0
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(dest, "wb") as fh:
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        written += len(chunk)
                        if written > limit:
                            raise ImageError("图太大了，先不收了")
                        fh.write(chunk)
    except ImageError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ImageError(f"图下不来：{exc}") from exc
    return dest


async def resolve_image(
    comp,
    workdir: Path,
    *,
    max_mb: float = MAX_IMAGE_MB,
    timeout: float = 30.0,
    log=None,
) -> Path:
    """把一个图片组件变成磁盘上的文件。"""

    limit = int(max_mb * 1024 * 1024)
    workdir.mkdir(parents=True, exist_ok=True)

    # 组件自带的转换，最省事
    to_path = getattr(comp, "convert_to_file_path", None)
    if callable(to_path):
        try:
            got = await to_path()
            if got and Path(str(got)).is_file():
                path = Path(str(got))
                if path.stat().st_size > limit:
                    raise ImageError("图太大了，先不收了")
                return path
        except ImageError:
            raise
        except Exception:
            pass

    ref = _pick_ref(comp)
    if not ref:
        raise ImageError("这条图片消息里没找到可用的地址")

    if ref.startswith("file://"):
        path = Path(_file_uri_to_path(ref))
        if path.is_file():
            if path.stat().st_size > limit:
                raise ImageError("图太大了，先不收了")
            return path
        raise ImageError("图在本机找不到了")

    if ref.startswith(("base64://", "data:")):
        raw = _decode_b64(ref[len("base64://") :] if ref.startswith("base64://") else ref)
        if len(raw) < MIN_IMAGE_BYTES:
            raise ImageError("图读不出来")
        if len(raw) > limit:
            raise ImageError("图太大了，先不收了")
        ext = guess_ext(raw)
        dest = workdir / f"{int(time.time() * 1000)}{ext}"
        dest.write_bytes(raw)
        return dest

    if ref.startswith(("http://", "https://")):
        dest = workdir / f"{int(time.time() * 1000)}.img"
        await _download(ref, dest, limit=limit, timeout=timeout)
        return dest

    path = Path(ref)
    if path.is_file():
        if path.stat().st_size > limit:
            raise ImageError("图太大了，先不收了")
        return path
    raise ImageError("这条图片消息没带能用的路径")


def normalize_file(src: Path, dest_dir: Path) -> Path:
    """按文件头给个正确后缀，顺便挡掉不是图的东西。"""

    dest_dir.mkdir(parents=True, exist_ok=True)
    head = src.read_bytes()[:32]
    if len(head) < MIN_IMAGE_BYTES // 16:
        raise ImageError("这张图太小了，可能是坏图")
    ext = guess_ext(head)
    target = dest_dir / f"{file_sha1(src)[:16]}{ext}"
    if target.is_file() and target.stat().st_size == src.stat().st_size:
        return target
    target.write_bytes(src.read_bytes())
    return target


def cleanup(dir_path: Path | None, ttl: float = 1800.0) -> None:
    """删掉临时目录里过期的文件。"""

    if dir_path is None:
        return
    cutoff = time.time() - ttl
    try:
        for entry in dir_path.iterdir():
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink(missing_ok=True)
            except OSError:
                continue
    except OSError:
        return
