"""本機 Ollama：只連本機位址、只用已下載的模型，問答內容不會離開這台電腦。"""

from __future__ import annotations

import json
import os
import re
from http.client import HTTPException
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

DEFAULTS = {"LOCAL_LLM_MODEL": "qwen3.5:9b", "LOCAL_LLM_URL": "http://127.0.0.1:11434"}
DOTENV = Path(__file__).resolve().parents[1] / ".env"
LABELS = {"enter": "可以考慮買", "wait": "先等等", "avoid": "先不要買"}
_open = build_opener(ProxyHandler({})).open  # 不走系統代理，否則內容可能先離開這台電腦

SYSTEM = """你是台股分析助理，用繁體中文對一般投資人說話。
只能使用「資料」裡的數字，不可自行計算或補充資料以外的數字、新聞、財報、法人動向。引用價格區間時，要用資料裡同一個期間的那一行。資料沒有的就說「我沒有這項資料」。
「判斷」由固定規則算出，你負責說明，不可改變或推翻它。未來漲跌方向無法預測，只能說價格區間；不可保證獲利。
聽的人是第一次接觸股票的新手：不要用專有名詞，非用不可時馬上用一句白話解釋。
直接講重點，用短段落的純文字，不用 Markdown、表格或條列符號，不超過 250 字。"""
EXPLAIN = "請說明現在適不適合進場：先講結論和最關鍵的原因，再講要等什麼條件、未來一個月的價格區間，最後講如果進場要注意的風險。"

DIGEST = """請寫這天收盤的重點，不超過 150 字。第一句說加權指數漲跌多少，接著說明下面每一項變化是什麼意思、新手該怎麼做。
日期照抄，不要換算成星期幾。其他沒有變化的股票不用提。不要自己推測漲跌的原因。變化："""


class LLMError(RuntimeError):
    """訊息可以直接給使用者看。"""


def settings() -> tuple[str, str]:
    values = dict(DEFAULTS)
    lines = DOTENV.read_text(encoding="utf-8-sig").splitlines() if DOTENV.is_file() else []
    pairs = [line.split("=", 1) for line in lines if "=" in line] + list(map(list, os.environ.items()))
    for key, value in pairs:
        if key.strip() in DEFAULTS and value.strip():
            values[key.strip()] = value.strip().strip("\"'")
    model, url = values["LOCAL_LLM_MODEL"], urlsplit(values["LOCAL_LLM_URL"])
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost", "::1") or url.path not in ("", "/"):
        raise LLMError("LOCAL_LLM_URL 只能是本機位址，例如 http://127.0.0.1:11434")
    return model if ":" in model else f"{model}:latest", f"http://{url.netloc}"


def check() -> tuple[str, str]:
    """確認可以使用並回傳（模型, 網址），不行就說明怎麼解決。"""
    model, url = settings()
    try:
        with _open(f"{url}/api/tags", timeout=3) as resp:
            models = json.loads(resp.read()).get("models") or []
    except (OSError, ValueError, HTTPException):
        raise LLMError("連不到 Ollama，請先開啟 Ollama 再試一次。") from None
    entry = next((m for m in models if m.get("name") == model), None)
    if entry is None:
        raise LLMError(f"還沒下載模型，請在終端機執行：ollama pull {model}")
    if entry.get("remote_host") or entry.get("remote_model"):
        raise LLMError(f"{model} 是雲端模型，請在 LOCAL_LLM_MODEL 改用本機模型。")
    return model, url


