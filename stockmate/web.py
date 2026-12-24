"""HTTP 伺服器：只接受本機瀏覽器，提供畫面與 JSON。"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from contextlib import closing
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from stockmate import llm
from stockmate.service import ROOT, UPDATED, Service
from stockmate.store import Store

ALREADY_RUNNING = 4  # 結束代碼：連接埠已被使用
STATIC = Path(__file__).with_name("static")
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/styles.css": ("styles.css", "text/css")}
MAX_BODY = 16_384
log = logging.getLogger("stockmate")


class Server(ThreadingHTTPServer):
    request_queue_size = 128  # 預設 5，同時開幾個分頁就會有連線被拒絕
    allow_reuse_address = os.name != "nt"  # Windows 上開著會讓兩個股伴同時搶同一個連接埠


def make_handler(service: Service) -> type[BaseHTTPRequestHandler]:
    gets = {
        "/api/live": lambda q: service.live(),
        "/api/today": lambda q: service.today(),
        "/api/stock": lambda q: service.stock(q.get("symbol", "")),
        "/api/backtest": lambda q: service.backtest(q.get("symbol", "")),
        "/api/search": lambda q: service.search(q.get("q", "")),
        "/api/sectors": lambda q: service.sectors(),
        "/api/sector": lambda q: service.sector(q.get("key", "")),
    }
    posts = {
        "/api/watch": lambda b: service.watch(b.get("symbol")),
        "/api/unwatch": lambda b: service.unwatch(b.get("symbol")),
        "/api/buy": lambda b: service.buy(b.get("symbol"), b.get("price")),
        "/api/sold": lambda b: service.sold(b.get("symbol")),
        "/api/sectors/refresh": lambda b: service.refresh_sectors(),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _head(self, status: int, content_type: str, length: int | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src data:; frame-ancestors 'none'; base-uri 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.end_headers()

        def _json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode()
            self._head(status, "application/json", len(body))
            self.wfile.write(body)

        def _local(self) -> bool:
            """擋掉其他網站透過瀏覽器偷打本機 API（含 DNS rebinding）。"""
            port = self.server.server_address[1]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in allowed and (origin is None or urlsplit(origin).netloc in allowed)

        def _run(self, action: Any, arg: dict[str, Any]) -> None:
            try:
                self._json(200, action(arg))
            except ConnectionError:
                pass  # 使用者已離開這一頁
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except OSError as exc:
                log.warning("%s：%s", self.path, exc)
                self._json(502, {"error": "資料來源暫時沒有回應，請稍後再試。"})
            except Exception:
                log.exception(self.path)
                self._json(500, {"error": "程式發生錯誤，詳細內容在啟動程式的視窗裡。"})

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if not self._local():
                self._json(403, {"error": "只接受本機連線"})
            elif url.path in FILES:
                name, content_type = FILES[url.path]
                body = (STATIC / name).read_bytes()
                self._head(200, content_type, len(body))
                self.wfile.write(body)
            elif url.path in gets:
                self._run(gets[url.path], dict(parse_qsl(url.query)))
            else:
                self._json(404, {"error": "沒有這個頁面"})

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            raw = self.rfile.read(min(max(length, 0), 1_000_000))  # 先讀完再拒絕，否則 Windows 會直接重設連線
            if not 0 <= length <= MAX_BODY:
                return self._json(413, {"error": "內容太長"})
            if not self._local():
                return self._json(403, {"error": "只接受本機連線"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self._json(400, {"error": "請求格式不正確"})
            if self.path == "/api/ask":
                return self._ask(body)
            if self.path in posts:
                return self._run(posts[self.path], body)
            self._json(404, {"error": "沒有這個頁面"})

        def _ask(self, body: dict[str, Any]) -> None:
            """逐行送出 JSON：{"t": 文字}，最後是 {"done": true, "unknown": [...]} 或 {"error": ...}。"""
            question = body.get("question") or llm.EXPLAIN
            if not isinstance(question, str) or len(question) > 500:
                return self._json(400, {"error": "問題請在 500 字以內"})
            try:
                stock = service.stock(body.get("symbol"))
            except (OSError, ValueError) as exc:
                return self._json(400, {"error": str(exc) if isinstance(exc, ValueError) else "抓不到這檔股票的資料，請稍後再試。"})
            quote = service.quotes.get(stock["symbol"])
            source = llm.facts(stock["name"], stock, asdict(quote) if quote else None, question)

            def send(data: dict[str, Any]) -> None:
                self.wfile.write(json.dumps(data, ensure_ascii=False).encode() + b"\n")
                self.wfile.flush()

            self._head(200, "application/x-ndjson")
            answer = ""
            service.answering.add(self)
            try:
                # 使用者按停止時 send 會失敗，closing 跟著關掉和模型的連線
                with closing(llm.stream(f"資料：\n{source}\n\n問題：{question}")) as parts:
                    for text in parts:
                        answer += text
                        send({"t": text})
                send({"done": True, "unknown": llm.unknown_numbers(answer, f"{source}\n{question}")})
            except llm.LLMError as exc:
                try:
                    send({"error": str(exc)})
                except ConnectionError:
                    pass
            except ConnectionError:
                pass
            finally:
                service.answering.discard(self)

    return Handler


def main(port: int = 8000, data: Path = ROOT / "data", supervised: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    service = Service(Store(data / "market.db", legacy=data / "stockmate.db"), supervised)
    try:
        server = Server(("127.0.0.1", port), make_handler(service))
    except OSError as exc:
        print(f"無法使用連接埠 {port}，股伴可能已經在執行：http://127.0.0.1:{port}（{exc}）", flush=True)
        sys.exit(ALREADY_RUNNING)
    threading.Thread(target=service.run_forever, daemon=True).start()
    print(f"股伴已啟動：http://127.0.0.1:{port}（按 Ctrl+C 結束）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
