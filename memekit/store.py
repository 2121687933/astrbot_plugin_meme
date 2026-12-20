"""表情包仓库：落盘、索引、挑一张出来发。"""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

INDEX_NAME = "index.json"
SEEN_NAME = "seen.json"
SEEN_LIMIT = 3000
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def now() -> float:
    return time.time()


@dataclass
class Meme:
    id: str
    file: str
    emotion: str = ""
    tags: list[str] = field(default_factory=list)
    desc: str = ""
    source: str = ""
    added: float = 0.0
    used: int = 0
    last_used: float = 0.0
    hits: int = 1

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "Meme":
        return cls(
            id=str(raw.get("id", "")),
            file=str(raw.get("file", "")),
            emotion=str(raw.get("emotion", "") or ""),
            tags=[str(t) for t in (raw.get("tags") or [])],
            desc=str(raw.get("desc", "") or ""),
            source=str(raw.get("source", "") or ""),
            added=float(raw.get("added") or 0.0),
            used=int(raw.get("used") or 0),
            last_used=float(raw.get("last_used") or 0.0),
            hits=int(raw.get("hits") or 1),
        )

    def label(self) -> str:
        bits = [self.id]
        if self.emotion:
            bits.append(self.emotion)
        if self.desc:
            bits.append(self.desc)
        elif self.tags:
            bits.append("/".join(self.tags[:3]))
        return " · ".join(bits)


