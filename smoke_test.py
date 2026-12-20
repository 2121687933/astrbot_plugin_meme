"""冒烟测试：造一套 astrbot 桩，真导入插件跑逻辑，不需要装 AstrBot。"""

from __future__ import annotations

import asyncio
import base64
import importlib
import inspect
import json
import shutil
import sys
import tempfile
import types
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

HERE = Path(__file__).resolve().parent
PLUGIN_NAME = "astrbot_plugin_meme"

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"[OK] {name}")
    else:
        FAIL += 1
        print(f"[X ] {name} -> {detail}")


def fake_png(seed: int = 0, size: int = 900) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + bytes([seed % 251]) * size


def build_stubs(tmp_root: Path):
    mods: dict[str, object] = {}

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    core = types.ModuleType("astrbot.core")
    core.__path__ = []
    core_utils = types.ModuleType("astrbot.core.utils")
    core_utils.__path__ = []
    core_msg = types.ModuleType("astrbot.core.message")
    core_msg.__path__ = []

    logger_mod = types.ModuleType("astrbot.api.logger")
    logger_mod.info = lambda *a, **k: None
    logger_mod.warning = lambda *a, **k: None
    logger_mod.error = lambda *a, **k: None
    logger_mod.debug = lambda *a, **k: None
    logger_mod.logger = logger_mod

    comp_mod = types.ModuleType("astrbot.api.message_components")

    class Plain:
        type = "plain"

        def __init__(self, text=""):
            self.text = text

    class Image:
        type = "image"

        def __init__(self, file="", url="", path=""):
            self.file = file
            self.url = url
            self.path = path

        @classmethod
        def fromFileSystem(cls, path):
            return cls(file=str(path))

    class Reply:
        type = "reply"

        def __init__(self, id=""):
            self.id = id

    comp_mod.Plain = Plain
    comp_mod.Image = Image
    comp_mod.Reply = Reply

    event_mod = types.ModuleType("astrbot.api.event")
    COMMANDS: list[str] = []
    AUTO_FILTERS: list = []

    class MessageChain:
        def __init__(self, chain=None):
            self.chain = list(chain or [])

    class Result:
        def __init__(self, chain):
            self.chain = list(chain or [])

        def is_llm_result(self):
            return True

        def is_model_result(self):
            return True

    class AstrMessageEvent:
        def __init__(
            self,
            message_str="",
            umo="aiocqhttp:group:1000",
            components=None,
            admin=True,
            group="",
            sender="1000",
            bot=None,
            result=None,
        ):
            self.message_str = message_str
            self.unified_msg_origin = umo
            self._admin = admin
            self._group = group
            self._sender = sender
            self.message_obj = types.SimpleNamespace(message=list(components or []), bot=bot)
            self.bot = bot
            self.sent_chains = []
            self.result = result

        def is_admin(self):
            return self._admin

        def get_group_id(self):
            return self._group

        def get_sender_id(self):
            return self._sender

        def plain_result(self, text):
            return Result([Plain(text)])

        def chain_result(self, chain):
            if not isinstance(chain, list):
                raise TypeError(f"chain_result expects list, got {type(chain).__name__}")
            return Result(chain)

        def get_result(self):
            return self.result

        async def send(self, chain):
            self.sent_chains.append(chain)

    class _CustomFilter:
        def __init__(self, raise_error=True, **kwargs):
            self.raise_error = raise_error

    class _Filter:
        CustomFilter = _CustomFilter

        def command(self, name, *args, alias=None, **kwargs):
            def deco(func):
                COMMANDS.append(name)
                for item in alias or []:
                    COMMANDS.append(item)
                return func

            return deco

        def custom_filter(self, custom_type_filter, *args, **kwargs):
            def deco(func):
                AUTO_FILTERS.append((custom_type_filter, func))
                return func

            return deco

        def on_decorating_result(self):
            def deco(func):
                return func

            return deco

        def llm_tool(self, *args, **kwargs):
            def deco(func):
                return func

            return deco

        def on_llm_request(self, *args, **kwargs):
            def deco(func):
                return func

            return deco

    event_mod.AstrMessageEvent = AstrMessageEvent
    event_mod.MessageChain = MessageChain
    event_mod.filter = _Filter()

    star_mod = types.ModuleType("astrbot.api.star")
    REGISTERED: list = []

    class Star:
        def __init__(self, context=None):
            self.context = context

    class Context:
        def __init__(self):
            self.sent = []

        async def send_message(self, umo, chain):
            self.sent.append((umo, chain))

        def get_provider_by_id(self, pid):
            return None

        def get_using_provider(self):
            return None

    class StarTools:
        @staticmethod
        def get_data_dir(name):
            target = tmp_root / "plugin_data" / name
            target.mkdir(parents=True, exist_ok=True)
            return str(target)

    def register(*args, **kwargs):
        def deco(cls):
            REGISTERED.append((args, kwargs, cls))
            return cls

        return deco

    star_mod.Star = Star
    star_mod.Context = Context
    star_mod.StarTools = StarTools
    star_mod.register = register
    star_mod.REGISTERED = REGISTERED

    path_mod = types.ModuleType("astrbot.core.utils.astrbot_path")
    path_mod.get_astrbot_data_path = lambda: str(tmp_root)

    core_msg_mod = types.ModuleType("astrbot.core.message.message_event_result")
    core_msg_mod.MessageChain = MessageChain

    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.logger": logger_mod,
        "astrbot.api.message_components": comp_mod,
        "astrbot.api.event": event_mod,
        "astrbot.api.star": star_mod,
        "astrbot.core": core,
        "astrbot.core.utils": core_utils,
        "astrbot.core.utils.astrbot_path": path_mod,
        "astrbot.core.message": core_msg,
        "astrbot.core.message.message_event_result": core_msg_mod,
    }.items():
        sys.modules[name] = mod
        mods[name] = mod

    setattr(pkg, "api", api)
    mods["COMMANDS"] = COMMANDS
    mods["AUTO_FILTERS"] = AUTO_FILTERS
    mods["REGISTERED"] = REGISTERED
    mods["Plain"] = Plain
    mods["Image"] = Image
    mods["Reply"] = Reply
    mods["AstrMessageEvent"] = AstrMessageEvent
    mods["Result"] = Result
    return mods


