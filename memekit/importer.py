"""把本地已经有的表情批量塞进仓库。

主要场景是「Q 上已经下载过的表情包」——QQ 会把用过的表情缓存到
``nt_data/Emoji`` 下面，插件可以直接扫描那里，不用一张张重发。
"""

from __future__ import annotations

import glob as _glob
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from . import emotion as emo
from .store import MemeStore

IMAGE_SUFFIXES = (".png", ".apng", ".gif", ".jpg", ".jpeg", ".webp", ".bmp")

# 尽量把常见的 QQ 表情缓存位置都列上
QQ_EMOJI_GLOBS = (
    "~/.config/QQ/nt_qq_*/nt_data/Emoji",
    "~/.config/QQ/nt_data/Emoji",
    "~/Documents/Tencent Files/*/nt_qq/nt_data/Emoji",
    "/qq-data/nt_qq_*/nt_data/Emoji",
    "/qq-snowluma/nt_qq_*/nt_data/Emoji",
    "ntqq/nt_qq_*/nt_data/Emoji",
)

MIN_BYTES = 512
MAX_ONE_BYTES = 20 * 1024 * 1024

# QQ 的缓存里经常是「没有扩展名、但内容确实是图片」的文件，比如 EmojiSystermResource/408/png
_MAGIC_PNG = b"\x89PNG\r\n\x1a\n"
_MAGIC_JPEG = b"\xff\xd8\xff"
_MAGIC_GIF = (b"GIF87a", b"GIF89a")
_MAGIC_BMP = b"BM"


def sniff_suffix(raw: bytes) -> str:
    """按文件头猜真实后缀，猜不出返回空串。"""

    if raw.startswith(_MAGIC_PNG):
        return ".png"
    if raw.startswith(_MAGIC_JPEG):
        return ".jpg"
    if raw.startswith(_MAGIC_GIF):
        return ".gif"
    if raw.startswith(_MAGIC_BMP):
        return ".bmp"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return ".webp"
    return ""