class MemeStore:
    """一个目录 + 一份 json 索引，图片和索引都在里面。"""

    def __init__(self, base_dir: str | Path, keep: int = 500):
        self.base = Path(base_dir)
        self.files = self.base / "memes"
        self.index_path = self.base / INDEX_NAME
        self.seen_path = self.base / SEEN_NAME
        self.keep = max(1, int(keep))
        self._items: list[Meme] = []
        self._loaded = False
        self._defer = False
        self._dirty = False
        self._seen: dict[str, dict] = {}
        self._seen_loaded = False

    # ---------- 基础 ----------

    def ensure(self) -> None:
        self.files.mkdir(parents=True, exist_ok=True)
        self.base.mkdir(parents=True, exist_ok=True)

    def load(self) -> list[Meme]:
        if self._loaded:
            return self._items
        self.ensure()
        items: list[Meme] = []
        if self.index_path.is_file():
            try:
                raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
            rows = raw.get("items") if isinstance(raw, dict) else raw
            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                meme = Meme.from_dict(row)
                if meme.id and (self.files / meme.file).is_file():
                    items.append(meme)
        if not items:
            items = self._recover_from_files()
            if items:
                self._items = items
                self._loaded = True
                self.save()
                return self._items
        self._items = items
        self._loaded = True
        return self._items

    def _recover_from_files(self) -> list[Meme]:
        """索引为空但图片还在时，按图片文件重建索引。"""
        items: list[Meme] = []
        if not self.files.is_dir():
            return items
        for path in sorted(self.files.iterdir()):
            if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            try:
                added = path.stat().st_mtime
            except OSError:
                added = now()
            items.append(
                Meme(
                    id=path.stem,
                    file=path.name,
                    source="recovered",
                    added=float(added),
                )
            )
        return items

    def save(self) -> None:
        if not self._loaded:
            self.load()
        if self._defer:
            self._dirty = True
            return
        self.ensure()
        payload = {"version": 1, "updated": now(), "items": [m.to_dict() for m in self._items]}
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.index_path)

    # ---------- 见过但还没收的图：用来判断「是不是重复出现」 ----------

    def _load_seen(self) -> dict[str, dict]:
        if self._seen_loaded:
            return self._seen
        self.ensure()
        raw: dict = {}
        if self.seen_path.is_file():
            try:
                raw = json.loads(self.seen_path.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
        if isinstance(raw, dict):
            rows = raw.get("seen") if isinstance(raw.get("seen"), dict) else raw
            for key, value in (rows or {}).items():
                if not isinstance(key, str) or not key:
                    continue
                if isinstance(value, dict):
                    count = int(value.get("count") or 0)
                    last = float(value.get("last") or 0.0)
                else:
                    count = int(value or 0)
                    last = 0.0
                if count > 0:
                    self._seen[key] = {"count": count, "last": last}
        self._seen_loaded = True
        return self._seen

    def _save_seen(self) -> None:
        self.ensure()
        if len(self._seen) > SEEN_LIMIT:
            ordered = sorted(self._seen.items(), key=lambda kv: float(kv[1].get("last") or 0.0), reverse=True)
            self._seen = dict(ordered[:SEEN_LIMIT])
        payload = {"version": 1, "updated": now(), "seen": self._seen}
        tmp = self.seen_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.seen_path)

    def seen_count(self, digest: str) -> int:
        key = (digest or "").strip().lower()
        if not key:
            return 0
        row = self._load_seen().get(key)
        return int(row.get("count") or 0) if isinstance(row, dict) else 0

    def bump_seen(self, digest: str, when: float | None = None) -> int:
        """记一次「见到了但还没收」，返回累计次数。"""

        key = (digest or "").strip().lower()
        if not key:
            return 0
        self._load_seen()
        row = self._seen.get(key)
        count = int(row.get("count") or 0) + 1 if isinstance(row, dict) else 1
        self._seen[key] = {"count": count, "last": float(when if when is not None else now())}
        self._save_seen()
        return count

    def clear_seen(self, digest: str) -> None:
        key = (digest or "").strip().lower()
        if not key:
            return
        self._load_seen()
        if self._seen.pop(key, None) is not None:
            self._save_seen()

    # ---------- 查询 ----------

    def all(self) -> list[Meme]:
        return list(self.load())

    def count(self) -> int:
        return len(self.load())

    def get(self, meme_id: str) -> Meme | None:
        key = (meme_id or "").strip()
        if not key:
            return None
        for meme in self.load():
            if meme.id == key:
                return meme
        return None

    def path_of(self, meme: Meme) -> Path:
        return self.files / meme.file

    def find_by_hash(self, digest: str) -> Meme | None:
        key = (digest or "").strip().lower()
        if not key:
            return None
        for meme in self.load():
            if meme.id == key:
                return meme
            # 传进来的是完整 sha1 时按前缀认
            if len(key) > 16 and meme.id and key.startswith(meme.id):
                return meme
        return None

    def recent(self, limit: int = 10) -> list[Meme]:
        rows = sorted(self.load(), key=lambda m: m.added, reverse=True)
        return rows[: max(1, int(limit))]

    def emotions(self) -> dict[str, int]:
        tally: dict[str, int] = {}
        for meme in self.load():
            key = meme.emotion or "other"
            tally[key] = tally.get(key, 0) + 1
        return tally

    def total_size(self) -> int:
        total = 0
        for meme in self.load():
            try:
                total += self.path_of(meme).stat().st_size
            except OSError:
                continue
        return total

    # ---------- 写入 ----------

    def add(
        self,
        src: Path,
        *,
        emotion: str = "",
        tags: list[str] | None = None,
        desc: str = "",
        source: str = "",
    ) -> tuple[Meme | None, bool]:
        """收一张图进库。返回 (表情, 是否新建)。已存在的只加 hits。"""

        self.load()
        if not src.is_file():
            return None, False
        return self._add_raw(
            src.read_bytes(),
            src.suffix,
            emotion=emotion,
            tags=tags,
            desc=desc,
            source=source,
        )

    def add_bytes(
        self,
        raw: bytes,
        suffix: str = ".png",
        *,
        emotion: str = "",
        tags: list[str] | None = None,
        desc: str = "",
        source: str = "",
    ) -> tuple[Meme | None, bool]:
        """直接收一段图片字节，给批量导入用。返回 (条目, 是否新建)。"""

        self.load()
        if not raw:
            return None, False
        return self._add_raw(
            raw, suffix, emotion=emotion, tags=tags, desc=desc, source=source
        )

    def _add_raw(
        self,
        raw: bytes,
        suffix: str = "",
        *,
        emotion: str = "",
        tags: list[str] | None = None,
        desc: str = "",
        source: str = "",
    ) -> tuple[Meme | None, bool]:
        digest = hashlib.sha1(raw).hexdigest()[:16]
        existing = self.find_by_hash(digest)
        if existing is not None:
            existing.hits += 1
            if emotion:
                # 重发同一张图时用新的判断覆盖旧的（比如后来才认出名字）
                existing.emotion = emotion
            if tags:
                merged = list(existing.tags or [])
                for tag in tags:
                    text = str(tag).strip()
                    if text and text not in merged:
                        merged.append(text)
                existing.tags = merged[:8]
            if desc and not existing.desc:
                existing.desc = str(desc).strip()
            self.save()
            return existing, False

        suffix = (suffix or "").lower() or ".jpg"
        if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}:
            suffix = ".jpg"
        target = self.files / f"{digest}{suffix}"
        if not target.is_file():
            target.write_bytes(raw)

        meme = Meme(
            id=digest,
            file=target.name,
            emotion=(emotion or "").strip(),
            tags=[str(t) for t in (tags or [])][:8],
            desc=(desc or "").strip(),
            source=source,
            added=now(),
        )
        self._items.append(meme)
        self._trim()
        self.save()
        return meme, True

    def mark_used(self, meme_id: str) -> None:
        meme = self.get(meme_id)
        if meme is None:
            return
        meme.used += 1
        meme.last_used = now()
        self.save()

    def set_meta(self, meme_id: str, *, emotion: str = "", desc: str = "", tags: list[str] | None = None) -> Meme | None:
        meme = self.get(meme_id)
        if meme is None:
            return None
        if emotion:
            meme.emotion = emotion.strip()
        if desc:
            meme.desc = desc.strip()
        if tags is not None:
            meme.tags = [str(t) for t in tags][:8]
        self.save()
        return meme

    def remove(self, meme_id: str) -> bool:
        meme = self.get(meme_id)
        if meme is None:
            return False
        try:
            self.path_of(meme).unlink(missing_ok=True)
        except OSError:
            pass
        self._items = [m for m in self._items if m.id != meme_id]
        self.save()
        return True

    def _trim(self) -> None:
        if len(self._items) <= self.keep:
            return
        # 先淘汰用得少的，再淘汰旧的
        ordered = sorted(self._items, key=lambda m: (m.used, m.added))
        drop = ordered[: len(self._items) - self.keep]
        drop_ids = {m.id for m in drop}
        for meme in drop:
            try:
                self.path_of(meme).unlink(missing_ok=True)
            except OSError:
                pass
        self._items = [m for m in self._items if m.id not in drop_ids]

    def begin_batch(self) -> None:
        """批量写入时先攒着，最后 flush 一次，省得每张图都重写索引。"""

        self._defer = True

    def flush(self) -> None:
        """结束批量模式并把攒下的改动落盘。"""

        self._defer = False
        if self._dirty:
            self._dirty = False
            self.save()

    def trim(self) -> int:
        before = len(self._items)
        self._trim()
        self.save()
        return before - len(self._items)

    # ---------- 挑一张 ----------

    def pick(
        self,
        *,
        emotion: str = "",
        keyword: str = "",
        rng: random.Random | None = None,
        avoid: str = "",
        avoid_many: set[str] | None = None,
    ) -> Meme | None:
        """按情绪/关键词挑一张；挑不到就退到全库随机。"""

        rng = rng or random.Random()
        banned = {avoid} if avoid else set()
        if avoid_many:
            banned.update(str(item) for item in avoid_many if item)
        all_memes = list(self.load())
        memes = [m for m in all_memes if m.id not in banned]
        if not memes:
            memes = all_memes
        if not memes:
            return None

        want_emotion = (emotion or "").strip().lower()
        want_key = (keyword or "").strip().lower()

        if want_key:
            hits = [
                m
                for m in memes
                if want_key in m.id
                or want_key in (m.desc or "").lower()
                or any(want_key in t.lower() for t in m.tags)
            ]
            if hits:
                memes = hits
            elif want_emotion:
                memes = [m for m in memes if (m.emotion or "").lower() == want_emotion] or memes

        elif want_emotion:
            matched = [m for m in memes if (m.emotion or "").lower() == want_emotion]
            if not matched:
                matched = [m for m in memes if not m.emotion]
            if matched:
                memes = matched

        # 用得少、很久没用的优先，常出现的梗图（hits 高）也更受偏爱，别老是同一张
        moment = now()
        weighted: list[Meme] = []
        for meme in memes:
            weight = max(1, 5 - min(meme.used, 4))
            if meme.hits > 1:
                weight += min(meme.hits - 1, 4) * 0.5
            if meme.last_used and moment - meme.last_used < 6 * 3600:
                weight *= 0.35
            copies = max(1, int(round(weight)))
            weighted.extend([meme] * copies)
        return rng.choice(weighted) if weighted else None
