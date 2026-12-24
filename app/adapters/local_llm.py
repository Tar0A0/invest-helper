"""本機 Ollama 客戶端：只連本機位址、只用已下載到本機的模型，分析內容不會離開這台電腦。"""

from __future__ import annotations

import json
import os
import re
from http.client import HTTPException
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

DEFAULT_MODEL = "qwen3.5:9b"
DEFAULT_URL = "http://127.0.0.1:11434"
MODEL_ENV_VAR = "LOCAL_LLM_MODEL"
URL_ENV_VAR = "LOCAL_LLM_URL"
DEFAULT_DOTENV_PATH = Path(__file__).resolve().parents[2] / ".env"
CONTEXT_TOKENS = 8192
_MODEL_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}")


class LocalLLMUnavailableError(RuntimeError):
    """Ollama 沒有啟動，或模型還沒下載。"""


class LocalLLMError(RuntimeError):
    """本機模型執行失敗。"""


def _load_dotenv_file(dotenv_path: Path) -> dict[str, str]:
    if not dotenv_path.is_file():
        return {}
    parsed: dict[str, str] = {}
    for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip().removeprefix("export ").strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = (part.strip() for part in line.split("=", 1))
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


def validate_url(url: str) -> str:
    """只接受本機位址，避免持股與提問被送到別台機器。"""
    parts = urlsplit(url.strip())
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1") or parts.path not in ("", "/"):
        raise ValueError(f"{URL_ENV_VAR} 只能是本機位址，例如 {DEFAULT_URL}")
    return f"http://{parts.netloc}"


def validate_model(model: str) -> str:
    if not _MODEL_PATTERN.fullmatch(model):
        raise ValueError(f"{MODEL_ENV_VAR} 格式不正確，例如 {DEFAULT_MODEL}")
    return model if ":" in model else f"{model}:latest"


class LocalLLMClient:
    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
        timeout_sec: float = 240.0,
        dotenv_path: str | Path = DEFAULT_DOTENV_PATH,
    ) -> None:
        self._static_env = env
        self._dotenv_path = Path(dotenv_path)
        # 不走系統代理，否則內容可能先被送出這台電腦
        self._opener = opener or build_opener(ProxyHandler({})).open
        self.timeout_sec = timeout_sec  # 第一次呼叫要先把模型載入記憶體
        self.model, self.base_url = DEFAULT_MODEL, DEFAULT_URL

    def _refresh_from_env(self) -> None:
        env = self._static_env
        if env is None:
            env = {**_load_dotenv_file(self._dotenv_path), **{k: v for k, v in os.environ.items() if v}}
        self.model = validate_model((env.get(MODEL_ENV_VAR) or "").strip() or DEFAULT_MODEL)
        self.base_url = validate_url(env.get(URL_ENV_VAR) or DEFAULT_URL)

    def _request(self, path: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
        req = Request(
            self.base_url + path,
            data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with self._opener(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        if not isinstance(data, dict):
            raise ValueError("回應不是 JSON 物件")
        return data

    def get_status(self) -> dict[str, Any]:
        """回傳 configured（可立即使用）與不能用的原因 reason／message。"""
        try:
            self._refresh_from_env()
        except ValueError as exc:
            return self._status("bad_setting", str(exc))
        try:
            models = self._request("/api/tags", None, 3.0).get("models") or []
        except (OSError, ValueError, HTTPException):
            return self._status("not_running", f"連不到 Ollama（{self.base_url}）：請確認已安裝並開啟")
        entry = next((m for m in models if m.get("name") == self.model), None)
        if entry is None:
            return self._status("model_missing", f"尚未下載模型：請在終端機執行 ollama pull {self.model}")
        if entry.get("remote_host") or entry.get("remote_model"):
            return self._status("bad_setting", f"{self.model} 是 Ollama 雲端模型，請在 {MODEL_ENV_VAR} 改用本機模型")
        return self._status("", "")

    def _status(self, reason: str, message: str) -> dict[str, Any]:
        return {"configured": not reason, "model": self.model, "reason": reason, "message": message}

    def ensure_ready(self) -> None:
        status = self.get_status()
        if not status["configured"]:
            raise LocalLLMUnavailableError(status["message"])

    def generate_text(
        self,
        system_instruction: str,
        user_prompt: str,
        *,
        expect_json: bool = False,
        temperature: float = 0.35,
        max_output_tokens: int = 1500,
    ) -> str:
        self.ensure_ready()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "think": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_output_tokens,
                "num_ctx": CONTEXT_TOKENS,
            },
        }
        if expect_json:
            payload["format"] = "json"
        try:
            data = self._request("/api/chat", payload, self.timeout_sec)
        except HTTPError as exc:
            try:
                detail = str(json.loads(exc.read(4096)).get("error") or "")
            except (ValueError, AttributeError, OSError):
                detail = ""
            raise LocalLLMError(f"本機模型執行失敗（HTTP {exc.code}）{detail[:180]}") from None
        except TimeoutError:
            raise LocalLLMError("本機模型回應逾時，可在 .env 改用較小的模型") from None
        except (OSError, ValueError, HTTPException) as exc:
            raise LocalLLMError(f"與本機模型的連線中斷（{str(exc)[:160]}）") from None

        text = str((data.get("message") or {}).get("content") or "")
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        if not text:
            raise LocalLLMError("本機模型沒有回傳內容，請再試一次")
        if data.get("done_reason") == "length":
            raise LocalLLMError("本機模型的回答過長被截斷，請再試一次")
        return text
