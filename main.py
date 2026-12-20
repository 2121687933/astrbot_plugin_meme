"""表情包：会攒表情，也会看场合发一张。"""

from __future__ import annotations

import asyncio
import random
import re
import time
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context, Star, register

from .memekit import collect, emotion, importer
from .memekit.store import MemeStore

PLUGIN_NAME = "astrbot_plugin_meme"
DEFAULT_KEEP = 500
DEFAULT_PROBABILITY = 0.12
DEFAULT_COOLDOWN = 180
MAX_LIST = 20
TEMP_TTL = 1800


def _data_root(name: str) -> Path:
    """只使用 AstrBot 提供的插件数据目录，不在别处留数据。"""
    from astrbot.api.star import StarTools

    return Path(StarTools.get_data_dir(name))


def _comp_type(component) -> str:
    raw = getattr(component, "type", "")
    if hasattr(raw, "value"):
        raw = raw.value
    return str(raw or "").lower()


def _image_comp(path: Path):
    try:
        return Image(file=str(path))
    except TypeError:
        pass
    try:
        return Image.fromFileSystem(str(path))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"构造图片消息失败：{exc}") from exc


class _RawImage:
    """把 get_msg 回包里的图片段包成组件的样子，好复用同一套下载逻辑。"""

    type = "image"

    def __init__(self, file: str = "", url: str = "", path: str = ""):
        self.file = file
        self.url = url
        self.path = path


class ImageMessageFilter(filter.CustomFilter):
    """只对带图的消息生效，普通聊天不打扰。"""

    def filter(self, event: AstrMessageEvent, cfg) -> bool:
        return bool(collect.iter_images(event))


