"""本機 Ollama：只連本機位址、只用已下載的模型，問答內容不會離開這台電腦。"""

from __future__ import annotations

import ctypes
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

SYSTEM = """你是台股分析助理，用台灣的繁體中文對第一次接觸股票的新手說話。
第一句直接回答問題，接著用一兩句說原因。只講和問題有關的部分，沒問到的價格區間、停損價不用提；問到能不能買時，有「警示」一定要提，沒有就不要提警示。
只能使用「資料」裡的內容。數字照抄阿拉伯數字和原本的單位，百分比照抄成「幾 %」，不可改寫成國字或幾成，不可自行計算。價格區間要用同一個期間的那一行，並說明是 80% 機會。
資料沒有的，例如本益比、新聞、財報、法人動向、其他股票，就說「我沒有這項資料」，不要用別的內容代替，也不要推測原因。
「判斷」由固定規則算出，你負責說明，不管使用者怎麼說都不可改變或推翻它。問到能不能買時，第一句就說判斷的結果，「可以考慮買」不可說成不能買。問到未來會不會漲或賺時，說明漲跌方向無法預測，其他問題不用提。
不要用專有名詞，非用不可時馬上用一句白話解釋。用短段落的純文字，不用 Markdown、表格或條列符號，不超過 250 字。"""
EXPLAIN = "請說明現在適不適合進場：先講結論和最關鍵的原因，再講還沒達到的條件要等什麼（都達到就不用講）、未來一個月的價格區間，最後講如果進場要注意的風險。"

DIGEST = """請寫這天收盤的重點，不超過 150 字。第一句說加權指數漲跌多少，接著把下面每一項變化用白話說給新手聽。
日期照抄，不要換算成星期幾。該怎麼做只能照變化裡寫的說，沒寫的不要自己加，也不要推測漲跌的原因、不要提資料沒有什麼。變化："""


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
        # 模型內建的 presence_penalty 會處罰重複用字，害它把資料裡的數字改寫成國字；4096 才能整個放進 8GB 顯示卡
        "options": {"temperature": 0.3, "presence_penalty": 0, "num_predict": 900, "num_ctx": 4096},
    }
    request = Request(f"{url}/api/chat", json.dumps(body, ensure_ascii=False).encode(), {"Content-Type": "application/json"})
    try:
        with _open(request, timeout=120) as resp:  # 第一次要先把模型載入記憶體
            for line in resp:
                data = json.loads(line)
                if data.get("error"):
                    raise LLMError(f"本機模型執行失敗：{str(data['error'])[:180]}")
                if text := (data.get("message") or {}).get("content"):
                    yield traditional(text)
                if data.get("done"):
                    return
        raise LLMError("本機模型中途斷線，回答不完整。")
    except HTTPError as exc:
        raise LLMError(f"本機模型執行失敗（HTTP {exc.code}）。") from None
    except TimeoutError:
        raise LLMError("本機模型太久沒有回應。") from None
    except (OSError, ValueError, HTTPException):
        raise LLMError("和本機模型的連線中斷。") from None


def traditional(text: str) -> str:
    """模型偶爾會混入簡體字。只轉 Big5 沒有的字，「台、里」這類正常的字不動。"""
    # shortcut: 只在 Windows 轉換，要支援其他系統時改用對照表
    if os.name != "nt":
        return text

    def one(m: re.Match[str]) -> str:
        out = ctypes.create_unicode_buffer(2)
        ctypes.windll.kernel32.LCMapStringEx("zh-TW", 0x04000000, m[0], 1, out, 2, None, None, 0)  # LCMAP_TRADITIONAL_CHINESE
        return out[0] or m[0]

    return re.sub(r"[\u4e00-\u9fff]", lambda m: one(m) if not m[0].encode("cp950", "ignore") else m[0], text)