async def collect_lines(gen):
    lines = []
    async for item in gen:
        lines.append(item)
    return lines


def chain_text(result) -> str:
    parts = []
    for comp in getattr(result, "chain", []) or []:
        if getattr(comp, "type", "") == "plain":
            parts.append(str(getattr(comp, "text", "") or ""))
    return "".join(parts)


async def main_async(tmp_root: Path) -> None:
    mods = build_stubs(tmp_root)
    sys.path.insert(0, str(HERE.parent))
    module = importlib.import_module(f"{PLUGIN_NAME}.main")

    # ---------- 注册 ----------
    registered = mods["REGISTERED"]
    check("register 被调用", len(registered) == 1, str(len(registered)))
    if registered:
        args, _kwargs, cls = registered[0]
        check("插件名正确", args[0] == PLUGIN_NAME, str(args[0]))
        check("第一个插件类", cls.__name__ == "MemePlugin", cls.__name__)

    commands = set(mods["COMMANDS"])
    expected = {"发表情", "memesend", "来张表情", "存表情", "memestore", "收藏表情",
                "表情包", "memelist", "删表情", "memerm", "表情帮助", "memehelp",
                "表情配置", "memeinfo", "导入表情", "memeimport", "收表情"}
    check("命令与别名都注册了", expected <= commands, str(sorted(expected - commands)))
    check("别名不是叠两个装饰器", len(expected) == len(expected & commands))

    auto = mods["AUTO_FILTERS"]
    check("自动收图 filter 注册", len(auto) == 1, str(len(auto)))

    ctx = mods["astrbot.api.star"].Context()
    config = {
        "enabled": True,
        "auto_collect": True,
        "collect_probability": 1.0,
        "auto_send": True,
        "auto_probability": 1.0,
        "cooldown_sec": 0,
        "admin_only": False,
        "image_max_mb": 8,
        "keep_memes": 100,
        "list_limit": 20,
    }
    plugin = module.MemePlugin(ctx, dict(config))
    check("实例化成功", plugin is not None)
    check("数据目录建好", Path(plugin.data_dir).is_dir())
    check("仓库初始为空", plugin.store.count() == 0)

    Image = mods["Image"]
    AstrMessageEvent = mods["AstrMessageEvent"]
    Result = mods["Result"]

    # ---------- 自动收图 ----------
    png_a = fake_png(1)
    ref_a = "base64://" + base64.b64encode(png_a).decode()
    ev_img = AstrMessageEvent(components=[Image(file=ref_a)], umo="aiocqhttp:group:1")
    filter_cls = auto[0][0]
    check("图片消息过滤通过", filter_cls().filter(ev_img, {}) is True)

    ev_plain = AstrMessageEvent(components=[mods["Plain"]("hi")], umo="aiocqhttp:group:1")
    check("纯文字消息过滤不通过", filter_cls().filter(ev_plain, {}) is False)

    await plugin.auto_collect(ev_img)
    check("自动收下一张", plugin.store.count() == 1, str(plugin.store.count()))

    await plugin.auto_collect(ev_img)
    only = plugin.store.all()[0]
    check("重复图只加 hits", plugin.store.count() == 1 and only.hits >= 2, str(only.hits))

    off = module.MemePlugin(ctx, dict(config, auto_collect=False))
    off.store = module.MemeStore(tmp_root / "off", keep=10)
    ev_img2 = AstrMessageEvent(components=[Image(file="base64://" + base64.b64encode(fake_png(2)).decode())])
    await off.auto_collect(ev_img2)
    check("关掉自动收图就不收", off.store.count() == 0)

    # ---------- 自动发表情 ----------
    result = Result([mods["Plain"]("哈哈哈哈笑死我了")])
    ev_send = AstrMessageEvent(components=[mods["Plain"]("x")], umo="aiocqhttp:group:2", result=result)
    await plugin.auto_meme(ev_send)
    has_image = any(getattr(c, "type", "") == "image" for c in result.chain)
    check("自动加了一张表情", has_image, str([getattr(c, "type", "") for c in result.chain]))
    check("文字还在", "笑死" in chain_text(result))

    result2 = Result([mods["Plain"]("又笑了哈哈哈")])
    ev_send2 = AstrMessageEvent(components=[mods["Plain"]("x")], umo="aiocqhttp:group:2", result=result2)
    plugin2 = module.MemePlugin(ctx, dict(config, cooldown_sec=600))
    plugin2.store = plugin.store
    await plugin2.auto_meme(ev_send2)
    await plugin2.auto_meme(ev_send2)
    count_img = sum(1 for c in result2.chain if getattr(c, "type", "") == "image")
    check("冷却期内不重复加", count_img <= 1, str(count_img))

    result3 = Result([mods["Plain"]("哈哈哈"), Image(file="x")])
    ev_send3 = AstrMessageEvent(components=[mods["Plain"]("x")], umo="aiocqhttp:group:3", result=result3)
    plugin3 = module.MemePlugin(ctx, dict(config))
    plugin3.store = plugin.store
    await plugin3.auto_meme(ev_send3)
    check("已经带图就不再加", sum(1 for c in result3.chain if getattr(c, "type", "") == "image") == 1)

    empty = module.MemePlugin(ctx, dict(config))
    empty.store = module.MemeStore(tmp_root / "empty", keep=10)
    result4 = Result([mods["Plain"]("哈哈哈")])
    ev_send4 = AstrMessageEvent(components=[mods["Plain"]("x")], umo="aiocqhttp:group:4", result=result4)
    await empty.auto_meme(ev_send4)
    check("仓库空时不加图", not any(getattr(c, "type", "") == "image" for c in result4.chain))

    # ---------- 手动命令 ----------
    lines = await collect_lines(plugin.cmd_send(AstrMessageEvent(message_str="/发表情"), ))
    check("/发表情 有回应", len(lines) == 1)
    check("/发表情 发的是图", any(getattr(c, "type", "") == "image" for c in lines[0].chain))

    lines = await collect_lines(plugin.cmd_send(AstrMessageEvent(message_str="/memesend 笑")))
    check("/发表情 带情绪也行", len(lines) == 1 and any(getattr(c, "type", "") == "image" for c in lines[0].chain))

    lines = await collect_lines(plugin.cmd_list(AstrMessageEvent(message_str="/表情包")))
    text = chain_text(lines[0])
    check("/表情包 有清单", "表情包" in text and "张" in text, text[:40])

    png_c = fake_png(3)
    ev_store = AstrMessageEvent(
        message_str="/存表情 笑", components=[Image(file="base64://" + base64.b64encode(png_c).decode())]
    )
    lines = await collect_lines(plugin.cmd_store(ev_store))
    check("/存表情 收下了", "收下了" in chain_text(lines[0]), chain_text(lines[0]))
    check("库存变成两张", plugin.store.count() == 2, str(plugin.store.count()))

    lines = await collect_lines(plugin.cmd_store(AstrMessageEvent(message_str="/存表情 害羞")))
    check("/存表情 没图会提示", "带张图" in chain_text(lines[0]), chain_text(lines[0]))

    victim = plugin.store.all()[0].id
    lines = await collect_lines(plugin.cmd_retag(AstrMessageEvent(message_str=f"/改表情 {victim} 笑")))
    check("/改表情 改情绪", plugin.store.get(victim).emotion == "laugh", chain_text(lines[0])[:40])
    lines = await collect_lines(plugin.cmd_retag(AstrMessageEvent(message_str=f"/改表情 {victim} 测试标签")))
    check("/改表情 改标签", "测试标签" in plugin.store.get(victim).tags, chain_text(lines[0])[:40])

    lines = await collect_lines(plugin.cmd_remove(AstrMessageEvent(message_str=f"/删表情 {victim}")))
    check("/删表情 删掉了", "删掉了" in chain_text(lines[0]), chain_text(lines[0]))
    check("删完剩一张", plugin.store.count() == 1)

    lines = await collect_lines(plugin.cmd_help(AstrMessageEvent(message_str="/表情帮助")))
    help_text = chain_text(lines[0])
    check("/表情帮助 有内容", "表情包" in help_text and "/发表情" in help_text)

    lines = await collect_lines(plugin.cmd_status(AstrMessageEvent(message_str="/表情配置")))
    status = chain_text(lines[0])
    check("/表情配置 显示数量", "仓库" in status and "张" in status, status[:40])

    # ---------- 导入本地表情 ----------
    import tempfile as _tf

    with _tf.TemporaryDirectory() as td:
        root = Path(td)
        (root / "a").mkdir()
        (root / "a" / "png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 900)
        (root / "b.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 900)
        before = plugin.store.count()
        lines = await collect_lines(
            plugin.cmd_import(AstrMessageEvent(message_str=f"/导入表情 {root}"))
        )
        text = chain_text(lines[-1])
        check("/导入表情 把图收进来", plugin.store.count() > before, f"{before} -> {plugin.store.count()}")
        check("/导入表情 报了数量", "张" in text, text[:60])

    lines = await collect_lines(
        plugin.cmd_import(AstrMessageEvent(message_str="/导入表情 /definitely/not/here"))
    )
    bad = chain_text(lines[-1])
    check("/导入表情 会提示路径不存在", "不存在" in bad, bad[:60])

    limited_import = module.MemePlugin(ctx, dict(config, admin_only=True))
    lines = await collect_lines(
        limited_import.cmd_import(AstrMessageEvent(message_str="/导入表情 /tmp", admin=False))
    )
    check("管理员模式拦住导入", "只有主人" in chain_text(lines[0]), chain_text(lines[0])[:40])

    # ---------- 非管理员 ----------
    limited = module.MemePlugin(ctx, dict(config, admin_only=True))
    limited.store = plugin.store
    lines = await collect_lines(limited.cmd_send(AstrMessageEvent(message_str="/发表情", admin=False)))
    check("管理员模式下拦住普通人", "只有主人" in chain_text(lines[0]), chain_text(lines[0]))

    # ---------- LLM 工具 ----------
    lines = await collect_lines(
        plugin.meme_send_tool(AstrMessageEvent(message_str="发个表情"), emotion_name="")
    )
    check("meme_send 工具能发图", any(getattr(c, "type", "") == "image" for c in lines[0].chain))

    listing = await plugin.meme_list_tool(AstrMessageEvent(message_str="看看表情"), limit=5)
    check("meme_list 工具能列库", "张" in listing and "meme_send" in listing, listing[:50])

    before_save = plugin.store.count()
    png_save = fake_png(9)
    ev_save = AstrMessageEvent(
        message_str="存一下这个表情",
        components=[Image(file="base64://" + base64.b64encode(png_save).decode())],
    )
    saved = await plugin.meme_save_tool(ev_save, emotion_name="笑", tags="测试、保存")
    check("meme_save 工具能存图", plugin.store.count() == before_save + 1 and "存下" in saved, saved)

    class _Req:
        def __init__(self):
            self.system_prompt = ""
            self.extra_user_content_parts = None

    req = _Req()
    await plugin.on_llm_request(AstrMessageEvent(message_str="hi"), req)
    check("LLM 提示引导用 meme_send", "meme_send" in req.system_prompt)

    # ---------- 卸载 ----------
    await plugin.terminate()
    check("terminate 不炸", True)

    # ---------- 索引落盘 ----------
    index = Path(plugin.data_dir) / "index.json"
    check("索引写出来了", index.is_file())
    raw = json.loads(index.read_text(encoding="utf-8"))
    check("索引里有 items", isinstance(raw.get("items"), list))


def main() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="memesmoke-"))
    try:
        asyncio.run(main_async(tmp_root))
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    print()
    print(f"结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