@register(
    PLUGIN_NAME,
    "大肥鱼",
    "会攒表情包，也会看场合甩一张",
    "1.3.3",
)
class MemePlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config if isinstance(config, dict) else {}
        self.data_dir = _data_root(PLUGIN_NAME)
        self.temp_dir = self.data_dir / "temp"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.store = MemeStore(self.data_dir, keep=int(self._cfg("keep_memes", DEFAULT_KEEP)))
        self.store.load()
        self.rng = random.Random()
        self._cooldown: dict[str, float] = {}
        self._recent: dict[str, list[str]] = {}
        self._collecting: set[str] = set()
        self._last_cleanup = 0.0

    # ---------- 配置 ----------

    def _cfg(self, key: str, default=None):
        try:
            value = self.config.get(key, default)
        except Exception:
            value = default
        return default if value is None else value

    def _probability(self) -> float:
        try:
            value = float(self._cfg("auto_probability", DEFAULT_PROBABILITY))
        except (TypeError, ValueError):
            value = DEFAULT_PROBABILITY
        return max(0.0, min(value, 1.0))

    def _collect_probability(self) -> float:
        try:
            value = float(self._cfg("collect_probability", 0.15))
        except (TypeError, ValueError):
            value = 0.15
        return max(0.0, min(value, 1.0))

    def _cooldown_sec(self) -> float:
        try:
            value = float(self._cfg("cooldown_sec", DEFAULT_COOLDOWN))
        except (TypeError, ValueError):
            value = DEFAULT_COOLDOWN
        return max(0.0, min(value, 86400.0))

    def _image_mb(self) -> float:
        try:
            value = float(self._cfg("image_max_mb", 8))
        except (TypeError, ValueError):
            value = 8.0
        return max(0.2, min(value, 64.0))

    def _interest_threshold(self) -> int:
        try:
            value = int(self._cfg("interest_threshold", 2))
        except (TypeError, ValueError):
            value = 2
        return max(0, min(value, 20))

    def _recent_avoid(self) -> int:
        try:
            value = int(self._cfg("recent_avoid", 3))
        except (TypeError, ValueError):
            value = 3
        return max(0, min(value, 10))

    # ---------- 权限 ----------

    def _is_allowed(self, event: AstrMessageEvent) -> bool:
        try:
            if event.is_admin():
                return True
        except Exception:
            pass
        if bool(self._cfg("admin_only", False)):
            return False
        users = self._id_list("allowed_users")
        groups = self._id_list("allowed_groups")
        if not users and not groups:
            return True
        try:
            sender = str(event.get_sender_id() or "")
        except Exception:
            sender = ""
        try:
            group = str(event.get_group_id() or "")
        except Exception:
            group = ""
        return (sender and sender in users) or (group and group in groups)

    def _import_dirs(self) -> list[Path]:
        """要扫的本地表情目录：配置里写了就用配置，没写就自己猜 QQ 的缓存位置。"""

        raw = self._cfg("import_dirs", [])
        if isinstance(raw, str):
            raw = [part for part in raw.replace("，", ",").split(",")]
        wanted = [str(p).strip() for p in (raw or []) if str(p).strip()]
        if wanted:
            return [Path(p) for p in wanted]
        return importer.discover_dirs()

    def _id_list(self, key: str) -> set[str]:
        raw = self._cfg(key, [])
        if isinstance(raw, str):
            raw = [part for part in raw.replace("，", ",").split(",")]
        out: set[str] = set()
        for item in raw or []:
            text = str(item).strip()
            if text:
                out.add(text)
        return out

    # ---------- 工具 ----------

    def _umo(self, event: AstrMessageEvent) -> str:
        return str(getattr(event, "unified_msg_origin", "") or "")

    def _args(self, event: AstrMessageEvent, command: str) -> str:
        text = str(getattr(event, "message_str", "") or "").strip()
        if not text:
            return ""
        parts = text.split(None, 1)
        head = parts[0].lstrip("/").strip()
        if head == command or head in self._aliases_of(command):
            return parts[1].strip() if len(parts) > 1 else ""
        if len(parts) > 1:
            return parts[1].strip()
        return ""

    @staticmethod
    def _aliases_of(command: str) -> set[str]:
        return {
            "存表情": {"memestore", "收藏表情"},
            "发表情": {"memesend", "来张表情"},
            "表情包": {"memelist"},
            "删表情": {"memerm"},
            "改表情": {"memetag"},
            "表情帮助": {"memehelp"},
            "表情配置": {"memeinfo"},
            "导入表情": {"memeimport", "收表情"},
        }.get(command, set())

    def _remember_meme(self, umo: str, meme_id: str) -> None:
        keep = self._recent_avoid()
        if keep <= 0:
            self._recent.pop(umo, None)
            return
        row = [item for item in self._recent.get(umo, []) if item != meme_id]
        row.append(meme_id)
        self._recent[umo] = row[-keep:]

    def _avoid_ids(self, umo: str) -> set[str]:
        if self._recent_avoid() <= 0:
            return set()
        return set(self._recent.get(umo, []))

    async def _send(self, event: AstrMessageEvent, umo: str, chain) -> None:
        try:
            sender = getattr(event, "send", None)
            if callable(sender):
                await sender(chain)
                return
        except Exception as exc:  # noqa: BLE001
            logger.warning("[表情包] event.send 失败：%s", exc)
        try:
            await self.context.send_message(umo, chain)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[表情包] context.send_message 失败：%s", exc)

    def _maybe_clean(self) -> None:
        moment = time.time()
        if moment - self._last_cleanup < 300:
            return
        self._last_cleanup = moment
        collect.cleanup(self.temp_dir, TEMP_TTL)

    async def _save_from_event(
        self,
        event: AstrMessageEvent,
        comps: list,
        *,
        emotion_key: str = "",
        desc: str = "",
        source: str = "",
        tags: list[str] | None = None,
    ) -> tuple[object | None, bool, str]:
        """把消息里的第一张图收进库，返回 (表情, 是否新建, 提示语)。"""

        for comp in comps:
            try:
                path = await collect.resolve_image(
                    comp,
                    self.temp_dir,
                    max_mb=self._image_mb(),
                    log=lambda msg: logger.info("[表情包] %s", msg),
                )
                normal = collect.normalize_file(path, self.temp_dir)
                meme, created = self.store.add(
                    normal,
                    emotion=emotion_key,
                    desc=desc,
                    source=source,
                    tags=list(tags) if tags else None,
                )
                if meme is None:
                    continue
                if created:
                    return meme, True, ""
                return meme, False, ""
            except collect.ImageError as exc:
                return None, False, str(exc)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[表情包] 收图出错：%s", exc)
                return None, False, "这张图没存下来"
        return None, False, "没看到图片"

    async def _reply_images_async(self, event: AstrMessageEvent) -> list:
        """从被引用的那条消息里把图片找出来。"""

        try:
            chain = getattr(event.message_obj, "message", None) or []
        except Exception:
            return []
        ident = ""
        for comp in chain:
            if _comp_type(comp) in {"reply", "quote"}:
                ident = str(
                    getattr(comp, "id", "") or getattr(comp, "message_id", "") or getattr(comp, "seq", "") or ""
                ).strip()
                break
        if not ident:
            return []

        raw = await self._call_action(event, "get_msg", message_id=ident)
        if not isinstance(raw, dict):
            return []
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        message = data.get("message") if isinstance(data, dict) else None
        comps: list = []
        for seg in message or []:
            if not isinstance(seg, dict):
                continue
            if str(seg.get("type") or "") != "image":
                continue
            payload = seg.get("data") or {}
            comps.append(
                _RawImage(
                    file=str(payload.get("file") or ""),
                    url=str(payload.get("url") or ""),
                    path=str(payload.get("path") or ""),
                )
            )
        return comps

    def _get_bot(self, event: AstrMessageEvent):
        bot = getattr(event, "bot", None)
        if bot is not None:
            return bot
        try:
            return getattr(event.message_obj, "bot", None)
        except Exception:
            return None

    async def _call_action(self, event: AstrMessageEvent, action: str, **params):
        bot = self._get_bot(event)
        if bot is None:
            return None
        api = getattr(bot, "api", None)
        for holder in (api, bot):
            call = getattr(holder, "call_action", None)
            if not callable(call):
                continue
            try:
                raw = call(action, **params)
                if asyncio.iscoroutine(raw):
                    raw = await raw
                return raw
            except Exception as exc:  # noqa: BLE001
                logger.warning("[表情包] %s 调用失败：%s", action, exc)
                return None
        return None

    # ---------- 自动收图 ----------

    @filter.custom_filter(ImageMessageFilter)
    async def auto_collect(self, event: AstrMessageEvent) -> None:
        if not bool(self._cfg("enabled", True)):
            return
        if not bool(self._cfg("auto_collect", True)):
            return
        umo = self._umo(event)
        if umo in self._collecting:
            return

        comps = collect.iter_images(event)
        if not comps:
            # 收到图消息却没有图片段：可能是 QQ 商城表情走的别的类型，开 debug_log 看结构
            if bool(self._cfg("debug_log", False)):
                raw = getattr(getattr(event, "message_obj", None), "message", []) or []
                logger.info(
                    "[表情] 无图片段，组件：%s",
                    [
                        (
                            getattr(c, "type", type(c).__name__),
                            str(getattr(c, "file", ""))[:50],
                            str(getattr(c, "url", ""))[:70],
                        )
                        for c in raw
                    ],
                )
            return

        # 只认第一张，别一次吞一堆
        comp = comps[0]
        logger.info(
            "[表情] 收到图片 type=%s file=%s",
            getattr(comp, "type", "?"),
            str(getattr(comp, "file", ""))[:80],
        )
        try:
            path = await collect.resolve_image(
                comp,
                self.temp_dir,
                max_mb=self._image_mb(),
                log=lambda msg: logger.info("[表情包] %s", msg),
            )
            normal = collect.normalize_file(path, self.temp_dir)
        except collect.ImageError as exc:
            logger.info("[表情包] 收图跳过：%s", exc)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("[表情包] 收图出错：%s", exc)
            return

        digest = collect.file_sha1(normal)
        known = self.store.find_by_hash(digest)
        if known is None:
            times = self.store.bump_seen(digest)
            threshold = self._interest_threshold()
            if threshold > 0 and times < threshold:
                # 第一次见到：按概率决定要不要留下；重复出现够次数就一定收
                if self.rng.random() > self._collect_probability():
                    return

        self._collecting.add(umo)
        try:
            raw_text = str(getattr(event, "message_str", "") or "")
            # QQ 商城表情会带 `[打招呼]` 这种名字，比猜情绪准得多
            tag = emotion.extract_tag(raw_text)
            emo = emotion.detect(tag or raw_text)
            meme, created = self.store.add(
                normal,
                emotion=emo,
                tags=[tag] if tag else None,
                desc=tag,
                source=umo,
            )
            if created:
                self.store.clear_seen(digest)
        finally:
            self._collecting.discard(umo)

        if meme is not None and created:
            logger.info(
                "[表情包] 收下 %s（%s%s）",
                meme.id,
                emotion.label(meme.emotion),
                f"·{tag}" if tag else "",
            )

    # ---------- 自动发表情 ----------

    @filter.on_decorating_result()
    async def auto_meme(self, event: AstrMessageEvent) -> None:
        if not bool(self._cfg("enabled", True)):
            return
        if not bool(self._cfg("auto_send", True)):
            return

        result = None
        try:
            result = event.get_result()
        except Exception:
            result = None
        if result is None:
            return
        for method in ("is_llm_result", "is_model_result"):
            guard = getattr(result, method, None)
            if callable(guard):
                try:
                    if not guard():
                        return
                except Exception:
                    continue

        chain = list(getattr(result, "chain", None) or [])
        if not chain:
            return
        if any(_comp_type(comp) == "image" for comp in chain):
            return

        text = "".join(
            str(getattr(comp, "text", "") or "") for comp in chain if _comp_type(comp) == "plain"
        ).strip()
        if not text:
            return

        umo = self._umo(event)
        wait = self._cooldown_sec()
        last = self._cooldown.get(umo, 0.0)
        if wait and time.time() - last < wait:
            return
        if not self._is_allowed(event):
            return

        emo = emotion.detect(text)
        chance = self._probability()
        if emo:
            # 认得出情绪就给点面子，概率翻倍
            chance = min(1.0, chance * 2)
        if self.rng.random() > chance:
            return

        meme = self.store.pick(emotion=emo, rng=self.rng, avoid_many=self._avoid_ids(umo))
        if meme is None:
            return
        path = self.store.path_of(meme)
        if not path.is_file():
            self.store.remove(meme.id)
            return
        try:
            chain.append(_image_comp(path))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[表情包] 附加图片失败：%s", exc)
            return

        result.chain = chain
        self._cooldown[umo] = time.time()
        self.store.mark_used(meme.id)
        self._remember_meme(umo, meme.id)
        logger.info("[表情包] 甩了一张 %s（%s）", meme.id, emotion.label(meme.emotion))

    # ---------- 命令 ----------

    @filter.command("发表情", alias={"memesend", "来张表情"})
    async def cmd_send(self, event: AstrMessageEvent):
        async for line in self._impl_send(event):
            yield line

    @filter.command("存表情", alias={"memestore", "收藏表情"})
    async def cmd_store(self, event: AstrMessageEvent):
        async for line in self._impl_store(event):
            yield line

    @filter.command("表情包", alias={"memelist"})
    async def cmd_list(self, event: AstrMessageEvent):
        async for line in self._impl_list(event):
            yield line

    @filter.command("删表情", alias={"memerm"})
    async def cmd_remove(self, event: AstrMessageEvent):
        async for line in self._impl_remove(event):
            yield line

    @filter.command("改表情", alias={"memetag"})
    async def cmd_retag(self, event: AstrMessageEvent):
        async for line in self._impl_retag(event):
            yield line

    @filter.command("表情帮助", alias={"memehelp"})
    async def cmd_help(self, event: AstrMessageEvent):
        async for line in self._impl_help(event):
            yield line

    @filter.command("表情配置", alias={"memeinfo"})
    async def cmd_status(self, event: AstrMessageEvent):
        async for line in self._impl_status(event):
            yield line

    @filter.command("导入表情", alias={"memeimport", "收表情"})
    async def cmd_import(self, event: AstrMessageEvent):
        async for line in self._impl_import(event):
            yield line

    # ---------- 实现 ----------

    async def _impl_send_meme(self, event: AstrMessageEvent, emo: str, keyword: str):
        if self.store.count() == 0:
            yield event.plain_result("仓库还是空的，先在群里攒两张吧")
            return

        meme = self.store.pick(
            emotion=emo,
            keyword=keyword,
            rng=self.rng,
            avoid_many=self._avoid_ids(self._umo(event)),
        )
        if meme is None:
            yield event.plain_result("这一类的表情还没攒到")
            return
        path = self.store.path_of(meme)
        if not path.is_file():
            self.store.remove(meme.id)
            yield event.plain_result("那张图找不到了，已经清掉")
            return

        self.store.mark_used(meme.id)
        self._remember_meme(self._umo(event), meme.id)
        try:
            image = _image_comp(path)
        except Exception as exc:  # noqa: BLE001
            yield event.plain_result(f"发不出去：{exc}")
            return
        yield event.chain_result([image])

    async def _impl_send(self, event: AstrMessageEvent):
        if not bool(self._cfg("enabled", True)):
            yield event.plain_result("表情包功能关掉了")
            return
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能让我发")
            return

        raw = self._args(event, "发表情")
        emo = ""
        keyword = ""
        if raw:
            emo = emotion.normalize(raw)
            if not emo:
                keyword = raw

        async for line in self._impl_send_meme(event, emo, keyword):
            yield line

    @filter.llm_tool(name="meme_send")
    async def meme_send_tool(self, event: AstrMessageEvent, emotion_name: str = "", keyword: str = ""):
        """从表情包仓库挑一张表情发到当前对话（支持群聊和私聊）。

        Args:
            emotion_name(string): 可选情绪，比如 笑、开心、生气、难过、害羞、疑惑、可爱、打招呼、感谢、睡觉、震惊、好的
            keyword(string): 可选关键词，比如 猫、摸鱼，按标签或描述筛选
        """
        if not bool(self._cfg("enabled", True)):
            yield event.plain_result("表情包功能关掉了")
            return
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能让我发")
            return
        emo = emotion.normalize(emotion_name) if emotion_name else ""
        if emotion_name and not emo and not keyword:
            keyword = emotion_name
        async for line in self._impl_send_meme(event, emo, keyword):
            yield line

    @filter.llm_tool(name="meme_list")
    async def meme_list_tool(
        self,
        event: AstrMessageEvent,
        limit: int = 10,
        emotion_name: str = "",
        keyword: str = "",
    ) -> str:
        """查看表情包仓库里有哪些表情，可按情绪或关键词筛选。

        Args:
            limit(int): 最多返回多少条，默认 10，最大 50
            emotion_name(string): 可选情绪，比如 笑、开心、生气、难过、害羞、疑惑、可爱、打招呼、感谢、睡觉、震惊、好的
            keyword(string): 可选关键词，按描述或标签筛选
        """
        if not bool(self._cfg("enabled", True)):
            return "表情包功能关掉了"
        if not self._is_allowed(event):
            return "这个只有主人能看"
        try:
            lim = max(1, min(int(limit or 10), 50))
        except Exception:  # noqa: BLE001
            lim = 10
        emo = emotion.normalize(emotion_name) if emotion_name else ""
        kw = (keyword or "").strip().lower()
        items = []
        for m in self.store.all():
            if emo and (m.emotion or "").lower() != emo:
                continue
            if kw:
                haystack = " ".join(
                    [m.id, m.desc or "", m.emotion or "", " ".join(m.tags)]
                ).lower()
                if kw not in haystack:
                    continue
            items.append(m)
        rows = [f"表情包仓库共 {self.store.count()} 张，匹配 {len(items)} 张"]
        if not items:
            rows.append("没有符合条件的表情。")
        for m in items[:lim]:
            label = emotion.label(m.emotion) if m.emotion else "未分类"
            extra = "；".join(x for x in ((m.desc or "").strip(), "、".join(m.tags)) if x)
            rows.append(f"- {m.id[:8]}｜{label}" + (f"｜{extra}" if extra else ""))
        rows.append("想发表情时请调用 meme_send 工具。")
        return "\n".join(rows)

    @filter.llm_tool(name="meme_save")
    async def meme_save_tool(self, event: AstrMessageEvent, emotion_name: str = "", tags: str = "") -> str:
        """把当前消息或用户引用消息里的图片收进表情包仓库（手动存表情用）。

        Args:
            emotion_name(string): 可选情绪，比如 笑、开心、生气、难过、害羞、疑惑、可爱、打招呼、感谢、睡觉、震惊、好的
            tags(string): 可选标签，多个用逗号或顿号分开
        """
        if not bool(self._cfg("enabled", True)):
            return "表情包功能关掉了"
        if not self._is_allowed(event):
            return "这个只有主人能存"
        comps = collect.iter_images(event)
        if not comps:
            comps = await self._reply_images_async(event)
        if not comps:
            return "这条消息里没有图片，存不了"
        emo = emotion.normalize(emotion_name) if emotion_name else ""
        tag_text = (tags or emotion_name or "").strip()
        tag_list = [t.strip() for t in re.split(r"[,，、\s]+", tag_text) if t.strip()]
        meme, created, error = await self._save_from_event(
            event,
            comps,
            emotion_key=emo,
            desc=emotion_name.strip(),
            source="tool",
            tags=tag_list,
        )
        if meme is None:
            return error or "没存下来"
        if created:
            return f"存下了（{meme.id[:8]}），仓库现在 {self.store.count()} 张。"
        return f"这张已经在仓库里了（{meme.id[:8]}），没重复存。"

    @filter.on_llm_request(priority=100)
    async def on_llm_request(self, event: AstrMessageEvent, req):
        if not bool(self._cfg("enabled", True)):
            return
        try:
            count = self.store.count()
        except Exception:
            return
        if count <= 0:
            return
        block = (
            f"<meme_context>这里有一个可用的表情包仓库，共 {count} 张表情。"
            "用户想发表情包时，请调用 meme_send 工具（群聊和私聊都支持）；"
            "想先看看有哪些可选时调用 meme_list 工具；"
            "用户让你保存/收下图片或表情时调用 meme_save 工具。"
            "不要用 list_stickers 或 send_sticker 判断表情库是否为空，"
            "那是另一个独立的表情库，可能和这里不同。</meme_context>"
        )
        try:
            from astrbot.core.agent.message import TextPart

            if getattr(req, "extra_user_content_parts", None) is None:
                req.extra_user_content_parts = []
            req.extra_user_content_parts.append(TextPart(text=block))
        except Exception:
            if hasattr(req, "system_prompt") and isinstance(getattr(req, "system_prompt"), str):
                req.system_prompt = (req.system_prompt + "\n\n" + block).strip()

    async def _impl_store(self, event: AstrMessageEvent):
        if not bool(self._cfg("enabled", True)):
            yield event.plain_result("表情包功能关掉了")
            return
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能收")
            return

        raw = self._args(event, "存表情")
        emo = emotion.normalize(raw) if raw else ""
        comps = collect.iter_images(event)
        if not comps:
            comps = await self._reply_images_async(event)
        if not comps:
            yield event.plain_result("得带张图，或者回复一张图再发这条")
            return

        meme, created, err = await self._save_from_event(
            event, comps, emotion_key=emo, source=self._umo(event)
        )
        if meme is None:
            yield event.plain_result(err or "没存下来")
            return
        if created:
            label = emotion.label(meme.emotion) if meme.emotion else "未分类"
            yield event.plain_result(f"收下了，记成「{label}」（{meme.id}）")
        else:
            yield event.plain_result(f"这张已经有了（{meme.id}），不用重复存")

    async def _impl_list(self, event: AstrMessageEvent):
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能看")
            return
        rows = self.store.all()
        if not rows:
            yield event.plain_result("仓库还是空的")
            return

        raw = self._args(event, "表情包")
        try:
            page = max(1, int(raw)) if raw.strip().isdigit() else 1
        except ValueError:
            page = 1
        limit = int(self._cfg("list_limit", MAX_LIST)) or MAX_LIST
        total = len(rows)
        pages = max(1, (total + limit - 1) // limit)
        page = min(page, pages)
        chunk = rows[(page - 1) * limit : page * limit]

        lines = [f"表情包 {total} 张（第 {page}/{pages} 页）"]
        for meme in chunk:
            tag = emotion.label(meme.emotion) if meme.emotion else "未分类"
            desc = f" {meme.desc}" if meme.desc else ""
            lines.append(f"· {meme.id} [{tag}]{desc}（用过 {meme.used} 次）")
        if pages > 1:
            lines.append(f"翻页：/表情包 {page % pages + 1}")
        yield event.plain_result("\n".join(lines))

    async def _impl_remove(self, event: AstrMessageEvent):
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能做")
            return
        raw = self._args(event, "删表情").strip()
        if not raw:
            yield event.plain_result("用法：/删表情 <编号>，编号看 /表情包")
            return
        if self.store.remove(raw):
            yield event.plain_result(f"删掉了 {raw}")
        else:
            yield event.plain_result(f"没有编号是 {raw} 的表情")

    async def _impl_retag(self, event: AstrMessageEvent):
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能改")
            return
        raw = self._args(event, "改表情").strip()
        parts = raw.split(None, 1)
        if len(parts) < 2:
            yield event.plain_result("用法：/改表情 <编号> <情绪或标签>，例如 /改表情 3f2a1b9c 笑")
            return
        meme_id = parts[0].lstrip("#＃").strip()
        label = parts[1].strip()
        emo = emotion.normalize(label)
        if emo:
            meme = self.store.set_meta(meme_id, emotion=emo)
            if meme is None:
                yield event.plain_result(f"没有编号是 {meme_id} 的表情")
            else:
                yield event.plain_result(f"{meme_id} 改成了「{emotion.label(emo)}」")
        else:
            meme = self.store.set_meta(meme_id, desc=label, tags=[label])
            if meme is None:
                yield event.plain_result(f"没有编号是 {meme_id} 的表情")
            else:
                yield event.plain_result(f"{meme_id} 的标签改成了「{label}」")

    async def _impl_import(self, event: AstrMessageEvent):
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能导")
            return
        if not bool(self._cfg("enabled", True)):
            yield event.plain_result("表情包功能关掉了")
            return

        raw = self._args(event, "导入表情").strip()
        if raw:
            targets = [Path(raw)]
        else:
            targets = self._import_dirs()
        if not targets:
            yield event.plain_result(
                "没找到本地的表情目录。可以直接把路径给我，比如\n"
                "/导入表情 /shared/qq-emoji\n"
                "也可以指定一个表情包 zip"
            )
            return

        existed = [p for p in targets if p.exists()]
        if not existed:
            yield event.plain_result(f"这些路径都不存在：{'、'.join(str(p) for p in targets[:3])}")
            return

        yield event.plain_result(
            f"去翻 {len(existed)} 个位置，可能要一会儿，翻完告诉你"
        )

        max_count = max(1, min(2000, int(self._cfg("import_max", 300))))
        try:
            result = await asyncio.to_thread(
                importer.import_many,
                self.store,
                existed,
                max_count=max_count,
                source="local",
            )
        except Exception as exc:
            logger.warning("[表情包] 导入失败: %s", exc)
            yield event.plain_result(f"翻的时候出错了：{exc}")
            return

        lines = [f"翻完了：{result.describe()}"]
        shown = "、".join(result.dirs[:3])
        if shown:
            lines.append(f"看的位置：{shown}{' 等' if len(result.dirs) > 3 else ''}")
        lines.append(f"仓库现在 {self.store.count()} 张")
        if result.added == 0 and result.duplicate > 0:
            lines.append("（都已经有了，不用重复导）")
        yield event.plain_result("\n".join(lines))

    async def _impl_help(self, event: AstrMessageEvent):
        on = "开着" if bool(self._cfg("auto_send", True)) else "关着"
        auto_collect = "开着" if bool(self._cfg("auto_collect", True)) else "关着"
        text = (
            "【表情包】\n"
            f"自动收图{auto_collect}，自动发表情{on}。\n\n"
            "· 群里发的图会被挑着收进仓库\n"
            "· /存表情 [情绪] 把这张图收下来，比如 /存表情 笑\n"
            "· /发表情 [情绪或关键词] 让它发一张\n"
            "· /表情包 [页码] 看看攒了多少\n"
            "· /改表情 <编号> <情绪或标签> 给已有的表情改分类或加标签\n"
            "· /删表情 <编号> 删掉不想要的\n"
            "· /导入表情 [目录] 把 Q 上已有的表情搬进来\n\n"
            "情绪可以写：开心、笑、难过、生气、害羞、疑惑、可爱、打招呼、感谢、睡觉、震惊、好的\n"
            "同一张图重复出现会被记成「它感兴趣的」，一定会收下；挑图时会避开最近刚发过的。"
        )
        yield event.plain_result(text)

    async def _impl_status(self, event: AstrMessageEvent):
        if not self._is_allowed(event):
            yield event.plain_result("这个只有主人能看")
            return
        rows = self.store.emotions()
        detail = "、".join(f"{emotion.label(k)} {v}" for k, v in sorted(rows.items(), key=lambda kv: -kv[1]))
        size = self.store.total_size()
        lines = [
            "【表情包状态】",
            f"仓库：{self.store.count()} 张，{size // 1024} KB",
            f"情绪分布：{detail or '还没有'}",
            f"自动收图：{'开' if bool(self._cfg('auto_collect', True)) else '关'}"
            f"（概率 {self._collect_probability():.0%}）",
            f"自动发表情：{'开' if bool(self._cfg('auto_send', True)) else '关'}"
            f"（概率 {self._probability():.0%}，冷却 {int(self._cooldown_sec())} 秒）",
            f"本地表情目录：{'、'.join(str(p) for p in self._import_dirs()[:2]) or '没找到'}",
        ]
        yield event.plain_result("\n".join(lines))

    async def terminate(self):
        try:
            self.store.save()
        except Exception:
            pass
