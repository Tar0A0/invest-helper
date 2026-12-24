"""本機模型客戶端與 AI 端點測試（以假 opener 取代 Ollama，全部離線）。"""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from http.client import BadStatusLine, IncompleteRead
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

from app.adapters.local_llm import DEFAULT_MODEL, LocalLLMClient, LocalLLMError, LocalLLMUnavailableError
from tests.fakes import FakeRealtime, FakeYahoo, taipei
from app.web import create_server


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._in = io.BytesIO(raw_request)
        self._out = io.BytesIO()

    def makefile(self, mode: str, *_args: object, **_kwargs: object) -> io.BytesIO:
        return self._in if "r" in mode else self._out

    def sendall(self, data: bytes) -> None:
        self._out.write(data)

    def close(self) -> None:
        return

    def get_response_bytes(self) -> bytes:
        return self._out.getvalue()


def _dispatch_http(
    server: object,
    method: str,
    path: str,
    body: dict | None = None,
) -> tuple[int, dict[str, str], dict]:
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    header_lines = [
        f"{method} {path} HTTP/1.1",
        f"Host: 127.0.0.1:{server.server_address[1]}",  # type: ignore[attr-defined]
        "Connection: close",
    ]
    if body is not None:
        header_lines.append("Content-Type: application/json")
        header_lines.append(f"Content-Length: {len(payload)}")
    raw_req = ("\r\n".join(header_lines) + "\r\n\r\n").encode("utf-8") + payload
    sock = _FakeSocket(raw_req)
    server.RequestHandlerClass(sock, ("127.0.0.1", 12345), server)  # type: ignore[attr-defined]
    raw_resp = sock.get_response_bytes()
    head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
    lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_code = int(lines[0].split(" ", 2)[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, (json.loads(body_bytes.decode("utf-8")) if body_bytes else {})


def _chat(text: str, done_reason: str = "stop") -> io.BytesIO:
    return io.BytesIO(json.dumps({"message": {"content": text}, "done_reason": done_reason}).encode("utf-8"))


def _ollama(chat, models=({"name": DEFAULT_MODEL},)):
    """假的 Ollama：/api/tags 回已下載模型，/api/chat 交給 chat(req)。"""

    def opener(req, timeout=None):  # noqa: ARG001
        if req.full_url.endswith("/api/tags"):
            return io.BytesIO(json.dumps({"models": list(models)}).encode("utf-8"))
        return chat(req)

    return opener


def _refused(req, timeout=None):  # noqa: ARG001
    raise URLError(ConnectionRefusedError("refused"))


class LocalLLMClientTest(unittest.TestCase):
    def test_request_goes_to_loopback_and_strips_thinking(self) -> None:
        sent: list = []

        def chat(req):
            sent.append(req)
            return _chat('<think>內部推理</think>{"ok": true}')

        client = LocalLLMClient(env={}, opener=_ollama(chat))
        self.assertEqual(client.generate_text("sys", "user", expect_json=True), '{"ok": true}')
        self.assertEqual(sent[0].full_url, "http://127.0.0.1:11434/api/chat")
        body = json.loads(sent[0].data)
        self.assertEqual((body["model"], body["format"], body["stream"], body["think"]), (DEFAULT_MODEL, "json", False, False))

    def test_status_explains_why_ai_is_unavailable(self) -> None:
        def status(env, opener):
            return LocalLLMClient(env=env, opener=opener).get_status()

        self.assertEqual(status({}, _refused)["reason"], "not_running")
        missing = status({"LOCAL_LLM_MODEL": "other"}, _ollama(_chat))
        self.assertEqual((missing["reason"], missing["model"]), ("model_missing", "other:latest"))
        self.assertIn("ollama pull other:latest", missing["message"])
        with self.assertRaises(LocalLLMUnavailableError):
            LocalLLMClient(env={}, opener=_refused).generate_text("sys", "hi")

    def test_nothing_may_leave_this_computer(self) -> None:
        def must_not_connect(req, timeout=None):  # noqa: ARG001
            self.fail(f"不應連線到 {req.full_url}")

        for url in ("http://example.com", "https://127.0.0.1", "http://127.0.0.1@evil.com", "http://192.168.1.5:11434", "http://localhost/x"):
            with self.subTest(url=url):
                client = LocalLLMClient(env={"LOCAL_LLM_URL": url}, opener=must_not_connect)
                self.assertEqual(client.get_status()["reason"], "bad_setting")
        cloud = {"name": "big:cloud", "remote_host": "https://ollama.com:443"}
        client = LocalLLMClient(env={"LOCAL_LLM_MODEL": "big:cloud"}, opener=_ollama(_chat, [cloud]))
        with self.assertRaises(LocalLLMUnavailableError):
            client.generate_text("sys", "hi")

    def test_non_ollama_service_or_bad_port_is_reported_not_raised(self) -> None:
        self.assertEqual(LocalLLMClient(env={"LOCAL_LLM_URL": "http://127.0.0.1:abc"}).get_status()["reason"], "not_running")

        def garbage(req, timeout=None):  # noqa: ARG001
            raise BadStatusLine("hello")

        self.assertEqual(LocalLLMClient(env={}, opener=garbage).get_status()["reason"], "not_running")

    def test_failures_become_readable_errors(self) -> None:
        def http_500(req):
            raise HTTPError(req.full_url, 500, "x", {}, io.BytesIO(b'{"error": "out of memory"}'))

        def timed_out(req):  # noqa: ARG001
            raise TimeoutError("timed out")

        def cut_off(req):  # noqa: ARG001
            raise IncompleteRead(b"{")

        for chat, text in (
            (cut_off, "連線中斷"),
            (http_500, "out of memory"),
            (timed_out, "逾時"),
            (lambda req: _chat(""), "沒有回傳內容"),
            (lambda req: _chat("講到一半", "length"), "截斷"),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(LocalLLMError, text):
                LocalLLMClient(env={}, opener=_ollama(chat)).generate_text("sys", "hi")

    def test_dotenv_is_reread_and_os_env_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dotenv = Path(tmp) / ".env"
            dotenv.write_text('# 註解\nexport LOCAL_LLM_MODEL="a:1b"\nGEMINI_API_KEY=unused\n', encoding="utf-8")
            client = LocalLLMClient(dotenv_path=dotenv, opener=_refused)
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(client.get_status()["model"], "a:1b")
                dotenv.write_text("LOCAL_LLM_MODEL=b:2b\n", encoding="utf-8")
                self.assertEqual(client.get_status()["model"], "b:2b")
            with mock.patch.dict(os.environ, {"LOCAL_LLM_MODEL": "c:3b"}, clear=True):
                self.assertEqual(client.get_status()["model"], "c:3b")


class AiHttpEndpointsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "ai_http.db"

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_unconfigured_endpoints_return_503_and_health_reports_ai_status(self) -> None:
        server = create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            yahoo_adapter=FakeYahoo(),
            realtime_adapter=FakeRealtime(),
            clock=lambda: taipei(10),
            llm_client=LocalLLMClient(env={}, opener=_refused),
        )
        try:
            st, _, ai_status = _dispatch_http(server, "GET", "/api/ai/status")
            self.assertEqual(st, 200)
            self.assertFalse(ai_status["configured"])
            self.assertEqual((ai_status["reason"], ai_status["model"]), ("not_running", DEFAULT_MODEL))

            st_h, _, health = _dispatch_http(server, "GET", "/api/health")
            self.assertEqual(st_h, 200)
            self.assertEqual(health["ai"], ai_status)

            st_a, _, body_a = _dispatch_http(server, "POST", "/api/ai/stock-analysis", {"symbol": "2330.TW"})
            self.assertEqual(st_a, 503)
            self.assertFalse(body_a["configured"])
            self.assertIn("Ollama", body_a["error"])

            st_b, _, body_b = _dispatch_http(server, "POST", "/api/ai/daily-brief", {})
            self.assertEqual(st_b, 503)
            self.assertFalse(body_b["configured"])

            st_q, _, body_q = _dispatch_http(
                server, "POST", "/api/ai/stock-qa", {"symbol": "2330.TW", "question": "現在適合買嗎？"}
            )
            self.assertEqual(st_q, 503)
            self.assertFalse(body_q["configured"])
        finally:
            server.server_close()

    def test_configured_endpoints_caching_validation_and_error_codes(self) -> None:
        call_count = {"n": 0}
        mode = {"behavior": "ok"}

        def fake_chat(req):
            call_count["n"] += 1
            if mode["behavior"] == "upstream_502":
                raise HTTPError(req.full_url, 500, "x", {}, io.BytesIO(b'{"error": "model crashed"}'))
            req_body = json.loads(req.data)
            expect_json = req_body.get("format") == "json"
            system_txt, user_txt = (m["content"] for m in req_body["messages"])
            if expect_json and "key_levels" in system_txt:
                payload = {
                    "summary": "目前均線結構穩健，量價配合溫和。",
                    "trend_outlook": "短中期偏多震盪，留意月線支撐。",
                    "key_levels": {"bullish_watch": "站穩前高壓力區", "bearish_watch": "跌破近 20 日支撐價"},
                    "action_plan": "建議分批小額佈局並嚴設停損。",
                    "risk_warning": "大盤波動放大時留意回檔風險。",
                }
                return _chat(json.dumps(payload, ensure_ascii=False))
            if expect_json:
                payload = {
                    "headline": "盤勢溫和整理，強弱分化明顯",
                    "market_mood": "整體中性偏多，操作宜守紀律。",
                    "focus_points": ["觀察權值股量能", "守住月線支撐", "嚴控單標 20% 上限"],
                    "caution": "避免追高乖離過大標的。",
                }
                return _chat(json.dumps(payload, ensure_ascii=False))
            return _chat(f"**重點** 依系統量化數據白話整理如下：{user_txt[:20]}")

        server = create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            yahoo_adapter=FakeYahoo(),
            realtime_adapter=FakeRealtime(),
            clock=lambda: taipei(10),
            llm_client=LocalLLMClient(env={}, opener=_ollama(fake_chat)),
        )
        server.app_service.refresh_market()  # type: ignore[attr-defined]
        try:
            # 1. GET /api/ai/status
            st, _, st_data = _dispatch_http(server, "GET", "/api/ai/status")
            self.assertEqual(st, 200)
            self.assertTrue(st_data["configured"])

            # 2. POST /api/ai/stock-analysis -> 快取命中與 force_refresh
            st1, _, res1 = _dispatch_http(server, "POST", "/api/ai/stock-analysis", {"symbol": "2330.TW"})
            self.assertEqual(st1, 200)
            self.assertFalse(res1["cached"])
            self.assertEqual(res1["symbol"], "2330.TW")
            self.assertIn("bullish_watch", res1["analysis"]["key_levels"])
            self.assertIn("bearish_watch", res1["analysis"]["key_levels"])
            self.assertTrue(bool(res1["disclaimer"]))
            self.assertEqual(call_count["n"], 1)

            st2, _, res2 = _dispatch_http(server, "POST", "/api/ai/stock-analysis", {"symbol": "2330.TW"})
            self.assertEqual(st2, 200)
            self.assertTrue(res2["cached"])
            self.assertEqual(call_count["n"], 1)

            st3, _, res3 = _dispatch_http(
                server, "POST", "/api/ai/stock-analysis", {"symbol": "2330.TW", "force_refresh": True}
            )
            self.assertEqual(st3, 200)
            self.assertFalse(res3["cached"])
            self.assertEqual(call_count["n"], 2)

            # 找不到標的 -> 404；缺 symbol -> 400
            st_404, _, _ = _dispatch_http(server, "POST", "/api/ai/stock-analysis", {"symbol": "NOTFOUND.TW"})
            self.assertEqual(st_404, 404)
            st_400, _, _ = _dispatch_http(server, "POST", "/api/ai/stock-analysis", {"symbol": "  "})
            self.assertEqual(st_400, 400)

            # 3. POST /api/ai/daily-brief -> 快取命中與 force_refresh
            st_b1, _, b1 = _dispatch_http(server, "POST", "/api/ai/daily-brief", {})
            self.assertEqual(st_b1, 200)
            self.assertFalse(b1["cached"])
            self.assertEqual(len(b1["brief"]["focus_points"]), 3)
            self.assertTrue(bool(b1["disclaimer"]))
            self.assertEqual(call_count["n"], 3)

            st_b2, _, b2 = _dispatch_http(server, "POST", "/api/ai/daily-brief", {})
            self.assertEqual(st_b2, 200)
            self.assertTrue(b2["cached"])
            self.assertEqual(call_count["n"], 3)

            st_b3, _, b3 = _dispatch_http(server, "POST", "/api/ai/daily-brief", {"force_refresh": True})
            self.assertEqual(st_b3, 200)
            self.assertFalse(b3["cached"])
            self.assertEqual(call_count["n"], 4)

            # 4. POST /api/ai/stock-qa -> 正常回答 + 邊界 400 / 404
            st_q1, _, q1 = _dispatch_http(
                server, "POST", "/api/ai/stock-qa", {"symbol": "2330.TW", "question": "跌破哪裡要停損？"}
            )
            self.assertEqual(st_q1, 200)
            self.assertEqual(q1["symbol"], "2330.TW")
            self.assertTrue(q1["answer"].startswith("重點 "))
            self.assertTrue(bool(q1["disclaimer"]))

            st_q_empty, _, _ = _dispatch_http(
                server, "POST", "/api/ai/stock-qa", {"symbol": "2330.TW", "question": "   "}
            )
            self.assertEqual(st_q_empty, 400)

            st_q_long, _, _ = _dispatch_http(
                server, "POST", "/api/ai/stock-qa", {"symbol": "2330.TW", "question": "問" * 401}
            )
            self.assertEqual(st_q_long, 400)

            st_q_404, _, _ = _dispatch_http(
                server, "POST", "/api/ai/stock-qa", {"symbol": "NOPE.TW", "question": "可以買嗎？"}
            )
            self.assertEqual(st_q_404, 404)

            # 5. 本機模型執行失敗 -> 502
            mode["behavior"] = "upstream_502"
            st_502, _, err_502 = _dispatch_http(
                server, "POST", "/api/ai/stock-qa", {"symbol": "2330.TW", "question": "現在貴嗎？"}
            )
            self.assertEqual(st_502, 502)
            self.assertIn("model crashed", err_502["error"])
        finally:
            server.server_close()

    def test_ai_call_does_not_hold_service_db_lock(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def slow_chat(req):  # noqa: ARG001
            entered.set()
            release.wait(timeout=5)
            return _chat("白話回答完成")

        server = create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            yahoo_adapter=FakeYahoo(),
            realtime_adapter=FakeRealtime(),
            clock=lambda: taipei(10),
            llm_client=LocalLLMClient(env={}, opener=_ollama(slow_chat)),
        )
        try:
            service = server.app_service  # type: ignore[attr-defined]
            service.refresh_market()
            holder: dict[str, object] = {}
            t = threading.Thread(
                target=lambda: holder.setdefault("res", service.ai_stock_qa("2330.TW", "這檔趨勢如何？"))
            )
            t.start()
            self.assertTrue(entered.wait(timeout=3))

            # AI 呼叫進行中時，get_overview 與 get_health 不應被 self._lock 阻塞
            ov = service.get_overview()
            self.assertEqual(len(ov["stocks"]), 5)
            health = service.get_health()
            self.assertTrue(health["ai"]["configured"])

            release.set()
            t.join(timeout=5)
            self.assertIn("res", holder)
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
