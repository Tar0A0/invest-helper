"""HTTP 伺服器：只接受這台電腦的瀏覽器，提供畫面與 JSON。"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from stockmate import game, llm
from stockmate.service import ROOT, UPDATED, Service
from stockmate.store import Store

ALREADY_RUNNING = 4  # 結束代碼：連接埠已被使用
STATIC = Path(__file__).with_name("static")
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
MAX_BODY = 16_384
log = logging.getLogger("stockmate")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # 預設 5，同時載入好幾個檔案就會有連線被拒絕
    allow_reuse_address = os.name != "nt"  # Windows 上開著會讓兩個股伴同時搶同一個連接埠


def make_handler(service: Service) -> type[BaseHTTPRequestHandler]:
    gets = {
        "/api/live": lambda q: service.live(),
        "/api/today": lambda q: service.today(),
        "/api/stock": lambda q: service.stock(q.get("symbol")),
        "/api/search": lambda q: service.search(q.get("q")),
        "/api/lessons": lambda q: service.lessons(),
        "/api/scam": lambda q: service.scam(),
        "/api/game": lambda q: game.deal(q.get("kind")),
        "/api/plan": lambda q: service.plan(),
        "/api/practice": lambda q: service.practice_view(),
        "/api/sectors": lambda q: service.sectors(),
        "/api/sector": lambda q: service.sector(q.get("name", ""), q.get("market", "")),
        "/api/proof": lambda q: service.proof(),
    }
    posts = {
        "/api/lesson": lambda b: service.save_lesson(b.get("id"), b.get("score")),
        "/api/plan": lambda b: service.save_plan(b.get("answers")),
        "/api/order": lambda b: service.order(b.get("symbol"), b.get("side"), b.get("shares"), b.get("limit")),
        "/api/order/cancel": lambda b: service.cancel(b.get("id")),
        "/api/watch": lambda b: service.watch(b.get("symbol")),
        "/api/unwatch": lambda b: service.unwatch(b.get("symbol")),
        "/api/buy": lambda b: service.buy(b.get("symbol"), b.get("price")),
        "/api/sold": lambda b: service.sold(b.get("symbol")),
        "/api/quick": lambda b: service.quick(b),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _head(self, status: int, content_type: str, length: int | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.end_headers()

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            try:
                self._head(status, content_type, len(body))
                self.wfile.write(body)
            except ConnectionError:
                pass  # 使用者已離開這一頁

        def _json(self, status: int, data: Any) -> None:
            self._send(status, "application/json", json.dumps(data, ensure_ascii=False).encode())

        def _local(self) -> bool:
            """擋掉其他網站透過瀏覽器偷打本機 API（含 DNS rebinding）。"""
            port = self.server.server_address[1]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in allowed and (origin is None or origin in {f"http://{a}" for a in allowed})

        def _run(self, action: Any, arg: dict[str, Any]) -> None:
            try:
                status, data = 200, action(arg)
            except ValueError as e:
                status, data = 400, {"error": str(e)}
            except (OSError, RuntimeError) as e:
                log.warning("%s：%s", self.path, e)
                status, data = 502, {"error": "資料來源暫時沒有回應，請過一分鐘再試。"}
            except Exception:
                log.exception(self.path)
                status, data = 500, {"error": "股伴出錯了，詳細內容在啟動股伴的黑色視窗裡。請再試一次。"}
            self._json(status, {"ok": True} if data is None else data)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if not self._local():
                return self._json(403, {"error": "股伴只接受這台電腦的瀏覽器。"})
            if url.path in gets:
                return self._run(gets[url.path], dict(parse_qsl(url.query)))
            name = url.path.removeprefix("/") or "index.html"
            file = next((p for p in STATIC.iterdir() if p.name == name and p.suffix in TYPES), None)  # 只給資料夾裡真的有的檔名
            if file is None:
                return self._json(404, {"error": "沒有這個頁面。"})
            self._send(200, TYPES[file.suffix], file.read_bytes())

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            raw = self.rfile.read(min(max(length, 0), 1_000_000))  # 先讀完再拒絕，否則 Windows 會直接重設連線
            if not 0 <= length <= MAX_BODY:
                return self._json(413, {"error": "內容太長了。"})
            if not self._local():
                return self._json(403, {"error": "股伴只接受這台電腦的瀏覽器。"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self._json(400, {"error": "送出的內容看不懂，請重新整理頁面再試一次。"})
            path = urlsplit(self.path).path
            if path == "/api/ask":
                return self._ask(body)
            if path in posts:
                return self._run(posts[path], body)
            self._json(404, {"error": "沒有這個功能。"})

        def _ask(self, body: dict[str, Any]) -> None:
            """一行一個 JSON：{"t": 文字}，最後是 {"done": true, "unknown": [...]} 或 {"error": ...}。"""
            question = body.get("question") or llm.EXPLAIN
            if not isinstance(question, str) or len(question) > 500:
                return self._json(400, {"error": "問題請在 500 字以內。"})
            try:
                source = service.ask_source(question, body.get("symbol"))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except (OSError, RuntimeError) as e:
                log.warning("問 AI：%s", e)
                return self._json(502, {"error": "抓不到這檔股票的資料，請過一分鐘再試。"})

            def send(data: dict[str, Any]) -> None:
                self.wfile.write(json.dumps(data, ensure_ascii=False).encode() + b"\n")
                self.wfile.flush()

            answer = ""
            service.answering.add(self)
            try:
                self._head(200, "application/x-ndjson")
                # 使用者按停止時 send 會失敗，closing 跟著關掉和模型的連線，Ollama 就停止運算
                with closing(llm.stream(f"資料：\n{source}\n\n問題：{question}")) as parts:
                    for text in parts:
                        answer += text
                        send({"t": text})
                send({"done": True, "unknown": llm.unknown_numbers(answer, f"{source}\n{question}")})
            except llm.LLMError as e:
                try:
                    send({"error": str(e)})
                except ConnectionError:
                    pass
            except ConnectionError:
                pass
            finally:
                service.answering.discard(self)

    return Handler


def main(port: int = 8000, data: Path = ROOT / "data", supervised: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    try:  # 先占住連接埠，已經有一個在執行時就不會去動資料庫
        server = Server(("127.0.0.1", port), BaseHTTPRequestHandler)
    except OSError as e:
        print(f"無法使用連接埠 {port}，股伴可能已經在執行：http://127.0.0.1:{port}（{e}）", flush=True)
        sys.exit(ALREADY_RUNNING)
    service = Service(Store(data / "assistant.db", old=data / "market.db"), supervised)
    server.RequestHandlerClass = make_handler(service)
    threading.Thread(target=service.run_forever, daemon=True).start()
    threading.Thread(target=llm.start, daemon=True).start()
    print(f"股伴已啟動：http://127.0.0.1:{port}（關掉這個視窗就會停止）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
