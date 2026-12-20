"""情绪识别：把一句话归到某类表情上。"""

from __future__ import annotations

import re

# 情绪 key -> 中文名
EMOTIONS: dict[str, str] = {
    "happy": "开心",
    "laugh": "笑",
    "sad": "难过",
    "angry": "生气",
    "shy": "害羞",
    "confused": "疑惑",
    "cute": "可爱",
    "greet": "打招呼",
    "thanks": "感谢",
    "sleep": "睡觉",
    "shock": "震惊",
    "ok": "好的",
}

# 每个情绪对应的关键词，命中一次加一分
KEYWORDS: dict[str, tuple[str, ...]] = {
    "laugh": (
        "哈哈", "哈哈哈", "笑死", "好笑", "逗", "乐死", "绷不住", "蚌埠住了", "笑不活", "草", "233",
        "lol", "hhh", "😄", "😂", "🤣",
    ),
    "sad": (
        "哭", "难过", "伤心", "难受", "呜呜", "可怜", "委屈", "emo", "泪", "遗憾", "舍不得",
        "求求", "求饶", "拜托", "呜呜呜", "泪奔", "破防", "心碎", "心累",
        "😭", "🥲", "😢",
    ),
    "angry": (
        "气死", "生气", "讨厌", "烦", "滚", "闭嘴", "过分", "可恶", "火大", "恼", "气炸", "烦死",
        "😡", "😤", "🤬",
    ),
    "shy": (
        "害羞", "脸红", "不好意思", "讨厌啦", "羞", "别这样",
        "😳", "😊", "🥰",
    ),
    "confused": (
        "?", "？", "啊这", "什么鬼", "为啥", "为什么", "看不懂", "没听懂", "啥", "嗯？",
        "无语", "汗", "汗颜", "离谱", "不明觉厉", "what",
        "🤔", "😅",
    ),
    "cute": (
        "可爱", "萌", "贴贴", "抱抱", "摸摸", "亲亲", "宝宝", "乖", "好可爱",
        "爱心", "比心", "爱你", "心动",
        "🥺", "😽", "💕",
    ),
    "greet": (
        "早", "早上好", "中午好", "下午好", "晚上好", "你好", "在吗", "在不在",
        "拜拜", "再见", "告辞", "挥手", "溜了", "走啦", "byebye",
        "hello", "hi", "嗨",
    ),
    "thanks": (
        "谢谢", "感谢", "多谢", "辛苦了", "麻烦你", "3q", "thanks", "thx", "谢啦",
    ),
    "sleep": (
        "困", "睡", "睡了", "晚安", "做梦", "休息", "熬夜", "眯一会",
        "打呼", "zzz", "睡觉觉", "困困",
        "😴", "💤",
    ),
    "shock": (
        "震惊", "卧槽", "我靠", "不是吧", "真的假的", "离谱", "牛", "厉害", "绝了",
        "😱", "🤯", "😲",
    ),
    "ok": (
        "好的", "收到", "行", "可以", "没问题", "知道了", "了解", "安排", "ok", "OK",
        "点赞", "赞一个", "好嘞", "成", "稳",
        "加油", "冲", "干巴爹", "奥利给",
        "👌", "👍",
    ),
    "happy": (
        "开心", "高兴", "太好了", "棒", "赞", "喜欢", "爱了", "舒服", "爽", "美滋滋",
        "😆", "😁", "🥳", "🎉",
    ),
}

# 用户输入 -> 情绪 key，中文英文都认
ALIASES: dict[str, str] = {}
for _key, _name in EMOTIONS.items():
    ALIASES[_key] = _key
    ALIASES[_name] = _key
ALIASES.update(
    {
        "笑死": "laugh",
        "搞笑": "laugh",
        "发笑": "laugh",
        "哭": "sad",
        "伤心": "sad",
        "气": "angry",
        "火": "angry",
        "疑问": "confused",
        "问号": "confused",
        "萌": "cute",
        "打招呼": "greet",
        "问候": "greet",
        "谢谢": "thanks",
        "困": "sleep",
        "睡觉": "sleep",
        "惊": "shock",
        "好": "ok",
        "可以": "ok",
        "开心": "happy",
        "高兴": "happy",
        "随机": "",
        "随便": "",
        "any": "",
        "random": "",
        "": "",
    }
)


