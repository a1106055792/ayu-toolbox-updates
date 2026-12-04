# 阿尤红色书库

自建云端书库：你上传书籍与摘要，读者在阿尤工具箱里浏览、下载。
下载地址与文件名**不含书名**，落盘后由 App 自动恢复真实书名——只防网络侧从文件名看出内容，不防内容深度检测。

## 启动

Windows（Git Bash）：

```bash
cd red-library
ADMIN_TOKEN=换成你的长随机串 python server.py
```

Linux：

```bash
export ADMIN_TOKEN='换成你的长随机串'
python3 server.py
```

默认端口 8520，数据在 `./data`。可用环境变量覆盖：

- `PORT` 监听端口
- `DATA_DIR` 数据目录
- `ADMIN_TOKEN` 管理令牌（不设则管理接口全部拒绝）
- `PUBLIC_BASE` 对外地址（可选，仅展示用）

## 管理

浏览器打开 `http://服务器:8520/admin`，先填管理令牌，再上传：
文件（epub/pdf）、完整书名、内容摘要、分类、可选封面。
EPUB 未指定封面时，服务端会尝试从 EPUB 的 `cover-image` 自动提取。

## 接口

- `GET /api/books?q=关键词` — 书单（含短期下载 token）
- `GET /api/books/{id}/cover` — 封面
- `GET /download/{id}?t=token` — 下载。token 10 分钟有效；响应文件名是随机 UUID，不含书名
- `POST /admin/api/upload` — 管理上传（`X-Admin-Token`）
- `DELETE /admin/api/books/{id}` — 管理删除
- `GET /books.json` / `GET /covers/<id>.<ext>` / `GET /books/<id>.<ext>` — 公开静态模式（无需 token，供 GitHub 托管与 App 默认地址使用）

## GitHub 静态托管（App 默认模式）

App 内置地址：

```
https://gh-proxy.com/https://raw.githubusercontent.com/a1106055792/ayu-toolbox-updates/main/red-library
```

上传完书后，把数据和代码同步到公开仓库：

```bash
# 在本目录
python scripts/sync_to_github.py            # 推送书单/封面/书籍 + 服务端代码
python scripts/sync_to_github.py --dry-run  # 只看会传什么
```

同步后结构：

```
red-library/
  books.json          # 书单（downloadUrl / coverUrl 相对路径）
  books/<id>.<ext>    # 书籍
  covers/<id><ext>    # 封面
  server.py / admin.html / scripts/
```

限制：GitHub 单文件 100MB（脚本在 >95MB 时跳过并提示）；公开仓库意味着书名和文件公开。

## 部署建议

- 用 Nginx/Caddy 反向代理并启用 HTTPS，App 只连 https。
- 服务只暴露 8520 给反代，别把管理令牌写进前端或 URL。
- 下载 token 短期有效且只绑 id；服务日志不含书名（路径只有 id）。
- 备份 `data/`（index.json + books + covers）。

## 隐私边界

HTTPS + 无书名 URL + 随机文件名，能避免校园/公司网络从文件名或路径看出你下载了什么；
如果对方做 TLS 解密或内容指纹检测，这不属于文件名混淆能解决的范围。
