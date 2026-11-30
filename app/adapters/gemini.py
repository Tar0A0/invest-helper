"""Google Gemini API 零依賴客戶端：僅透過環境變數讀取金鑰，並以 HTTP Header 安全傳遞。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote as url_quote
from urllib.request import Request, urlopen

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_ENV_VAR = "GEMINI_API_KEY"
GEMINI_MODEL_ENV_VAR = "GEMINI_MODEL"
DEFAULT_DOTENV_PATH = Path(__file__).resolve().parents[2] / ".env"
_MODEL_PATTERN = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
_GOOGLE_KEY_PATTERN = re.compile(r"AIza[0-9A-Za-z_-]{10,}")


def _load_dotenv_file(dotenv_path: Path = DEFAULT_DOTENV_PATH) -> dict[str, str]:
    """從專案根目錄 .env 讀取鍵值對（純標準庫解析，僅在環境變數未設時作備援）。"""
    if not dotenv_path.is_file():
        return {}
    parsed: dict[str, str] = {}
    for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


class GeminiNotConfiguredError(RuntimeError):
    """尚未設定 GEMINI_API_KEY 環境變數。"""


class GeminiAPIError(RuntimeError):
    """呼叫 Gemini 上游 API 發生錯誤（訊息已強制遮罩敏感金鑰）。"""


def redact_api_key(text: str, api_key: str = "") -> str:
    """遮罩文字中任何 API 金鑰（含 URL 編碼版本與常見 Google API Key 格式）。"""
    out = str(text)
    if api_key:
        out = out.replace(api_key, "[REDACTED]")
        encoded = url_quote(api_key, safe="")
        if encoded and encoded != api_key:
            out = out.replace(encoded, "[REDACTED]")
    out = _GOOGLE_KEY_PATTERN.sub("[REDACTED]", out)
    return out


def validate_gemini_model(model: str) -> str:
    """驗證 Gemini 模型名稱格式以防止 URL 路徑注入。"""
    clean = (model or "").strip()
    if not clean:
        return DEFAULT_GEMINI_MODEL
    if not _MODEL_PATTERN.fullmatch(clean):
        raise ValueError(f"GEMINI_MODEL 格式不正確（僅允許英數與 ._- 且最多 64 字）：{clean!r}")
    return clean


class GeminiClient:
    """純 Python 標準函式庫實作之 Gemini generateContent 客戶端。"""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
        timeout_sec: float = 25.0,
        dotenv_path: str | Path | None = None,
    ) -> None:
        self._static_env = env
        self._dotenv_path = Path(dotenv_path) if dotenv_path is not None else DEFAULT_DOTENV_PATH
        self._opener = opener or urlopen
        self.timeout_sec = float(timeout_sec)
        self._refresh_from_env()

    def _refresh_from_env(self) -> None:
        if self._static_env is not None:
            source_env: Mapping[str, str] = self._static_env
        else:
            dotenv_vals = _load_dotenv_file(self._dotenv_path)
            merged = dict(dotenv_vals)
            # 系統環境變數優先於 .env（若系統環境變數為空字串不覆寫有效 .env 值）
            for k, v in os.environ.items():
                if v:
                    merged[k] = v
            source_env = merged
        self._api_key = str(source_env.get(GEMINI_ENV_VAR, "") or "").strip()
        raw_model = str(source_env.get(GEMINI_MODEL_ENV_VAR, "") or "").strip()
        self.model = validate_gemini_model(raw_model) if raw_model else DEFAULT_GEMINI_MODEL

    def __repr__(self) -> str:
        return f"GeminiClient(configured={self.is_configured()}, model={self.model!r})"

    def is_configured(self) -> bool:
        """回傳是否已透過環境變數設定 GEMINI_API_KEY。"""
        self._refresh_from_env()
        return bool(self._api_key)

    def get_status(self) -> dict[str, Any]:
        """回傳可安全暴露給前端與健康檢查的狀態摘要（絕不含金鑰）。"""
        self._refresh_from_env()
        return {
            "configured": bool(self._api_key),
            "model": self.model,
            "env_var": GEMINI_ENV_VAR,
        }

    def generate_text(
        self,
        system_instruction: str,
        user_prompt: str,
        *,
        expect_json: bool = False,
        temperature: float = 0.35,
        max_output_tokens: int = 4096,
    ) -> str:
        """呼叫 Gemini v1beta generateContent 並回傳純文字結果。"""
        if not self.is_configured():
            raise GeminiNotConfiguredError("尚未設定 GEMINI_API_KEY 環境變數，請於終端設定後重啟伺服器")

        model = validate_gemini_model(self.model)
        url = f"{GEMINI_API_BASE}/{model}:generateContent"

        generation_config: dict[str, Any] = {
            "temperature": float(temperature),
            "maxOutputTokens": int(max_output_tokens),
        }
        if expect_json:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": str(user_prompt)}],
                }
            ],
            "generationConfig": generation_config,
        }
        if system_instruction and system_instruction.strip():
            payload["system_instruction"] = {
                "parts": [{"text": str(system_instruction)}],
            }

        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        # 嚴格透過 HTTP Header 傳遞金鑰，絕不放進 URL query string
        req = Request(
            url,
            data=body_bytes,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
                "x-goog-api-key": self._api_key,
                "User-Agent": "StockMate/1.0",
            },
            method="POST",
        )

        try:
            with self._opener(req, timeout=self.timeout_sec) as resp:
                raw_resp = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            detail = ""
            try:
                err_body = exc.read(4096).decode("utf-8", errors="replace")
                parsed_err = json.loads(err_body)
                if isinstance(parsed_err, dict) and isinstance(parsed_err.get("error"), dict):
                    detail = str(parsed_err["error"].get("message") or "")
                else:
                    detail = err_body[:200]
            except Exception:  # noqa: BLE001
                detail = str(exc.reason or "")
            safe_detail = redact_api_key(detail, self._api_key).strip()
            code = int(getattr(exc, "code", 0) or 0)
            if code in (401, 403):
                msg = "Gemini API 金鑰無效或權限不足，請檢查系統環境變數 GEMINI_API_KEY"
            elif code == 404:
                msg = f"找不到指定的 Gemini 模型（{model}），請檢查 GEMINI_MODEL 環境變數"
            elif code == 429:
                msg = "Gemini API 請求次數已達上限（限流中），請稍候片刻再試"
            elif 500 <= code <= 599:
                msg = "Gemini 服務暫時忙碌，請稍後再試"
            else:
                msg = f"Gemini 服務回傳異常（HTTP {code}）"
            if safe_detail:
                msg = f"{msg}：{safe_detail[:180]}"
            raise GeminiAPIError(redact_api_key(msg, self._api_key)) from None
        except (URLError, TimeoutError, OSError) as exc:
            safe_reason = redact_api_key(str(getattr(exc, "reason", exc)), self._api_key)
            raise GeminiAPIError(f"無法連線至 Gemini 服務，請確認網路連線後再試（{safe_reason[:160]}）") from None
        except Exception as exc:  # noqa: BLE001
            safe_exc = redact_api_key(f"{type(exc).__name__}: {exc}", self._api_key)
            raise GeminiAPIError(f"Gemini 分析發生未預期錯誤（{safe_exc[:160]}）") from None

        try:
            data = json.loads(raw_resp)
        except json.JSONDecodeError:
            raise GeminiAPIError("Gemini 回傳非預期格式，請稍後再試") from None

        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list) or not candidates:
            raise GeminiAPIError("Gemini 未回傳有效分析結果，請稍後再試或調整提問內容")

        first = candidates[0] if isinstance(candidates[0], dict) else {}
        content = first.get("content") if isinstance(first.get("content"), dict) else {}
        parts = content.get("parts") if isinstance(content.get("parts"), list) else []
        text_chunks: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("thought") is True:
                continue
            chunk = part.get("text")
            if isinstance(chunk, str) and chunk:
                text_chunks.append(chunk)

        combined = "".join(text_chunks).strip()
        if not combined:
            raise GeminiAPIError("Gemini 回傳內容為空，請稍後再試")
        return redact_api_key(combined, self._api_key)