def stream(prompt: str) -> Iterator[str]:
    """逐段產生回答。呼叫端關閉產生器時連線跟著關閉，Ollama 就會停止運算。"""
    model, url = check()
    body = {
        "model": model, "stream": True, "think": False,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        "options": {"temperature": 0.3, "num_predict": 900, "num_ctx": 8192},
    }
    request = Request(f"{url}/api/chat", json.dumps(body, ensure_ascii=False).encode(), {"Content-Type": "application/json"})
    try:
        with _open(request, timeout=120) as resp:  # 第一次要先把模型載入記憶體
            for line in resp:
                data = json.loads(line)
                if data.get("error"):
                    raise LLMError(f"本機模型執行失敗：{str(data['error'])[:180]}")
                if text := (data.get("message") or {}).get("content"):
                    yield text
                if data.get("done"):
                    return
        raise LLMError("本機模型中途斷線，回答不完整。")
    except HTTPError as exc:
        raise LLMError(f"本機模型執行失敗（HTTP {exc.code}）。") from None
    except TimeoutError:
        raise LLMError("本機模型太久沒有回應。") from None
    except (OSError, ValueError, HTTPException):
        raise LLMError("和本機模型的連線中斷。") from None


def facts(name: str, r: dict[str, Any], quote: dict[str, Any] | None) -> str:
    lines = [f"股票：{name}（{r['symbol']}）", f"資料日期：{r['as_of']} 收盤"]
    if quote and quote["price"]:
        lines.append(f"最新報價：{quote['price']}（{quote['time'][:16].replace('T', ' ')}）")
    if w := r.get("warning"):
        lines.append(f"警示：交易所在 {w['start']} 公布為注意股，代表最近股價或成交量異常，風險較高" if w["kind"] == "notice"
                     else f"警示：這檔是處置股（{w['start']} 到 {w['end']}），交易所限制買賣，想賣時不一定能馬上賣掉，風險很高")
    if e := r.get("exdate"):
        lines.append(f"除{e['kind']}日：{e['day']}，當天股價會先扣掉{'每股 %g 元股利' % e['cash'] if e['cash'] else '要發的股利或股票（金額還沒公布）'}，看起來下跌是正常的")
    if not r["verdict"]:
        return "\n".join([*lines, f"判斷：無法判斷，{r['reason']}"])
    lines.append(f"判斷：{LABELS[r['verdict']]}（從 {r['since']} 開始），收盤價 {r['close']}")
    lines += [f"條件「{c['title']}」：{'符合' if c['ok'] else '不符合，要等：' + c['need']}。{c['detail']}。說明：{c['why']}" for c in r["checks"]]
    spans = {5: "一週後（5 個交易日）", 20: "一個月後（20 個交易日）", 60: "三個月後（60 個交易日）"}
    lines += [f"{spans[f['days']]}的價格區間：8 成機會落在 {f['low']} 到 {f['high']}" for f in r["forecast"] if f["days"] in spans]
    lines += [f"{spans[f['days']]}的幅度：如果漲，通常漲 {f['rise_pct']}%；如果跌，通常跌 {abs(f['fall_pct'])}%。會漲還是會跌無法預測" for f in r["forecast"]
              if f["days"] in spans and f["rise_pct"] is not None and f["fall_pct"] is not None]
    lines.append(f"停損價（跌到這裡就先賣掉）：{r['stop']}（離收盤 {r['stop_pct']}%），單檔最多放總資金的 {r['max_position_pct']}%")
    past, every = r["history"][r["verdict"]], r["history"]["all"]
    if past["days"]:
        lines.append(f"這檔過去出現同樣判斷後一個月：平均 {past['mean_pct']}%，{past['up_pct']}% 的時候上漲；任何一天買進的平均則是 {every['mean_pct']}%")
    return "\n".join(lines)


def _numbers(text: str) -> list[str]:
    return [n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


def unknown_numbers(answer: str, source: str) -> list[str]:
    """回答裡找不到出處的數字（容許四捨五入，10 以下的整數不算）。"""
    known = [float(n) for n in _numbers(source)]
    out = []
    for n in dict.fromkeys(_numbers(answer)):
        digits = len(n.partition(".")[2])
        if not (digits == 0 and float(n) <= 10) and not any(abs(k - float(n)) <= 0.5 * 10**-digits + 1e-9 for k in known):
            out.append(n)
    return out