# 消息里不是表情名字的方括号内容
_IGNORED_BRACKETS = {
    "图片", "表情", "动画表情", "语音", "视频", "文件", "链接", "回复", "引用消息",
    "未知消息", "合并转发", "位置", "商城表情", "收藏表情", "QQ表情", "贴图",
}


def extract_tag(text: str) -> str:
    """从消息文本里挖出 `[名字]`，QQ 的商城表情就是这么带名字的。

    比如收到 `[图片] [打招呼]`，返回「打招呼」。
    """

    content = text or ""
    for raw in re.findall(r"\[([^\[\]]{1,16})\]", content):
        name = raw.strip()
        if not name or name in _IGNORED_BRACKETS:
            continue
        return name
    return ""


def label(emotion: str) -> str:
    """情绪 key -> 中文名，未知的原样返回。"""

    key = (emotion or "").strip()
    if not key:
        return "未分类"
    return EMOTIONS.get(key, key)


def normalize(raw: str) -> str:
    """把用户写的情绪词归一成 key，认不出来就返回空（当作随机）。"""

    text = (raw or "").strip().lower()
    if not text:
        return ""
    if text in ALIASES:
        return ALIASES[text]
    for name, key in ALIASES.items():
        if name and name in text:
            return key
    # 英文 key 被中文名包住的情况，比如「有点开心」
    for key, name in EMOTIONS.items():
        if key in text:
            return key
    return ""


_NEGATIONS = ("不", "没", "别", "未", "莫", "非", "勿", "无")
_ASCII_WORD = re.compile(r"^[a-zA-Z0-9]+$")


def _ascii_boundary(word: str, text: str) -> bool:
    return bool(re.search(rf"(?<![a-zA-Z0-9]){re.escape(word)}(?![a-zA-Z0-9])", text))


def _hit(word: str, content: str, lowered: str) -> bool:
    """判断关键词是否出现，并跳过被否定的词（如「不开心」「不好笑」）。"""

    needle = word.lower()
    if _ASCII_WORD.match(needle):
        found = _ascii_boundary(needle, lowered)
    else:
        found = needle in lowered
    if not found:
        return False
    hay = lowered
    if hay.strip() == needle:
        # 整条消息就是这个词，不被当成否定
        return True
    start = 0
    while True:
        idx = hay.find(needle, start)
        if idx < 0:
            return False
        prefix = hay[max(0, idx - 3) : idx].rstrip()
        if not prefix or not any(ch in prefix for ch in _NEGATIONS):
            return True
        start = idx + 1


def detect(text: str) -> str:
    """从一句话里猜情绪，猜不出来返回空串。"""

    content = (text or "").strip()
    if not content:
        return ""
    # 整串本身就是情绪名（QQ 表情常常直接叫「打招呼」「点赞」这种）
    exact = ALIASES.get(content.lower())
    if exact:
        return exact
    lowered = content.lower()
    exact_token = content.lower() in {w for words in KEYWORDS.values() for w in words}
    scores: dict[str, int] = {}
    for key, words in KEYWORDS.items():
        score = 0
        for word in words:
            if not word or not _hit(word, content, lowered):
                continue
            # 问号单独出现就是疑惑，给足分量；其余长词更有说服力
            score += 2 if word in ("?", "？") else len(word)
            if exact_token:
                score += 1
        if score:
            scores[key] = score
    if not scores:
        return ""
    best = max(scores.items(), key=lambda kv: kv[1])
    # 分数太低就当没认出来，宁可不发也别发错
    return best[0] if best[1] >= 2 else ""


def describe(text: str, limit: int = 24) -> str:
    """把一段话压成短描述，用来给表情当说明。"""

    clean = " ".join((text or "").split())
    if not clean:
        return ""
    return clean if len(clean) <= limit else clean[:limit] + "…"
