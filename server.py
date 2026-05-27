import http.server
import json
import sqlite3
import urllib.parse
import hashlib
import os
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suggestions.db")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

CATEGORIES = ["工作环境", "薪酬福利", "流程效率", "文化建设", "其他"]
STATUSES = ["待处理", "已采纳", "已驳回", "处理中"]


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS suggestions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            is_anonymous INTEGER NOT NULL DEFAULT 0,
            submitter TEXT DEFAULT '',
            category TEXT NOT NULL,
            status TEXT DEFAULT '待处理',
            reply TEXT DEFAULT '',
            likes INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS likes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            suggestion_id INTEGER NOT NULL,
            browser_id TEXT NOT NULL,
            UNIQUE(suggestion_id, browser_id)
        )
    """)
    conn.commit()
    conn.close()


class SuggestionHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length:
            return self.rfile.read(length)
        return b""

    def _parse_json_body(self):
        raw = self._read_body()
        if raw:
            return json.loads(raw.decode("utf-8"))
        return {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/"):
            self._handle_api_get(path, parsed)
        else:
            self._serve_static(path)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/suggestions":
            self._create_suggestion()
        elif path.startswith("/api/suggestions/") and path.endswith("/like"):
            try:
                sid = int(path.split("/")[3])
            except (IndexError, ValueError):
                self._send_json({"error": "无效的建议ID"}, 400)
                return
            self._like_suggestion(sid)
        else:
            self._send_json({"error": "接口不存在"}, 404)

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/suggestions/") and path.endswith("/status"):
            try:
                sid = int(path.split("/")[3])
            except (IndexError, ValueError):
                self._send_json({"error": "无效的建议ID"}, 400)
                return
            self._update_status(sid)
        else:
            self._send_json({"error": "接口不存在"}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def _handle_api_get(self, path, parsed):
        if path == "/api/suggestions":
            self._list_suggestions(parsed)
        elif path == "/api/stats":
            self._get_stats()
        else:
            self._send_json({"error": "接口不存在"}, 404)

    def _create_suggestion(self):
        data = self._parse_json_body()
        content = data.get("content", "").strip()
        is_anonymous = int(data.get("is_anonymous", 0))
        submitter = data.get("submitter", "").strip() if not is_anonymous else ""
        category = data.get("category", "")

        if not content:
            self._send_json({"error": "建议内容不能为空"}, 400)
            return
        if not is_anonymous and not submitter:
            self._send_json({"error": "实名提交请填写姓名"}, 400)
            return
        if category not in CATEGORIES:
            self._send_json({"error": "无效的分类"}, 400)
            return

        conn = get_db()
        c = conn.cursor()
        c.execute(
            "INSERT INTO suggestions (content, is_anonymous, submitter, category) VALUES (?, ?, ?, ?)",
            (content, is_anonymous, submitter, category),
        )
        conn.commit()
        sid = c.lastrowid
        conn.close()
        self._send_json({"id": sid, "message": "提交成功"}, 201)

    def _list_suggestions(self, parsed):
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT * FROM suggestions ORDER BY created_at DESC")
        rows = c.fetchall()
        result = []
        for r in rows:
            item = {
                "id": r["id"],
                "content": r["content"],
                "is_anonymous": r["is_anonymous"],
                "submitter": r["submitter"] if not r["is_anonymous"] else "",
                "category": r["category"],
                "status": r["status"],
                "reply": r["reply"],
                "likes": r["likes"],
                "created_at": r["created_at"],
            }
            result.append(item)
        conn.close()
        self._send_json(result)

    def _update_status(self, sid):
        data = self._parse_json_body()
        status = data.get("status", "")
        reply = data.get("reply", "")

        if status and status not in STATUSES:
            self._send_json({"error": "无效的状态"}, 400)
            return

        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT id FROM suggestions WHERE id = ?", (sid,))
        if not c.fetchone():
            conn.close()
            self._send_json({"error": "建议不存在"}, 404)
            return

        if status:
            c.execute("UPDATE suggestions SET status = ? WHERE id = ?", (status, sid))
        if reply:
            c.execute("UPDATE suggestions SET reply = ? WHERE id = ?", (reply, sid))
        conn.commit()
        conn.close()
        self._send_json({"message": "更新成功"})

    def _like_suggestion(self, sid):
        data = self._parse_json_body()
        browser_id = data.get("browser_id", "")
        if not browser_id:
            self._send_json({"error": "缺少浏览器标识"}, 400)
            return

        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT id FROM suggestions WHERE id = ?", (sid,))
        if not c.fetchone():
            conn.close()
            self._send_json({"error": "建议不存在"}, 404)
            return

        c.execute(
            "SELECT id FROM likes WHERE suggestion_id = ? AND browser_id = ?",
            (sid, browser_id),
        )
        if c.fetchone():
            conn.close()
            self._send_json({"error": "你已经点过赞了"}, 400)
            return

        c.execute(
            "INSERT INTO likes (suggestion_id, browser_id) VALUES (?, ?)",
            (sid, browser_id),
        )
        c.execute("UPDATE suggestions SET likes = likes + 1 WHERE id = ?", (sid,))
        conn.commit()

        c.execute("SELECT likes FROM suggestions WHERE id = ?", (sid,))
        row = c.fetchone()
        conn.close()
        self._send_json({"likes": row["likes"], "message": "点赞成功"})

    def _get_stats(self):
        conn = get_db()
        c = conn.cursor()

        c.execute("SELECT category, COUNT(*) as cnt FROM suggestions GROUP BY category")
        category_stats = {row["category"]: row["cnt"] for row in c.fetchall()}
        for cat in CATEGORIES:
            if cat not in category_stats:
                category_stats[cat] = 0

        now = datetime.now()
        month_start = now.strftime("%Y-%m-01")
        c.execute(
            "SELECT COUNT(*) as cnt FROM suggestions WHERE created_at >= ?",
            (month_start,),
        )
        monthly_count = c.fetchone()["cnt"]

        c.execute("SELECT COUNT(*) as cnt FROM suggestions")
        total = c.fetchone()["cnt"]

        c.execute("SELECT COUNT(*) as cnt FROM suggestions WHERE status = '已采纳'")
        adopted = c.fetchone()["cnt"]

        adoption_rate = round(adopted / total * 100, 1) if total > 0 else 0.0

        c.execute("SELECT status, COUNT(*) as cnt FROM suggestions GROUP BY status")
        status_stats = {row["status"]: row["cnt"] for row in c.fetchall()}

        conn.close()
        self._send_json({
            "category_stats": category_stats,
            "monthly_count": monthly_count,
            "total": total,
            "adopted": adopted,
            "adoption_rate": adoption_rate,
            "status_stats": status_stats,
        })

    def _serve_static(self, path):
        if path == "/":
            path = "/index.html"
        file_path = os.path.join(STATIC_DIR, path.lstrip("/"))

        if not os.path.isfile(file_path):
            self.send_error(404)
            return

        ext = os.path.splitext(file_path)[1]
        content_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".ico": "image/x-icon",
        }
        content_type = content_types.get(ext, "application/octet-stream")

        with open(file_path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)


def main():
    init_db()
    os.makedirs(STATIC_DIR, exist_ok=True)
    http.server.HTTPServer.allow_reuse_address = True
    server = http.server.HTTPServer(("127.0.0.1", 8080), SuggestionHandler)
    print("创意收集箱服务已启动: http://127.0.0.1:8080")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
        server.server_close()


if __name__ == "__main__":
    main()
