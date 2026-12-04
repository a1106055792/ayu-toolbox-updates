#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本地红色书库同步到 GitHub 公开仓库（静态模式）。

用法:
  python scripts/sync_to_github.py            # 同步并推送
  python scripts/sync_to_github.py --dry-run  # 只准备文件，不推送

产物结构（仓库内）:
  red-library/books.json          书单（App 直接读）
  red-library/books/<id>.<ext>    书籍文件
  red-library/covers/<id><ext>    封面

Token 读取顺序: --token-file > GH_TOKEN 环境变量 > ~/.claude/.secrets/github_token
Token 只写入临时 credential store，用完即删，不打印。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
INDEX = os.path.join(DATA, "index.json")
BOOKS = os.path.join(DATA, "books")
COVERS = os.path.join(DATA, "covers")
DEFAULT_TOKEN_FILE = os.path.join(
    os.path.expanduser("~"), ".claude", ".secrets", "github_token")
MAX_ASSET = 95 * 1024 * 1024


def load_token(args):
    if args.token_file:
        with open(args.token_file, "r", encoding="utf-8") as f:
            return f.read().strip()
    env = os.environ.get("GH_TOKEN", "").strip()
    if env:
        return env
    if os.path.isfile(DEFAULT_TOKEN_FILE):
        with open(DEFAULT_TOKEN_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    sys.exit("[FAIL] 没有 token：--token-file / GH_TOKEN / %s 均缺失" % DEFAULT_TOKEN_FILE)


def load_index():
    if not os.path.exists(INDEX):
        return {"books": []}
    with open(INDEX, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) and isinstance(data.get("books"), list) else {"books": []}


def static_book(item):
    bid = item.get("id")
    fmt = (item.get("format") or "bin").lstrip(".")
    cover = item.get("cover")
    data = {
        "id": bid,
        "title": item.get("title"),
        "summary": item.get("summary"),
        "category": item.get("category"),
        "format": fmt,
        "size": item.get("size"),
        "cover": bool(cover),
        "createdAt": item.get("createdAt"),
        "downloadUrl": "books/%s.%s" % (bid, fmt),
        "coverUrl": ("covers/%s%s" % (bid, os.path.splitext(cover)[1].lower()))
        if cover else "",
    }
    return data


def prepare_staging(index, staging):
    books_dir = os.path.join(staging, "books")
    covers_dir = os.path.join(staging, "covers")
    os.makedirs(books_dir, exist_ok=True)
    os.makedirs(covers_dir, exist_ok=True)

    out = []
    skipped = []
    for item in index.get("books", []):
        bid = item.get("id")
        src = item.get("file")
        if not src or not os.path.isfile(src):
            skipped.append("%s: 源文件缺失" % bid)
            continue
        size = os.path.getsize(src)
        if size > MAX_ASSET:
            skipped.append("%s: %.1f MB 超过 GitHub 单文件限制" % (bid, size / 1048576.0))
            continue
        ext = os.path.splitext(src)[1].lower()
        shutil.copy2(src, os.path.join(books_dir, bid + ext))
        cover = item.get("cover")
        if cover and os.path.isfile(cover):
            cext = os.path.splitext(cover)[1].lower() or ".jpg"
            shutil.copy2(cover, os.path.join(covers_dir, bid + cext))
        out.append(static_book(item))

    with open(os.path.join(staging, "books.json"), "w", encoding="utf-8") as f:
        json.dump({"books": out}, f, ensure_ascii=False, indent=2)
    return out, skipped


def run(cmd, cwd=None, cred_file=None):
    full = list(cmd)
    if cred_file:
        full = ["git", "-c", "credential.helper=store --file=%s" % cred_file] + full[1:]
    print("  $ " + " ".join(full[:6]) + (" ..." if len(full) > 6 else ""))
    subprocess.run(full, cwd=cwd, check=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--repo", default="a1106055792/ayu-toolbox-updates")
    p.add_argument("--branch", default="main")
    p.add_argument("--token-file", default="")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    token = load_token(args) if not args.dry_run else ""
    index = load_index()

    staging = tempfile.mkdtemp(prefix="redlib_")
    try:
        books, skipped = prepare_staging(index, staging)
        print("[准备] %d 本，跳过 %d 本" % (len(books), len(skipped)))
        for s in skipped:
            print("  - " + s)

        if args.dry_run:
            print("[dry-run] staging: " + staging)
            print(json.dumps({"books": books}, ensure_ascii=False, indent=2)[:1200])
            return

        work = tempfile.mkdtemp(prefix="redlib_repo_")
        cred = tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8")
        cred_path = cred.name
        try:
            cred.write("https://x-access-token:%s@github.com\n" % token)
            cred.close()
            os.chmod(cred_path, 0o600)

            print("[clone] %s (depth 1)" % args.repo)
            run(["git", "clone", "--depth", "1", "--branch", args.branch,
                 "https://github.com/%s.git" % args.repo, work],
                cred_file=cred_path)

            target = os.path.join(work, "red-library")
            os.makedirs(target, exist_ok=True)
            # 同步服务端代码，保证远端 red-library 与本地一致
            for name in ("server.py", "admin.html", "README.md"):
                src = os.path.join(ROOT, name)
                if os.path.isfile(src):
                    shutil.copy2(src, os.path.join(target, name))
            scripts_dst = os.path.join(target, "scripts")
            os.makedirs(scripts_dst, exist_ok=True)
            shutil.copy2(os.path.join(ROOT, "scripts", "sync_to_github.py"),
                         os.path.join(scripts_dst, "sync_to_github.py"))
            # 清掉旧书籍/封面，保证与本地索引一致（删除的作品不下发）
            for sub in ("books", "covers"):
                d = os.path.join(target, sub)
                if os.path.isdir(d):
                    shutil.rmtree(d)
                shutil.copytree(os.path.join(staging, sub), d)
            shutil.copy2(os.path.join(staging, "books.json"),
                         os.path.join(target, "books.json"))

            run(["git", "add", "-A", "red-library"], cwd=work, cred_file=cred_path)
            msg = "sync: 红色书库 %s（%d 本）" % (
                time.strftime("%Y-%m-%d %H:%M"), len(books))
            run(["git", "-c", "user.name=ayu-sync", "-c",
                 "user.email=ayu-sync@users.noreply.github.com",
                 "commit", "-m", msg], cwd=work, cred_file=cred_path)
            run(["git", "push", "origin", args.branch], cwd=work, cred_file=cred_path)
            print("[完成] 已推送 %d 本" % len(books))
        finally:
            try:
                os.remove(cred_path)
            except OSError:
                pass
            shutil.rmtree(work, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit("[FAIL] git 命令失败：%s" % e)
