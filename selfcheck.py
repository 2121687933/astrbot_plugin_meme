"""离线自检：不装 AstrBot 也能跑，验表情库、情绪识别和图片探测。"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from memekit import collect, emotion, importer  # noqa: E402
from memekit.store import MemeStore  # noqa: E402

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


def fake_png(size: int = 900) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * size


def fake_jpg(size: int = 900) -> bytes:
    return b"\xff\xd8\xff\xe0" + b"\x11" * size


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="memecheck-"))
    try:
        # ---------- 情绪 ----------
        check("认出笑", emotion.detect("哈哈哈哈笑死我了") == "laugh", emotion.detect("哈哈哈哈笑死我了"))
        check("认出难过", emotion.detect("呜呜我好难过") == "sad", emotion.detect("呜呜我好难过"))
        check("认出疑问", emotion.detect("这是什么？") == "confused", emotion.detect("这是什么？"))
        check("普通句子不瞎猜", emotion.detect("今天几号") == "", emotion.detect("今天几号"))
        check("空白不瞎猜", emotion.detect("   ") == "")
        check("情绪词归一 笑", emotion.normalize("笑") == "laugh")
        check("情绪词归一 英文", emotion.normalize("laugh") == "laugh")
        check("情绪词归一 随机", emotion.normalize("随机") == "")
        check("情绪名显示", emotion.label("shy") == "害羞", emotion.label("shy"))
        check("未知情绪原样", emotion.label("weird") == "weird")
        check("描述截断", emotion.describe("x" * 40, limit=10).endswith("…"))

        # ---------- 图片探测 ----------
        check("认 PNG", collect.guess_ext(fake_png()) == ".png")
        check("认 JPEG", collect.guess_ext(fake_jpg()) == ".jpg")
        check("认 GIF", collect.guess_ext(b"GIF89a" + b"\x00" * 20) == ".gif")
        check("认 WebP", collect.guess_ext(b"RIFF\x00\x00\x00\x00WEBP") == ".webp")
        check("认不出来给默认", collect.guess_ext(b"hello") == ".jpg")
        check("file:// 去前缀", collect._file_uri_to_path("file:///C:/a/b.png").endswith("C:/a/b.png"))

        # ---------- 仓库 ----------
        store = MemeStore(root, keep=5)
        store.ensure()
        img1 = root / "a.png"
        img1.write_bytes(fake_png())
        meme, created = store.add(img1, emotion="laugh", source="test")
        check("第一次收下是新建", created is True and meme is not None)
        check("编号是 sha1 前 16 位", meme is not None and len(meme.id) == 16)
        check("图片落盘", meme is not None and store.path_of(meme).is_file())
        check("计数为 1", store.count() == 1)

        again, created2 = store.add(img1, emotion="laugh")
        check("重复收不算新建", created2 is False)
        check("重复收 hits 加一", again is not None and again.hits == 2, str(again.hits if again else None))
        check("重复收不涨数量", store.count() == 1)

        img2 = root / "b.png"
        img2.write_bytes(fake_png(1000))
        store.add(img2, emotion="sad", desc="哭了")
        img3 = root / "c.png"
        img3.write_bytes(fake_png(1100))
        store.add(img3, emotion="laugh")
        check("三张都在", store.count() == 3)

        picked = store.pick(emotion="laugh", rng=None)
        check("按情绪挑得到", picked is not None and picked.emotion == "laugh")
        other_laugh = store.pick(emotion="laugh", rng=None, avoid_many={picked.id})
        check("避开刚用过的图", other_laugh is not None and other_laugh.id != picked.id)
        digest1 = collect.file_sha1(img1)
        check("见过计数第一次为 1", store.bump_seen(digest1) == 1)
        check("见过计数第二次为 2", store.bump_seen(digest1) == 2)
        store.clear_seen(digest1)
        check("收下后清掉见过记录", store.seen_count(digest1) == 0)
        fallback = store.pick(emotion="sleep")
        check("没这种情绪就退全库", fallback is not None)
        by_kw = store.pick(keyword="哭")
        check("按关键词挑得到", by_kw is not None and by_kw.emotion == "sad")
        store.mark_used(picked.id)
        check("用过计数加一", store.get(picked.id).used == 1)

        tally = store.emotions()
        check("情绪统计", tally.get("laugh") == 2 and tally.get("sad") == 1, str(tally))
        check("总大小大于零", store.total_size() > 0)

        store.set_meta(by_kw.id, desc="改成哭了")
        check("改描述", store.get(by_kw.id).desc == "改成哭了")

        store.save()
        fresh = MemeStore(root, keep=5)
        check("重新读索引", fresh.count() == 3)
        check("索引字段没丢", fresh.get(picked.id).used == 1)

        # 索引丢失/为空时，用图片文件自动恢复
        recover_root = root / "recover"
        recover_store = MemeStore(recover_root, keep=10)
        recover_store.ensure()
        recover_img = recover_root / "lost.png"
        recover_img.write_bytes(fake_png(1300))
        recover_store.add(recover_img, emotion="laugh")
        (recover_root / "index.json").write_text(
            '{"version": 1, "items": []}', encoding="utf-8"
        )
        recovered = MemeStore(recover_root, keep=10)
        check("空索引能从图片恢复", recovered.count() == 1, f"{recovered.count()} 张")
        check(
            "恢复的条目有编号",
            bool(recovered.all() and len(recovered.all()[0].id) == 16),
        )
        # 未加载过就 save，不能把磁盘上的索引覆盖成空
        fresh_store = MemeStore(recover_root, keep=10)
        fresh_store.save()
        check(
            "未加载就保存不会清空索引",
            MemeStore(recover_root, keep=10).count() == 1,
        )

        check("删掉一张", store.remove(img2.name and store.find_by_hash(collect.file_sha1(img2)).id))
        check("删完剩两张", store.count() == 2)

        # trim
        for i in range(6):
            path = root / f"trim{i}.png"
            path.write_bytes(fake_png(1200 + i * 7))
            store.add(path, emotion="cute")
        check("超过上限会裁", store.count() <= 5, str(store.count()))

        # ---------- normalize_file ----------
        raw = root / "raw.img"
        raw.write_bytes(fake_jpg())
        norm = collect.normalize_file(raw, root / "norm")
        check("归整后后缀正确", norm.suffix == ".jpg", norm.suffix)
        check("归整后文件名是 sha1", len(norm.stem) == 16)

        try:
            tiny = root / "tiny.png"
            tiny.write_bytes(b"\x89PNG")
            collect.normalize_file(tiny, root / "norm2")
            check("太小的图会被挡", False, "没抛异常")
        except collect.ImageError:
            check("太小的图会被挡", True)

        check("临时目录清理不炸", (collect.cleanup(root / "norm", 0.0) or True) is True)
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # ---------- QQ 表情名字 ----------
    check("从消息里挖表情名", emotion.extract_tag("[图片] [打招呼]") == "打招呼", emotion.extract_tag("[图片] [打招呼]"))
    check("普通图片不带名字", emotion.extract_tag("[图片]") == "", emotion.extract_tag("[图片]"))
    check("没有方括号就是空", emotion.extract_tag("今天天气不错") == "", emotion.extract_tag("今天天气不错"))
    check("表情名能当情绪用", emotion.detect("打招呼") == "greet", emotion.detect("打招呼"))
    check("点赞算好的", emotion.detect("点赞") == "ok", emotion.detect("点赞"))
    check("无语算疑惑", emotion.detect("无语") == "confused", emotion.detect("无语"))
    check("认不出的名字不乱猜", emotion.detect("饿了") == "", emotion.detect("饿了"))
    main_source = (Path(__file__).resolve().parent / "main.py").read_text(encoding="utf-8")
    check("数据目录只走 AstrBot 所在目录", 'Path(__file__).resolve().parent / "data"' not in main_source and "Path.cwd()" not in main_source)
    check("否定词不当正情绪 不开心", emotion.detect("我不开心") == "", emotion.detect("我不开心"))
    check("否定词不当正情绪 不好笑", emotion.detect("这个一点也不好笑") == "", emotion.detect("这个一点也不好笑"))
    check("否定词不当正情绪 不生气", emotion.detect("你别生气") == "", emotion.detect("你别生气"))
    check("英文整词匹配", emotion.detect("lol") == "laugh" and emotion.detect("lollipop") == "", emotion.detect("lollipop"))

    # ---------- 批量导入 ----------
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src_dir = root / "qq_emoji"
        (src_dir / "408").mkdir(parents=True)
        (src_dir / "408" / "png").write_bytes(fake_png(900))
        (src_dir / "笑").mkdir()
        (src_dir / "笑" / "haha.png").write_bytes(fake_jpg(1200))
        (src_dir / "tiny.png").write_bytes(b"\x89PNG")
        (src_dir / "note.txt").write_text("x", encoding="utf-8")

        check("discover_dirs 不炸", isinstance(importer.discover_dirs(), list))
        found = list(importer.walk_images(src_dir))
        check("能找到图片（含无扩展名的）", len(found) == 3, f"找到 {len(found)} 个")
        check("能从目录名猜情绪", importer.guess_emotion("笑") == "laugh", importer.guess_emotion("笑"))
        check("数字目录名不猜情绪", importer.guess_emotion("408") == "", "")
        tags = importer.guess_tags(src_dir / "笑" / "haha.png")
        check("标签里带目录名", "笑" in tags and "haha" in tags, str(tags))

        store = MemeStore(root / "store", keep=50)
        res = importer.import_path(store, src_dir, max_count=10)
        check("导入后库里有 2 张", store.count() == 2, f"{store.count()} 张")
        check("太小的图被跳过", res.skipped >= 1, f"跳过 {res.skipped}")
        res2 = importer.import_path(store, src_dir, max_count=10)
        check("重复导入不再增加", store.count() == 2 and res2.added == 0, f"新增 {res2.added}")

        import zipfile

        zp = root / "pack.zip"
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("a/1.png", fake_png(800))
            zf.writestr("a/2.png", fake_png(900)[:-1] + b"z")
            zf.writestr("readme.txt", "hi")
        got = list(importer.iter_zip_images(zp))
        check("zip 里只挑图片", len(got) == 2, f"{len(got)} 个")
        before = store.count()
        res3 = importer.import_path(store, zp, max_count=10)
        check("zip 也能导进来", store.count() == before + 2, f"{store.count()} 张")
        check("导入结果有描述", "张" in res3.describe(), res3.describe())

        limited = MemeStore(root / "store2", keep=50)
        res4 = importer.import_many(limited, [src_dir], max_count=1)
        check("max_count 限制生效", res4.added <= 1, f"新增 {res4.added}")

    print()
    print(f"结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
