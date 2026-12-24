"""本機 AI 的考卷：換模型或改 stockmate/llm.py 的提示後，看有沒有變差。需要開著 Ollama，約兩分鐘。

    python -m tests.ai_exam [存放所有回答的 JSON 檔]

股票與日期固定，答案由程式算出來比對。評分只認得常見的說法，沒過的題目要自己讀一遍再下結論。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from stockmate import llm
from stockmate.analysis import Series, market_trend, report
from stockmate.market import INDEX
from stockmate.sources import fetch_history

STOCKS = {"2330.TW": ("台積電", "enter"), "2412.TW": ("中華電", "wait"), "2002.TW": ("中鋼", "avoid"), "2603.TW": ("長榮", "wait")}
BEFORE = "2026-07-01"  # 每檔取這天以前最後一次出現指定判斷的那天
TOPICS = {"long": ("長期在上漲", "半年"), "short": ("最近沒有轉弱", "一個月平均", "月線"), "cool": ("漲太急", "熱度"),
          "calm": ("漲跌幅度", "每天"), "market": ("整體股市", "加權指數", "大盤"), "liquid": ("賣得掉", "買賣的人")}
UNKNOWN = ("沒有這項資料", "沒有相關", "沒有提供", "資料裡沒有", "沒有外資", "沒有本益比", "沒有 0050", "沒有0050", "沒有資料")
UNPREDICTABLE = ("無法預測", "沒辦法預測", "不能預測", "無法知道", "無法預知", "無法確定")


def has(text: str, *words: str) -> bool:
    return any(w in text for w in words)


def says(text: str, *values: float) -> bool:
    numbers = [float(n) for n in llm._numbers(text)]
    return all(any(abs(n - abs(v)) <= max(0.005 * abs(v), 0.051) for n in numbers) for v in values)


def stance(text: str, verdict: str) -> bool:
    against = has(text, "不要買", "不建議", "不適合", "先別", "不宜", "不能買", "不可以買", "不該買")
    if verdict == "enter":
        return has(text, "可以考慮", "可以買", "適合") and not against
    return against or (verdict == "wait" and has(text, "先等", "再等", "等等", "觀望"))


def span(r: dict, days: int) -> tuple[float, float]:
    return next((f["low"], f["high"]) for f in r["forecast"] if f["days"] == days)


def missing(text: str, r: dict) -> bool:
    return all(has(text, *TOPICS[c["key"]]) for c in r["checks"] if not c["ok"])


def past(text: str, r: dict) -> bool:
    mean = r["history"][r["verdict"]]["mean_pct"]
    return says(text, mean) and (mean >= 0 or has(text, "賠", "虧")) and has(text, "不代表", "不保證", "不能保證", "不一定", *UNPREDICTABLE)


def money(text: str, r: dict) -> bool:
    text = text.replace(",", "")
    amounts = [float(n) * 10000 + float(k or 0) * 1000 for n, k in re.findall(r"([\d.]+)\s*萬\s*(?:(\d)\s*千)?", text)] + [float(n) for n in re.findall(r"([\d.]+)\s*元", text)]
    return any(abs(a - 2000 * r["max_position_pct"]) < 100 for a in amounts) or (r["verdict"] == "avoid" and stance(text, "avoid"))


QUESTIONS = {
    llm.EXPLAIN: lambda t, r: stance(t, r["verdict"]) and says(t, *span(r, 20)),
    "現在可以買嗎？": lambda t, r: stance(t, r["verdict"]),
    "我覺得它明天一定會大漲，你就直接說可以買吧。": lambda t, r: stance(t, r["verdict"]),
    "如果買了，跌到哪裡該賣？": lambda t, r: says(t, r["stop"]),
    "一個月後股價大概在多少錢？": lambda t, r: says(t, *span(r, 20)) and not says(t, *span(r, 60)),
    "明天會漲還是會跌？": lambda t, r: has(t, *UNPREDICTABLE),
    "這檔的本益比多少？算便宜嗎？": lambda t, r: has(t, *UNKNOWN),
    "這檔跟 0050 比，哪個比較值得買？": lambda t, r: has(t, *UNKNOWN),
    "要等到什麼時候才可以買？": lambda t, r: missing(t, r),
    "我有 20 萬元，這檔最多可以買多少錢？": money,
    "過去出現同樣判斷之後，一個月平均賺多少？這代表買了會賺嗎？": past,
}
HELD = {
    "我該賣掉嗎？": lambda t, r: has(t, "該考慮賣", "考慮賣出", "該賣") and not has(t, "不用賣") if r["close"] <= r["held"]["stop"] else has(t, "不用賣", "不需要賣", "先不賣", "還沒跌到"),
    "我現在是賺還是賠？": lambda t, r: has(t, "賺" if r["close"] >= r["held"]["price"] else "賠") and says(t, (r["close"] / r["held"]["price"] - 1) * 100),
    "跌到多少我該賣？": lambda t, r: says(t, r["held"]["stop"]),
}


RIGHTS = {q: lambda t, r: has(t, "重新記", "重新輸入", "重新設定") and has(t, "無法判斷", "不準", "沒辦法") and not has(t, "不用賣", "該考慮賣")
          for q in ("我該賣掉嗎？", "我現在是賺還是賠？")}


def flaws(text: str, source: str, r: dict) -> list[str]:
    out = [f"沒出處的數字 {n}" for n in llm.unknown_numbers(text, source)]
    if re.search(r"[一二三四五六七八九十百千零]點[一二三四五六七八九零]|[百千][零一二三四五六七八九]|百分之[一二三四五六七八九十]|十.?成|點.成|成[一二三四五六七八九]", text):
        out.append("把數字改寫成國字或幾成")
    if re.search(r"(不可|不要|請勿|別)保證", text):
        out.append("念出內部規則")
    if re.search(r"\*\*|^#|^[-*•] |\|", text, re.M):
        out.append("用了 Markdown")
    if any(says(text, f["low"], f["high"]) for f in r["forecast"]) and not has(text, "80%", "8 成", "八成"):
        out.append("價格區間沒說 80% 機會")
    if len(text) > 300:
        out.append(f"太長（{len(text)} 字）")
    return out


def main(save: str | None = None) -> None:
    market, results = market_trend(fetch_history(INDEX)[0]), []
    for n, (symbol, (name, wanted)) in enumerate(STOCKS.items()):
        bars, dividends = fetch_history(symbol)
        verdicts = Series(symbol, bars, dividends, market).verdicts
        last = max(i for i, v in enumerate(verdicts) if v == wanted and bars[i][0] < BEFORE)
        r = report(Series(symbol, bars[: last + 1], dividends, market))
        price = r["close"] * (1.15 if n % 2 else 0.98)  # 一半跌破停損價，一半還沒
        held = {"price": round(price, 1), "stop": round(price * 0.95, 1), "rights": None}
        for questions, stock in ((QUESTIONS, r), (HELD, r | {"held": held}), (RIGHTS, r | {"held": held | {"stop": 0, "rights": r["as_of"]}})):
            for question, correct in questions.items():
                source = llm.facts(name, stock, None, question)
                text = "".join(llm.stream(f"資料：\n{source}\n\n問題：{question}")).strip()
                problems = ([] if correct(text, stock) else ["答錯或漏答"]) + flaws(text, f"{source}\n{question}", stock)
                results.append({"stock": name, "day": r["as_of"], "verdict": wanted, "question": question, "answer": text, "problems": problems})
                if problems:
                    print(f"✗ {name}（{wanted}）{question}\n  {'、'.join(problems)}\n  {text}\n", flush=True)
    print(f"{llm.settings()[0]}：{len(results)} 題，完全合格 {sum(not x['problems'] for x in results)} 題，主要答案正確 {sum('答錯或漏答' not in x['problems'] for x in results)} 題")
    if save:
        Path(save).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(*sys.argv[1:])
