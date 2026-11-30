"""Google Gemini AI 整合與安全性單元測試（全離線假 opener，驗證 Header 傳金鑰、遮罩、快取與全部 AI 端點）。"""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

from app.adapters.gemini import (
    DEFAULT_GEMINI_MODEL,
    GeminiAPIError,
    GeminiClient,
    GeminiNotConfiguredError,
    redact_api_key,
    validate_gemini_model,
)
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
        "Host: 127.0.0.1",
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


def _make_gemini_response(text: str, *, include_thought: bool = False) -> bytes:
    parts: list[dict] = []
    if include_thought:
        parts.append({"thought": True, "text": "internal reasoning should be skipped"})
    parts.append({"text": text})
    return json.dumps({"candidates": [{"content": {"parts": parts}}]}, ensure_ascii=False).encode("utf-8")


class GeminiClientSecurityTest(unittest.TestCase):
    def test_header_auth_never_puts_key_in_url_and_skips_thought_parts(self) -> None:
        secret = "AIzaSyTestSecretKey_1234567890"
        captured: list[object] = []

        def fake_opener(req: object, timeout: float = 25.0) -> io.BytesIO:  # noqa: ARG001
            captured.append(req)
            return io.BytesIO(_make_gemini_response('{"ok": true}', include_thought=True))

        client = GeminiClient(
            env={"GEMINI_API_KEY": secret, "GEMINI_MODEL": "gemini-2.5-pro"},
            opener=fake_opener,
        )
        self.assertTrue(client.is_configured())
        status = client.get_status()
        self.assertEqual(status, {"configured": True, "model": "gemini-2.5-pro", "env_var": "GEMINI_API_KEY"})
        self.assertNotIn(secret, json.dumps(status))
        self.assertNotIn(secret, repr(client))

        text = client.generate_text("sys prompt", "user prompt", expect_json=True)
        self.assertEqual(text, '{"ok": true}')
        self.assertEqual(len(captured), 1)
        req = captured[0]
        # 嚴格驗證：金鑰只在 x-goog-api-key 標頭，絕不在 URL 或 query string
        self.assertNotIn(secret, req.full_url)  # type: ignore[attr-defined]
        self.assertNotIn("?", req.full_url)  # type: ignore[attr-defined]
        self.assertTrue(req.full_url.endswith("/v1beta/models/gemini-2.5-pro:generateContent"))  # type: ignore[attr-defined]
        self.assertEqual(req.get_header("X-goog-api-key"), secret)  # type: ignore[attr-defined]

    def test_model_validation_prevents_path_injection(self) -> None:
        self.assertEqual(validate_gemini_model(""), DEFAULT_GEMINI_MODEL)
        self.assertEqual(validate_gemini_model("gemini-2.5-flash"), "gemini-2.5-flash")
        for bad in ("../other", "gemini/evil", "gemini?key=abc", "gemini model", "a" * 65):
            with self.assertRaises(ValueError):
                validate_gemini_model(bad)
            with self.assertRaises(ValueError):
                GeminiClient(env={"GEMINI_API_KEY": "k", "GEMINI_MODEL": bad})

    def test_unconfigured_raises_and_error_messages_redact_api_key(self) -> None:
        unconf = GeminiClient(env={})
        self.assertFalse(unconf.is_configured())
        with self.assertRaises(GeminiNotConfiguredError):
            unconf.generate_text("sys", "hi")

        secret = "AIzaSyLeakTestSecret_987654321"

        def error_opener(req: object, timeout: float = 25.0) -> io.BytesIO:  # noqa: ARG001
            err_payload = json.dumps({"error": {"message": f"Rate limit exceeded for key {secret}"}}).encode("utf-8")
            raise HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(err_payload))  # type: ignore[attr-defined]

        client = GeminiClient(env={"GEMINI_API_KEY": secret}, opener=error_opener)
        with self.assertRaises(GeminiAPIError) as ctx:
            client.generate_text("sys", "hi")
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

        def net_error_opener(req: object, timeout: float = 25.0) -> io.BytesIO:  # noqa: ARG001
            raise URLError(f"failed with {secret}")

        client_net = GeminiClient(env={"GEMINI_API_KEY": secret}, opener=net_error_opener)
        with self.assertRaises(GeminiAPIError) as ctx_net:
            client_net.generate_text("sys", "hi")
        self.assertNotIn(secret, str(ctx_net.exception))
        self.assertEqual(redact_api_key(f"oops {secret}", secret), "oops [REDACTED]")

    def test_dotenv_fallback_loading_and_env_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dotenv = Path(tmp) / ".env"
            dotenv.write_text(
                '# comment\nGEMINI_API_KEY="AIzaSyFromDotenv_123456"\nGEMINI_MODEL=gemini-4-neon\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                c1 = GeminiClient(dotenv_path=dotenv)
                self.assertTrue(c1.is_configured())
                self.assertEqual(c1.model, "gemini-4-neon")
                self.assertEqual(c1._api_key, "AIzaSyFromDotenv_123456")

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFromOsEnv_999999"}, clear=True):
                c2 = GeminiClient(dotenv_path=dotenv)
                self.assertEqual(c2._api_key, "AIzaSyFromOsEnv_999999")
                self.assertEqual(c2.model, "gemini-4-neon")


class GeminiHttpEndpointsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "gemini_http.db"

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_unconfigured_endpoints_return_503_and_health_reports_ai_status(self) -> None:
        server = create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            adapter_seed=12,
            default_source="mock",
            gemini_client=GeminiClient(env={}),
        )
        try:
            st, _, ai_status = _dispatch_http(server, "GET", "/api/ai/status")
            self.assertEqual(st, 200)
            self.assertEqual(ai_status, {"configured": False, "model": DEFAULT_GEMINI_MODEL, "env_var": "GEMINI_API_KEY"})

            st_h, _, health = _dispatch_http(server, "GET", "/api/health")
            self.assertEqual(st_h, 200)
            self.assertEqual(health["ai"], ai_status)

            st_a, _, body_a = _dispatch_http(server, "POST", "/api/ai/stock-analysis", {"symbol": "2330.TW"})
            self.assertEqual(st_a, 503)
            self.assertFalse(body_a["configured"])
            self.assertIn("GEMINI_API_KEY", body_a["error"])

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
        secret = "AIzaSyEndpointSecret_abcdef1234"
        call_count = {"n": 0}
        mode = {"behavior": "ok"}

        def fake_opener(req: object, timeout: float = 25.0) -> io.BytesIO:  # noqa: ARG001
            call_count["n"] += 1
            if mode["behavior"] == "upstream_502":
                err_body = json.dumps({"error": {"message": f"upstream fail {secret}"}}).encode("utf-8")
                raise HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(err_body))  # type: ignore[attr-defined]
            req_body = json.loads(req.data.decode("utf-8"))  # type: ignore[attr-defined]
            expect_json = req_body.get("generationConfig", {}).get("responseMimeType") == "application/json"
            user_txt = req_body["contents"][0]["parts"][0]["text"]
            if expect_json and "key_levels" in req_body.get("system_instruction", {}).get("parts", [{}])[0].get("text", ""):
                payload = {
                    "summary": "目前均線結構穩健，量價配合溫和。",
                    "trend_outlook": "短中期偏多震盪，留意月線支撐。",
                    "key_levels": {"bullish_watch": "站穩前高壓力區", "bearish_watch": "跌破近 20 日支撐價"},
                    "action_plan": "建議分批小額佈局並嚴設停損。",
                    "risk_warning": "大盤波動放大時留意回檔風險。",
                }
                return io.BytesIO(_make_gemini_response(json.dumps(payload, ensure_ascii=False)))
            if expect_json:
                payload = {
                    "headline": "盤勢溫和整理，強弱分化明顯",
                    "market_mood": "整體中性偏多，操作宜守紀律。",
                    "focus_points": ["觀察權值股量能", "守住月線支撐", "嚴控單標 20% 上限"],
                    "caution": "避免追高乖離過大標的。",
                }
                return io.BytesIO(_make_gemini_response(json.dumps(payload, ensure_ascii=False)))
            return io.BytesIO(_make_gemini_response(f"針對您的問題，依系統量化數據白話整理如下（字數精簡）：{user_txt[:20]}"))

        server = create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            adapter_seed=15,
            default_source="mock",
            gemini_client=GeminiClient(env={"GEMINI_API_KEY": secret}, opener=fake_opener),
        )
        try:
            # 1. GET /api/ai/status
            st, _, st_data = _dispatch_http(server, "GET", "/api/ai/status")
            self.assertEqual(st, 200)
            self.assertTrue(st_data["configured"])
            self.assertNotIn(secret, json.dumps(st_data))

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
            self.assertTrue(bool(q1["answer"]))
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

            # 5. 上游 Gemini 限流／異常 -> 502 且絕不洩漏金鑰
            mode["behavior"] = "upstream_502"
            st_502, _, err_502 = _dispatch_http(
                server, "POST", "/api/ai/stock-qa", {"symbol": "2330.TW", "question": "現在貴嗎？"}
            )
            self.assertEqual(st_502, 502)
            self.assertNotIn(secret, json.dumps(err_502, ensure_ascii=False))
        finally:
            server.server_close()

    def test_gemini_call_does_not_hold_service_db_lock(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def slow_opener(req: object, timeout: float = 25.0) -> io.BytesIO:  # noqa: ARG001
            entered.set()
            release.wait(timeout=5)
            return io.BytesIO(_make_gemini_response("白話回答完成"))

        server = create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            adapter_seed=19,
            default_source="mock",
            gemini_client=GeminiClient(env={"GEMINI_API_KEY": "AIzaSySlowLockTest_123456"}, opener=slow_opener),
        )
        try:
            service = server.app_service  # type: ignore[attr-defined]
            holder: dict[str, object] = {}
            t = threading.Thread(
                target=lambda: holder.setdefault("res", service.ai_stock_qa("2330.TW", "這檔趨勢如何？"))
            )
            t.start()
            self.assertTrue(entered.wait(timeout=3))

            # Gemini 呼叫進行中時，get_overview 與 get_health 不應被 self._lock 阻塞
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