def _looks_image(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return bool(sniff_suffix(fh.read(16)))
    except OSError:
        return False


@dataclass
class ImportResult:
    """一次导入的结果。"""

    added: int = 0
    duplicate: int = 0
    skipped: int = 0
    failed: int = 0
    scanned: int = 0
    dirs: list[str] = field(default_factory=list)

    @property
    def handled(self) -> int:
        return self.added + self.duplicate

    def describe(self) -> str:
        parts = [f"看了 {self.scanned} 个文件"]
        if self.added:
            parts.append(f"新收 {self.added} 张")
        if self.duplicate:
            parts.append(f"重复 {self.duplicate} 张")
        if self.skipped:
            parts.append(f"跳过 {self.skipped} 张")
        if self.failed:
            parts.append(f"失败 {self.failed} 张")
        return "，".join(parts)


def _expand(pattern: str) -> list[Path]:
    """把可能带 ~ 和通配符的路径展开成真实目录列表。"""

    pattern = os.path.expanduser(pattern)
    try:
        hits = _glob.glob(pattern)
    except (OSError, ValueError, re.error):
        return []
    return [Path(hit) for hit in hits if Path(hit).is_dir()]


def discover_dirs() -> list[Path]:
    """猜 QQ 把表情缓存在哪，只返回真的存在的目录。"""

    found: list[Path] = []
    seen: set[str] = set()
    for pattern in QQ_EMOJI_GLOBS:
        for path in _expand(pattern):
            key = str(path)
            if key not in seen:
                seen.add(key)
                found.append(path)
    return found


def walk_images(root: Path, *, limit: int = 20000) -> Iterator[Path]:
    """递归找目录下的图片，跳过隐藏目录和 lottie 之类的杂物。"""

    count = 0
    root = Path(root)
    if root.is_file():
        if root.suffix.lower() in IMAGE_SUFFIXES:
            yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in sorted(filenames):
            path = Path(dirpath) / name
            low = name.lower()
            if low.endswith(IMAGE_SUFFIXES):
                ok = True
            elif "." not in low:
                ok = _looks_image(path)
            else:
                ok = False
            if not ok:
                continue
            yield path
            count += 1
            if count >= limit:
                return


def iter_zip_images(path: Path) -> Iterator[tuple[str, bytes]]:
    """把表情包 zip 里的图片一块块吐出来（文件名, 内容）。"""

    try:
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if not info.filename.lower().endswith(IMAGE_SUFFIXES):
                    continue
                if info.file_size > MAX_ONE_BYTES:
                    continue
                try:
                    yield Path(info.filename).name, zf.read(info)
                except (OSError, RuntimeError, zipfile.BadZipFile):
                    continue
    except (zipfile.BadZipFile, OSError):
        return


def guess_emotion(*parts: str) -> str:
    """从文件名、目录名里猜情绪，猜不出返回空串。"""

    for part in parts:
        if not part:
            continue
        for token in re.split(r"[^0-9A-Za-z\u4e00-\u9fff]+", str(part)):
            token = token.strip()
            if not token:
                continue
            found = emo.normalize(token)
            if found:
                return found
    return ""


def guess_tags(path: Path, root: Path | None = None) -> list[str]:
    """用文件名和所属目录名当检索标签，纯数字的不要。"""

    tags: list[str] = []
    stem = path.stem.strip()
    if stem and not stem.isdigit():
        tags.append(stem[:16])
    parent = path.parent.name.strip()
    if parent and not parent.isdigit() and parent != "-":
        tags.append(parent[:16])
    if root is not None:
        try:
            rel = path.parent.relative_to(root)
            for part in reversed(rel.parts):
                if part and not part.isdigit() and part not in tags:
                    tags.append(part[:16])
                if len(tags) >= 4:
                    break
        except ValueError:
            pass
    return tags[:4]


def _store_bytes(
    store: MemeStore,
    raw: bytes,
    suffix: str,
    *,
    path_hint: Path | None,
    source: str,
) -> str:
    """存一张图，返回 added / duplicate / skipped / failed。"""

    if len(raw) < MIN_BYTES or len(raw) > MAX_ONE_BYTES:
        return "skipped"
    suffix = (suffix or "").lower()
    if suffix == ".apng":
        suffix = ".png"
    if suffix not in IMAGE_SUFFIXES:
        suffix = sniff_suffix(raw) or ".png"

    emotion = guess_emotion(*(path_hint.parts if path_hint else ()))
    tags = guess_tags(path_hint) if path_hint else []
    meme, created = store.add_bytes(
        raw, suffix, emotion=emotion, tags=tags, desc="", source=source
    )
    if meme is None:
        return "failed"
    return "added" if created else "duplicate"


def import_path(
    store: MemeStore,
    target: Path,
    *,
    max_count: int = 300,
    source: str = "qq",
) -> ImportResult:
    """从一个目录或 zip 里导入表情。"""

    result = ImportResult()
    target = Path(target)
    if not target.exists():
        return result
    result.dirs.append(str(target))

    store.begin_batch()
    try:
        if target.is_file() and target.suffix.lower() == ".zip":
            for name, raw in iter_zip_images(target):
                if result.added >= max_count:
                    break
                result.scanned += 1
                hint = target.parent / name
                kind = _store_bytes(store, raw, Path(name).suffix, path_hint=hint, source=source)
                if kind == "added":
                    result.added += 1
                elif kind == "duplicate":
                    result.duplicate += 1
                elif kind == "skipped":
                    result.skipped += 1
                else:
                    result.failed += 1
            return result

        for path in walk_images(target):
            if result.added >= max_count:
                break
            result.scanned += 1
            try:
                raw = path.read_bytes()
            except OSError:
                result.failed += 1
                continue
            kind = _store_bytes(store, raw, path.suffix, path_hint=path, source=source)
            if kind == "added":
                result.added += 1
            elif kind == "duplicate":
                result.duplicate += 1
            elif kind == "skipped":
                result.skipped += 1
            else:
                result.failed += 1
        return result
    finally:
        store.flush()


def import_many(
    store: MemeStore,
    targets: list[Path],
    *,
    max_count: int = 300,
    source: str = "qq",
) -> ImportResult:
    """挨个导入多个位置，总数不超过 max_count。"""

    total = ImportResult()
    for target in targets:
        if total.added >= max_count:
            break
        left = max_count - total.added
        one = import_path(store, target, max_count=left, source=source)
        total.added += one.added
        total.duplicate += one.duplicate
        total.skipped += one.skipped
        total.failed += one.failed
        total.scanned += one.scanned
        total.dirs.extend(one.dirs)
    return total
