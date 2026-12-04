#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
阿尤红色书库 — 零依赖单文件服务。

用法:
  set ADMIN_TOKEN=你的管理令牌   (Windows)
  export ADMIN_TOKEN=你的管理令牌 (Linux)
  python server.py

环境变量:
  PORT          监听端口，默认 8520
  DATA_DIR      数据目录，默认 ./data
  ADMIN_TOKEN   管理令牌（必填，未设置则拒绝管理接口）
  PUBLIC_BASE   对外地址（可选，仅显示用）

接口:
  GET  /api/books?q=          书单（id/title/summary/category/format/size/cover）
  GET  /api/books/{id}/cover  封面
  GET  /download/{id}?t=     下载（token 10 分钟，文件名随机，不含书名）
  GET  /admin                管理网页
  POST /admin/api/upload     上传（multipart: file, title, summary, category, cover?）
  DELETE /admin/api/books/{id}
"""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import sys
import threading
import time
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
BOOKS = os.path.join(DATA, "books")
COVERS = os.path.join(DATA, "covers")
INDEX = os.path.join(DATA, "index.json")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
PORT = int(os.environ.get("PORT", "8520"))
MAX_UPLOAD = 512 * 1024 * 1024
LOCK = threading.Lock()

os.makedirs(BOOKS, exist_ok=True)
os.makedirs(COVERS, exist_ok=True)


def _secret():
    path = os.path.join(DATA, "secret.key")
    if os.path.exists(path):
        return open(path, "rb").read().strip()
    value = base64.urlsafe_b64encode(os.urandom(32))
    with open(path, "wb") as f:
        f.write(value)
    return value


SECRET = _secret()


def load_index():
    if not os.path.exists(INDEX):
        return {"books": []}
    try:
        with open(INDEX, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("books"), list):
            return data
    except Exception:
        pass
    return {"books": []}


def save_index(index):
    tmp = INDEX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)
    os.replace(tmp, INDEX)


def make_token(book_id):
    exp = int(time.time()) + 600
    raw = ("%s.%d" % (book_id, exp)).encode()
    sig = hmac.new(SECRET, raw, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(raw + b"." + sig).decode().rstrip("=")


def check_token(book_id, token):
    if not token:
        return False
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        payload, sig = raw.rsplit(b".", 1)
        if not hmac.compare_digest(
                sig, hmac.new(SECRET, payload, hashlib.sha256).digest()):
            return False
        bid, exp = payload.decode().rsplit(".", 1)
        return bid == book_id and int(exp) >= int(time.time())
    except Exception:
        return False


def public_book(item):
    return {
        "id": item.get("id"),
        "title": item.get("title"),
        "summary": item.get("summary"),
        "category": item.get("category"),
        "format": item.get("format"),
        "size": item.get("size"),
        "cover": bool(item.get("cover")),
        "createdAt": item.get("createdAt"),
    }


def find_book(index, book_id):
    for item in index.get("books", []):
        if item.get("id") == book_id:
            return item
    return None


def static_book(item):
    """静态托管清单：本地服务与 GitHub 静态目录共用同一套字段。"""
    bid = item.get("id")
    fmt = (item.get("format") or "bin").lstrip(".")
    data = public_book(item)
    data["downloadUrl"] = "books/%s.%s" % (bid, fmt)
    cover = item.get("cover")
    if cover:
        cext = os.path.splitext(cover)[1].lower() or ".jpg"
        data["coverUrl"] = "covers/%s%s" % (bid, cext)
    else:
        data["coverUrl"] = ""
    return data


def decode_text(raw):
    """表单字段可能是 UTF-8（浏览器）或 GBK（Windows curl），两者都兼容。"""
    if raw is None:
        return ""
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc).strip()
        except Exception:
            pass
    return raw.decode("utf-8", "ignore").strip()


def parse_multipart(content_type, body):
    m = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not m:
        return {}
    boundary = ("--" + m.group(1)).encode()
    fields = {}
    for part in body.split(boundary):
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        if not part or part in (b"--", b"--\r\n") or part.startswith(b"--"):
            continue
        if b"\r\n\r\n" not in part:
            continue
        head, data = part.split(b"\r\n\r\n", 1)
        headers = head.decode("utf-8", "ignore")
        name = re.search(r'name="([^"]*)"', headers)
        if not name:
            continue
        filename = re.search(r'filename="([^"]*)"', headers)
        fields[name.group(1)] = (data, filename.group(1) if filename else None)
    return fields


def epub_cover(path):
    """从 EPUB 里找 cover-image 图片，返回 (bytes, ext) 或 None。"""
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            opf = next((n for n in names if n.lower().endswith(".opf")), None)
            if not opf:
                return None
            xml = z.read(opf).decode("utf-8", "ignore")
            href = None
            m = re.search(
                r'<item[^>]*properties="[^"]*cover-image[^"]*"[^>]*href="([^"]+)"', xml)
            if m:
                href = m.group(1)
            else:
                m = re.search(r'<meta[^>]+name="cover"[^>]+content="([^"]+)"', xml)
                if m:
                    target_id = m.group(1)
                    mi = re.search(
                        r'<item[^>]*id="%s"[^>]*href="([^"]+)"' % re.escape(target_id), xml)
                    if mi:
                        href = mi.group(1)
            if not href:
                return None
            base = os.path.dirname(opf)
            candidates = [href, (base + "/" + href).lstrip("/")]
            for name in names:
                if name.endswith(href) or os.path.basename(name) == os.path.basename(href):
                    candidates.append(name)
            for name in candidates:
                if name in names:
                    return z.read(name), os.path.splitext(name)[1].lower()
    except Exception:
        pass
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "AyuRedLibrary/1.0"

    def log_message(self, fmt, *args):
        # 日志只记录方法+路径，下载路径本身只含 id，不含书名
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, ctype, download_name=None):
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "public, max-age=3600")
        if download_name:
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % download_name)
        self.end_headers()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(256 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _text(self, code, text, ctype="text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _admin_ok(self):
        token = self.headers.get("X-Admin-Token", "")
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        return bool(ADMIN_TOKEN) and hmac.compare_digest(token, ADMIN_TOKEN)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/admin":
            page = os.path.join(ROOT, "admin.html")
            if os.path.exists(page):
                self._text(200, open(page, encoding="utf-8").read(),
                           "text/html; charset=utf-8")
            else:
                self._text(404, "admin.html not found")
            return

        if path == "/books.json":
            q = (query.get("q") or [""])[0].strip().lower()
            index = load_index()
            books = []
            for item in index.get("books", []):
                if q and q not in (item.get("title", "") + item.get("summary", "")
                                   + item.get("category", "")).lower():
                    continue
                books.append(static_book(item))
            self._json(200, {"books": books})
            return

        m = re.fullmatch(r"/covers/([0-9a-zA-Z]+)(\.[a-zA-Z0-9]+)", path)
        if m:
            item = find_book(load_index(), m.group(1))
            cover = item.get("cover") if item else None
            if cover and os.path.exists(cover):
                ctype = "image/png" if cover.lower().endswith(".png") else "image/jpeg"
                self._send_file(cover, ctype)
            else:
                self._text(404, "no cover")
            return

        m = re.fullmatch(r"/books/([0-9a-zA-Z]+)(\.[a-zA-Z0-9]+)", path)
        if m:
            item = find_book(load_index(), m.group(1))
            fp = item.get("file") if item else None
            if not fp or not os.path.exists(fp):
                self._text(404, "file missing")
                return
            fmt = (item.get("format") or "").lower()
            ctype = {
                "epub": "application/epub+zip",
                "pdf": "application/pdf",
                "mobi": "application/x-mobipocket-ebook",
                "azw3": "application/vnd.amazon.ebook",
                "txt": "text/plain; charset=utf-8",
            }.get(fmt, "application/octet-stream")
            self._send_file(fp, ctype)
            return

        if path == "/api/books":
            q = (query.get("q") or [""])[0].strip().lower()
            index = load_index()
            books = []
            for item in index.get("books", []):
                if q and q not in (item.get("title", "") + item.get("summary", "")
                                   + item.get("category", "")).lower():
                    continue
                data = public_book(item)
                data["downloadToken"] = make_token(item["id"])
                books.append(data)
            self._json(200, {"books": books})
            return

        m = re.fullmatch(r"/api/books/([0-9a-zA-Z]+)/cover", path)
        if m:
            book_id = m.group(1)
            item = find_book(load_index(), book_id)
            cover = item.get("cover") if item else None
            if cover and os.path.exists(cover):
                data = open(cover, "rb").read()
                ctype = "image/png" if cover.lower().endswith(".png") else "image/jpeg"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(data)
            else:
                self._text(404, "no cover")
            return

        m = re.fullmatch(r"/download/([0-9a-zA-Z]+)", path)
        if m:
            book_id = m.group(1)
            token = (query.get("t") or [""])[0]
            item = find_book(load_index(), book_id)
            if not item or not check_token(book_id, token):
                self._json(403, {"error": "invalid or expired token"})
                return
            file_path = item.get("file")
            if not file_path or not os.path.exists(file_path):
                self._json(404, {"error": "file missing"})
                return
            size = os.path.getsize(file_path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            # 关键：下载文件名随机，且不含书名/扩展名含义
            self.send_header("Content-Disposition",
                             'attachment; filename="%s.bin"' % uuid.uuid4().hex)
            self.send_header("X-Content-Kind", item.get("format", "bin"))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(file_path, "rb") as f:
                while True:
                    chunk = f.read(256 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        self._text(404, "not found")

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/admin/api/upload":
            self._text(404, "not found")
            return
        if not self._admin_ok():
            self._json(403, {"error": "admin token required"})
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > MAX_UPLOAD:
            self._json(400, {"error": "invalid size"})
            return
        body = self.rfile.read(length)
        fields = parse_multipart(self.headers.get("Content-Type", ""), body)
        if "file" not in fields:
            self._json(400, {"error": "missing file"})
            return
        file_data, filename = fields["file"]
        title = decode_text(fields.get("title", (b"", None))[0])
        summary = decode_text(fields.get("summary", (b"", None))[0])
        category = decode_text(fields.get("category", (b"", None))[0])
        if not title:
            self._json(400, {"error": "title required"})
            return
        ext = os.path.splitext(filename or "")[1].lower()
        if ext not in (".epub", ".pdf", ".mobi", ".azw3", ".txt"):
            self._json(400, {"error": "unsupported format"})
            return
        book_id = uuid.uuid4().hex[:12]
        file_name = book_id + ext
        file_path = os.path.join(BOOKS, file_name)
        with open(file_path, "wb") as f:
            f.write(file_data)

        cover_path = ""
        cover_field = fields.get("cover")
        if cover_field and cover_field[0]:
            cover_data, cover_name = cover_field
            cext = os.path.splitext(cover_name or "")[1].lower()
            if cext not in (".jpg", ".jpeg", ".png"):
                cext = ".jpg"
            cover_path = os.path.join(COVERS, book_id + cext)
            with open(cover_path, "wb") as f:
                f.write(cover_data)
        elif ext == ".epub":
            found = epub_cover(file_path)
            if found:
                cover_data, cext = found
                if cext not in (".jpg", ".jpeg", ".png"):
                    cext = ".jpg"
                cover_path = os.path.join(COVERS, book_id + cext)
                with open(cover_path, "wb") as f:
                    f.write(cover_data)

        item = {
            "id": book_id,
            "title": title,
            "summary": summary,
            "category": category,
            "format": ext.lstrip("."),
            "size": len(file_data),
            "file": file_path,
            "cover": cover_path,
            "createdAt": int(time.time()),
        }
        with LOCK:
            index = load_index()
            index.setdefault("books", []).append(item)
            save_index(index)
        self._json(200, {"ok": True, "book": public_book(item)})

    def do_DELETE(self):
        m = re.fullmatch(r"/admin/api/books/([0-9a-zA-Z]+)",
                         urlparse(self.path).path)
        if not m:
            self._text(404, "not found")
            return
        if not self._admin_ok():
            self._json(403, {"error": "admin token required"})
            return
        book_id = m.group(1)
        with LOCK:
            index = load_index()
            item = find_book(index, book_id)
            if not item:
                self._json(404, {"error": "not found"})
                return
            index["books"] = [b for b in index.get("books", [])
                              if b.get("id") != book_id]
            save_index(index)
        for key in ("file", "cover"):
            path = item.get(key)
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
        self._json(200, {"ok": True})


def main():
    if not ADMIN_TOKEN:
        print("[警告] 未设置 ADMIN_TOKEN，管理接口将拒绝所有请求。", file=sys.stderr)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("Ayu Red Library listening on :%d" % PORT)
    print("Data dir: %s" % DATA)
    server.serve_forever()


if __name__ == "__main__":
    main()
