#!/usr/bin/env python3
"""
import_feeds.py — 把本订阅库的分类文件合并进 podcast-bridge 的 subscriptions.json

把 feeds/ 下的分类按 RSS 地址或节目名去重，追加到 subscriptions.json。
已有订阅不会被覆盖。本命令不下载单集，导入后可用 rss sync 同步元数据。

用法:
    # 预览将要导入哪些（不写文件）
    python import_feeds.py --all --dry-run

    # 导入全部分类
    python import_feeds.py --all

    # 只导入 AI 和 科技商业
    python import_feeds.py --category ai tech-business

    # 指定 subscriptions.json 路径（默认是上一级目录）
    python import_feeds.py --all --target ../subscriptions.json

分类名就是 feeds/ 下的文件名去掉 .json：
    ai  tech-business  humanities-society  culture-art  health
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FEEDS_DIR = Path(__file__).resolve().with_name("feeds")
DEFAULT_TARGET = Path(__file__).resolve().parent.parent / "subscriptions.json"
# subscriptions.json 真正需要的字段；分类文件里的 category/note 等元数据不会写进去
KEEP_FIELDS = ("name", "rss_url", "added_at", "last_synced", "updated_at")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_json_array(path: Path, *, missing_ok: bool = False) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        if missing_ok and isinstance(e, FileNotFoundError):
            return []
        sys.exit(f"无法读取 JSON: {path} ({e})")
    if not isinstance(data, list) or any(not isinstance(e, dict) for e in data):
        sys.exit(f"需要 JSON 对象数组: {path}")
    for index, entry in enumerate(data, 1):
        for field in ("name", "rss_url"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                sys.exit(f"{path} 第 {index} 项的 {field} 需要非空字符串")
    return data


def write_json_array(path: Path, data: list[dict]) -> None:
    """先在同一目录完整写出，避免中途失败时截断已有订阅。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def available_categories() -> list[str]:
    if not FEEDS_DIR.exists():
        return []
    return sorted(p.stem for p in FEEDS_DIR.glob("*.json"))


def collect_entries(categories: list[str]) -> list[dict]:
    entries: list[dict] = []
    for cat in categories:
        path = FEEDS_DIR / f"{cat}.json"
        if not path.exists():
            sys.exit(f"❌ 找不到分类文件: {path}\n可用分类: {', '.join(available_categories())}")
        entries.extend(load_json_array(path))
    return entries


def normalize(entry: dict) -> dict:
    out = {k: entry[k] for k in KEEP_FIELDS if k in entry and entry[k] is not None}
    out["name"] = entry["name"].strip()
    out["rss_url"] = entry["rss_url"].strip()
    out.setdefault("added_at", now_iso())
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="合并分类订阅到 subscriptions.json")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="导入全部分类")
    group.add_argument("--category", nargs="+", metavar="NAME", help="只导入指定分类")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET,
                        help=f"subscriptions.json 路径（默认 {DEFAULT_TARGET}）")
    parser.add_argument("--dry-run", action="store_true", help="只预览不写入")
    args = parser.parse_args()

    cats = available_categories() if args.all else args.category
    if not cats:
        sys.exit(f"❌ feeds/ 下没有分类文件。可用分类: {', '.join(available_categories())}")

    new_entries = collect_entries(cats)
    existing = load_json_array(args.target, missing_ok=True)

    # URL 的路径和查询参数可能区分大小写。
    def key_url(e: dict) -> str:
        return e["rss_url"].strip()

    def key_name(e: dict) -> str:
        return e["name"].strip().casefold()

    seen_url = {key_url(e) for e in existing}
    seen_name = {key_name(e): key_url(e) for e in existing}

    to_add: list[dict] = []
    skipped = 0
    for e in new_entries:
        if key_url(e) in seen_url or key_name(e) in seen_name:
            if key_name(e) in seen_name and seen_name[key_name(e)] != key_url(e):
                print(f"  ! 同名但 RSS 不同，保留现有地址: {e['name']}")
            skipped += 1
            continue
        to_add.append(normalize(e))
        seen_url.add(key_url(e))
        seen_name[key_name(e)] = key_url(e)

    print(f"分类: {', '.join(cats)}")
    print(f"候选 {len(new_entries)} 个，已存在跳过 {skipped} 个，新增 {len(to_add)} 个。")
    for e in to_add:
        print(f"  + {e['name']}  ->  {e['rss_url']}")

    if args.dry_run:
        print("\n(--dry-run，未写入)")
        return 0
    if not to_add:
        print("\n没有需要新增的订阅。")
        return 0

    merged = existing + to_add
    try:
        write_json_array(args.target, merged)
    except OSError as exc:
        print(f"无法写入 {args.target}: {exc}", file=sys.stderr)
        return 1
    print(f"\n✅ 已写入 {args.target}（共 {len(merged)} 个订阅）。")
    if args.target.resolve() == DEFAULT_TARGET.resolve():
        print("回到项目根目录后可以同步，例如：")
        for e in to_add[:3]:
            print(f'  python transcribe.py rss sync "{e["name"]}" --limit 50')
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