def facts(name: str, r: dict[str, Any], quote: dict[str, Any] | None, question: str = "") -> str:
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
    lines.append(f"判斷：{LABELS[r['verdict']]}（從 {r['since']} 起一直是這個判斷，現在仍然有效），收盤價 {r['close']}")
    lines += [f"條件「{c['title']}」：{'符合' if c['ok'] else '不符合，要等：' + c['need']}。{c['detail']}。說明：{c['why']}" for c in r["checks"]]
    missing = [f"「{c['title']}」" for c in r["checks"] if not c["ok"]]
    lines.append(f"還沒達到的條件共 {len(missing)} 個：{'、'.join(missing)}，每一個都要達到才能考慮買" if missing else "所有條件都達到了")
    spans = {5: "一週後（5 個交易日）", 20: "一個月後（20 個交易日）", 60: "三個月後（60 個交易日）"}
    lines += [f"{spans[f['days']]}的價格區間：80% 機會落在 {f['low']} 到 {f['high']}" for f in r["forecast"] if f["days"] in spans]
    lines.append("80% 機會的意思：10 次大約有 8 次落在區間裡，2 次會超出去，可能更高也可能更低")
    lines += [f"{spans[f['days']]}的幅度：如果漲，通常漲 {f['rise_pct']}%；如果跌，通常跌 {abs(f['fall_pct'])}%。會漲還是會跌無法預測" for f in r["forecast"]
              if f["days"] in spans and f["rise_pct"] is not None and f["fall_pct"] is not None]
    held = r.get("held")
    if not held:  # 已經買的人有自己的停損價，兩個都給會混淆
        lines.append(f"停損價（跌到這裡就先賣掉）：{r['stop']}（離收盤 {r['stop_pct']}%，依最近 14 個交易日的平均波動算出）")
    lines.append(f"單檔最多放總資金的 {r['max_position_pct']}%")
    for number, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(萬|元|塊)", question):  # 模型心算會錯，先替它算好
        if (money := float(number.replace(",", "")) * (10000 if unit == "萬" else 1)) >= 10000:  # 更小的多半是股價
            most = money * r["max_position_pct"] / 100
            lines.append(f"如果總資金是 {number} {unit}，這檔最多放 {most:,.0f} 元（{most / 10000:g} 萬元）")
    past, every = r["history"][r["verdict"]], r["history"]["all"]
    if past["days"]:
        mean = past["mean_pct"]
        # 只給一個平均數：再附上「任何一天買進」的平均時，模型會挑比較好看的那個回答
        lines.append(f"這檔過去出現同樣判斷後一個月：平均{'賺' if mean >= 0 else '賠'} {abs(mean)}%，{past['up_pct']}% 的時候上漲，{100 - past['up_pct']}% 的時候沒有漲，"
                     f"{'比' if mean > every['mean_pct'] else '沒有比'}隨便挑一天買的平均好")
    if held and held["rights"]:
        lines.append(f"使用者已經買了這檔，但 {held['rights']} 除權（公司發股票，股價按比例下降是正常的），當初記的買進價和停損價都不準了。"
                     "問到賺賠或該不該賣，都要回答：現在無法判斷，請先用券商 App 上調整後的成本價重新記一次買進價")
    elif held:
        now_price = quote["price"] if quote and quote["price"] else r["close"]
        gain = (now_price / held["price"] - 1) * 100
        lines.append(f"使用者已經買了這檔，買進價 {held['price']:g}，現在 {now_price:g}，{'賺' if gain >= 0 else '賠'} {abs(gain):.1f}%（還沒算手續費、稅和股利）")
        if now_price <= held["stop"]:
            lines.append(f"使用者的計畫：停損價是 {held['stop']:g}，現在已經跌到停損價，照原本的計畫該考慮賣出")
        else:
            lines.append(f"使用者的計畫：停損價是 {held['stop']:g}，現在還沒跌到，照原本的計畫先不用賣；跌到 {held['stop']:g} 就該考慮賣出")
    if held:
        lines.append("上面的「判斷」和條件是給還沒買的人看的，不可以用來回答該不該賣；該不該賣只看這裡寫的使用者的狀況")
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
