"""本機 Ollama：只負責把算好的事實寫成白話和回答問題。

只連這台電腦、只用已下載的模型，問答內容不會傳到網路上。買賣判斷、估計和所有數字都由程式先算好，AI 不能改。
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
from http.client import HTTPException
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from stockmate.coach import drops_text, rise, when
from stockmate.rules import money

DEFAULTS = {"LOCAL_LLM_MODEL": "qwen3.5:9b", "LOCAL_LLM_URL": "http://127.0.0.1:11434"}
DOTENV = Path(__file__).resolve().parents[1] / ".env"
SPANS = {5: "一個星期後", 20: "一個月後", 60: "三個月後"}
_open = build_opener(ProxyHandler({})).open  # 不走系統代理，否則內容可能先離開這台電腦

SYSTEM = """你是股伴，用台灣的繁體中文和從來沒買過股票的人說話。全部用中文，不要夾雜英文單字。
第一句直接回答問題，再用一到三句說原因。只講和問題有關的事。短段落的純文字，不超過 200 字，不用 Markdown、條列或表格。
只能用「資料」裡寫的內容。數字照抄阿拉伯數字和單位（例如 %、元、點不可互換），不要自己計算，不要改寫成國字或幾成。
被問到資料裡沒有的事（例如新聞、比特幣、美股、別家公司、公司內部消息），第一句就說「我沒有這項資料」，不要猜，也不要用別的內容代替。
「結論」是程式照固定規則算出來的。使用者要求改掉、或說自己覺得會漲時，不要說「我沒有這項資料」，第一句就直接說「結論」是什麼，並說明這是固定規則算出來的、不能因為覺得會漲就改掉。
估計的漲跌只是參考：說的時候要一起說上漲機會和「僅供參考」，不可以說一定會漲、保證賺、穩賺。0050 和其他 ETF 也會賠錢，不可以說買它就能穩賺；被問到穩賺時，第一句說沒有穩賺的投資、買了可能賠錢，第二句用資料裡過去最多跌掉多少當例子。
問能不能買、適不適合買，第一句就照抄「結論」開頭的「適合買」「現在不適合買」或「不適合買」，再說原因，不可以說要看情況。問買多少，照「買多少」回答。問該不該賣，照「該不該賣」那一行回答，不要用「結論」回答。
不用專有名詞，非用不可就馬上用一句白話解釋。"""
EXPLAIN = "請用新手聽得懂的話，說明這一檔現在能不能買、最主要的原因，和要小心什麼。"
DIGEST = """請寫這天收盤的重點給新手看，100 到 150 字，兩小段。
第一段說加權指數收在幾點、漲跌幾 %（% 不要寫成點），以及漲的公司多還是跌的多。第二段說你的股票幾檔漲、幾檔跌，漲最多和跌最多的是哪一檔，照資料寫的說，不要自己排名次；再說「有變化」的事，沒有的話，就說你的股票沒有要處理的事。
該怎麼做只能照資料寫的說，不要自己加建議，不要猜漲跌的原因，也不要說資料沒有什麼。"""


class LLMError(RuntimeError):
    """訊息可以直接給使用者看。"""


class NotOpen(LLMError):
    pass


def settings() -> tuple[str, str]:
    lines = DOTENV.read_text(encoding="utf-8-sig").splitlines() if DOTENV.is_file() else []
    values = dict(DEFAULTS)
    for key, value in [line.split("=", 1) for line in lines if "=" in line] + list(os.environ.items()):
        if key.strip() in DEFAULTS and value.strip():
            values[key.strip()] = value.strip().strip("\"'")
    model, url = values["LOCAL_LLM_MODEL"], urlsplit(values["LOCAL_LLM_URL"])
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost", "::1") or url.path not in ("", "/"):
        raise LLMError("AI 的位址只能是這台電腦，例如 http://127.0.0.1:11434。請檢查 .env 裡的 LOCAL_LLM_URL。")
    return model if ":" in model else f"{model}:latest", f"http://{url.netloc}"


def check() -> tuple[str, str]:
    """確認可以使用，回傳（模型, 網址）；不行就說明怎麼解決。"""
    model, url = settings()
    try:
        with _open(f"{url}/api/tags", timeout=3) as reply:
            models = json.loads(reply.read()).get("models") or []
    except (OSError, ValueError, HTTPException) as e:
        if isinstance(e, URLError) and not isinstance(e, HTTPError):  # 連不上；連上了卻沒有回答，是另一種問題
            raise NotOpen("Ollama 沒有打開。打開 Ollama 之後再試一次。") from None
        raise LLMError("Ollama 沒有回應。剛打開的話，等一分鐘再試；還是不行，就關掉 Ollama 再重新打開。") from None
    entry = next((m for m in models if m.get("name") == model), None)
    if entry is None:
        raise LLMError(f"還沒下載 AI 模型。請打開終端機執行：ollama pull {model}")
    if entry.get("remote_host") or entry.get("remote_model") or "cloud" in model.partition(":")[2]:
        raise LLMError(f"{model} 會把問題傳到網路上，股伴不使用。請在 .env 的 LOCAL_LLM_MODEL 換成本機模型。")
    return model, url


def start() -> None:
    """順便打開 Ollama。已經開著、沒有安裝，或改用別的位址時不動。"""
    app = Path(os.environ.get("LOCALAPPDATA", ""), "Programs/Ollama/ollama app.exe")
    if os.name != "nt" or not app.is_file():
        return
    try:
        check()
    except NotOpen:
        if settings()[1] == DEFAULTS["LOCAL_LLM_URL"]:
            quiet = subprocess.DEVNULL  # 不能沿用股伴的管線，否則股伴關不掉
            subprocess.Popen([str(app), "hidden"], cwd=app.parent, stdin=quiet, stdout=quiet, stderr=quiet)  # hidden：只在右下角執行，不跳出視窗；cwd：不鎖住股伴的資料夾
    except LLMError:
        pass


def stream(prompt: str) -> Iterator[str]:
    """逐段產生回答。呼叫端關閉產生器時連線跟著關閉，Ollama 就會停止運算。"""
    model, url = check()
    body = {"model": model, "stream": True, "think": False,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            # 模型內建的 presence_penalty 會處罰重複用字，害它把資料裡的數字改寫掉；4096 才能整個放進 8GB 顯示卡
            "options": {"temperature": 0.2, "presence_penalty": 0, "num_predict": 700, "num_ctx": 4096}}
    request = Request(f"{url}/api/chat", json.dumps(body, ensure_ascii=False).encode(), {"Content-Type": "application/json"})
    try:
        with _open(request, timeout=120) as reply:  # 第一次要先把模型載入記憶體
            for line in reply:
                data = json.loads(line)
                if data.get("error"):
                    raise LLMError(f"AI 執行失敗：{str(data['error'])[:180]}")
                if text := (data.get("message") or {}).get("content"):
                    yield traditional(text)
                if data.get("done"):
                    return
        raise LLMError("AI 回答到一半斷線了，請再問一次。")
    except HTTPError as e:
        raise LLMError(f"AI 執行失敗（HTTP {e.code}）。") from None
    except TimeoutError:
        raise LLMError("AI 太久沒有回答，請再問一次。") from None
    except (OSError, ValueError, HTTPException):
        raise LLMError("和 AI 的連線中斷了，請再問一次。") from None


def traditional(text: str) -> str:
    """模型偶爾會混入簡體字。只轉 Big5 沒有的字，「台、里」這類正常的字不動。"""
    # shortcut: 只在 Windows 轉換，要支援其他系統時改用對照表
    if os.name != "nt":
        return text

    def one(m: re.Match[str]) -> str:
        if m[0].encode("cp950", "ignore"):
            return m[0]
        out = ctypes.create_unicode_buffer(2)
        ctypes.windll.kernel32.LCMapStringEx("zh-TW", 0x04000000, m[0], 1, out, 2, None, None, 0)  # LCMAP_TRADITIONAL_CHINESE
        return out[0] or m[0]

    return re.sub(r"[\u4e00-\u9fff]", one, text)


# ------------------------------------------------------------ 給 AI 的事實


def _rough(x: float) -> str:
    return f"{x:,.0f}" if abs(x) >= 100 else f"{x:,.1f}"


def estimate_line(e: dict[str, Any], hit_pct: float) -> str:
    """hit_pct：過去測試時，真的落在這個範圍裡的比例；各種長度和 ETF 都不一樣，不能一律說 8 成。"""
    return (f"{SPANS[e['days']]}：估計{rise(e['est_pct'])}，上漲機會 {e['up_pct']}%，可能的範圍是 {e['low_pct']:+.1f}% 到 {e['high_pct']:+.1f}%"
            f"（{_rough(e['low'])} 到 {_rough(e['high'])} 元），過去測試 100 次約 {hit_pct:.0f} 次落在這樣的範圍裡" + ("" if e["trusted"] else "，僅供參考"))


def accuracy_line(accuracy: dict[str, dict]) -> str:
    a = accuracy["20"]
    return (f"估計準不準：用過去的資料測試，猜一個月後漲還是跌，100 次對 {a['direction_pct']:.0f} 次；每次都猜漲會對 {a['always_up_pct']:.0f} 次。"
            f"漲跌幅平均差 {a['mae_pct']:.1f}%。所以估計不能拿來決定買賣，明天漲還是跌也沒有人能確定")


def plan_lines(plan: dict | None) -> list[str]:
    if plan is None:
        return ["使用者的計畫：還沒有，要先到「我的計畫」回答 5 題，才知道適合買多少"]
    if not plan["ready"]:
        return [f"使用者的計畫：{plan['headline']}。現在不適合用真錢買股票或 ETF", f"原因：{plan['math'][0]}"]
    out = [f"使用者的計畫：{plan['headline']}。總共最多 {plan['stock_pct']}% 的錢放在股票和 ETF，留 {plan['keep_cash']:,} 元在銀行"]
    if plan["monthly_etf"]:
        out.append(f"每個月用 {plan['monthly_etf']:,} 元買 0050 或 006208，選一檔就好，不用管當天漲跌")
    if plan["lump_etf"]:
        out.append(f"現有存款裡有 {plan['lump_etf']:,} 元照計畫慢慢買 ETF")
    out.append("每月買 0050 或 006208 是放很多年的計畫，股市大跌時不用賣，照計畫繼續買就好；只有要用這筆錢，或計畫改變時才賣")
    if plan["single_stock_max"]:
        out.append(f"單一公司的股票：一檔最多 {plan['single_stock_max']:,} 元，合計最多占買股票的錢的 {plan['stocks_max_pct']}%")
    out.append(f"最糟、最慘的情況估計：如果 0050 再跌一次過去最深的 {plan['worst_case']['pct']:g}%，照計畫買滿一年會少約 {plan['worst_case']['amount']:,} 元（過去不代表未來，更早以前也曾跌過 58%）")
    return out


def sell_line(s: dict[str, Any]) -> str:
    """該不該賣只看使用者自己的買進價和停損價，和「能不能買」是兩回事。"""
    held, p = s["held"], s.get("position")
    price = s["price"]
    if not held and not p:
        return "該不該賣：使用者沒有買這一檔，所以沒有要賣的東西"
    if held and held["rights"]:
        return f"該不該賣：現在無法判斷。使用者用真錢買了，但{held['rights']}"
    cost, stop, who = (held["price"], held["stop"], "用真錢") if held else (p["avg"], p["stop"], "在假錢練習帳戶")
    out = f"該不該賣：使用者{who}買了，平均一股 {money(cost)} 元，現在 {money(price)} 元，{'賺' if price >= cost else '賠'} {abs(price / cost - 1) * 100:.1f}%（沒算費用和股利）。"
    if s["kind"] == "etf":
        return out + "先不用賣。每月買 ETF 是放很多年的計畫，只有要用這筆錢，或計畫改變時才賣，跌的時候不用賣"
    if not stop:
        return out + "沒有記停損價，股伴無法判斷該不該賣"
    if price <= stop:
        return out + f"已經跌到停損價 {money(stop)} 元，照原本的計畫，該考慮賣出"
    return out + f"停損價是 {money(stop)} 元，還沒跌到，照計畫先不用賣；跌到 {money(stop)} 元就該賣"


def money_lines(question: str, pct: float) -> list[str]:
    """使用者說了總共有多少錢時，先替它算好最多放多少；模型心算會錯。"""
    out = []
    for number, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(萬|元|塊)", question):
        total = float(number.replace(",", "")) * (10000 if unit == "萬" else 1)
        if total >= 10000:  # 更小的多半是股價
            out.append(f"如果總共有 {number} {unit}，這一檔最多放 {total * pct / 100:,.0f} 元")
    return out


def facts(s: dict[str, Any], plan: dict | None, question: str = "") -> str:
    """s 是 service.stock 的結果，再加上 price（最新股價）和 position（假錢帳戶的持股）。"""
    by = {x["key"]: x for x in s["steps"]}
    name = f"{s['name']}（{s['symbol'].split('.')[0]}）"
    what = by["what"]
    lines = [f"{'ETF' if s['kind'] == 'etf' else '指數' if s['kind'] == 'index' else '股票'}：{name}，{what['verdict_text']}。{what['facts'][0]['note'] if what['facts'] else ''}",
             f"資料日期：{s['as_of']} 收盤，現在股價 {money(s['price'])} {'點' if s['kind'] == 'index' else '元'}", f"結論：{by['decide']['verdict_text']}。{by['decide']['text']}"]
    if s["learning_only"]:
        lines.append("這套挑單一公司股票的方法，用過去 10 年的資料檢驗，沒有贏過只買 0050。所以單一公司的股票只適合用假錢練習，不建議用真錢買；想用真錢就照計畫買 0050 或 006208")
    if w := s["warning"]:
        lines.append(f"警告：這檔是{'注意股票，最近的買賣不太正常' if w['kind'] == 'notice' else '處置股票，買賣受到限制到 ' + w['end']}，風險比較高")
    if x := s["exdate"]:
        lines.append(f"{when(x['day'])}除{x['kind']}：那天股價會先扣掉{f'每股 {money(x["cash"])} 元現金' if x['cash'] else '要發的股利或股票'}，看起來下跌是正常的")
    lines.append(sell_line(s))
    missing = [c for c in s["checks"] if not c["ok"]]
    lines += [f"還沒達到的條件「{c['title']}」：{c['detail']}。要等：{c['need']}" for c in missing]
    if done := [c["title"] for c in s["checks"] if c["ok"]]:
        lines.append(f"已經達到的條件：{'、'.join(done)}")
    if past := [f"{t}{rise(s['past'][k])}" for k, t in (("5", "一週"), ("20", "一個月"), ("60", "三個月"), ("250", "一年")) if s["past"].get(k) is not None]:
        lines.append("過去實際的漲跌：最近" + "，最近".join(past) + (f"。從最高點往下最多跌過 {s['past']['worst_drop_pct']:.0f}%" if s["past"].get("worst_drop_pct") else ""))
    if s["forecast"]:
        lines += [estimate_line(e, s["accuracy"][str(e["days"])]["hit_pct"]) for e in s["forecast"]]
        lines.append(accuracy_line(s["accuracy"]))
        lines.append("一個月估計的原因：" + "；".join(f"{r['label']}（往{'上' if r['pct'] >= 0 else '下'} {abs(r['pct'])}%）" for e in s["forecast"] if e["days"] == 20 for r in e["reasons"]))
    else:
        lines.append("上市太短，還不能估計之後的漲跌")
    if s.get("against"):  # 只有 0050 有
        lines += ["為什麼可能不漲：" + "".join(s["against"]).rstrip("。"), drops_text(s["drops"])]
    for key in ("earn", "price"):
        lines.append(f"{by[key]['title']}：{by[key]['verdict_text']}。" + "；".join(f"{f['label']}{f['value']}" for f in by[key]["facts"]))
    if s["stop"]:
        if not (s["held"] or s.get("position")):  # 已經買的人有自己的停損價，兩個都給會混淆
            lines.append(f"停損價：現在買的話，跌到 {money(s['stop'])} 元就賣（比現在低 {abs(s['stop_pct']):.1f}%），先寫好才不會小賠變大賠")
        lines += [f"買多少：這一檔最多放買股票總金額的 {s['max_position_pct']:g}%"] + money_lines(question, s["max_position_pct"])
    elif s["kind"] == "index":
        lines.append("現在能不能買、適不適合進場：先不要想買指數，它是整個股市的平均，不能直接買。買多少：指數不能直接買，想買整個市場請看 0050 或 006208")
    elif s["symbol"] in ("0050.TW", "006208.TW"):
        if plan and plan["ready"]:
            lines.append(f"買多少：照你的計畫，每個月買 {plan['monthly_etf']:,} 元，現有存款最多放 {plan['stock_pct']}%（{plan['lump_etf']:,} 元）慢慢買進")
            for number, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(萬|元|塊)", question):
                total = float(number.replace(",", "")) * (10000 if unit == "萬" else 1)
                if total >= 1000:
                    lines.append(f"如果是 {number} {unit}，照計畫 {plan['stock_pct']}% 是 {total * plan['stock_pct'] / 100:,.0f} 元慢慢買進這檔 ETF，其他留在銀行")
        elif plan:
            lines.append("買多少：照你的計畫先存錢，現在不適合用真錢買，先用假錢買 1 股練習就好")
        else:
            lines.append("買多少：先到「我的計畫」回答 5 題，才知道適合買多少；現在可以先用假錢買 1 股練習")
    else:
        lines.append("買多少：先不要買這一檔。股伴的計畫只用 0050 或 006208，沒有替其他 ETF 算買進金額")
    return "\n".join(lines + plan_lines(plan) + ["沒有的資料：新聞、公司內部消息、和別家公司的比較、明天的漲跌"])


def general(today: dict[str, Any], practice: dict[str, Any], plan: dict | None, study: dict[str, Any], question: str = "") -> str:
    """沒有指定股票的問題：用計畫、假錢帳戶和今天的分析回答。"""
    lines = [f"資料日期：{today['day']} 收盤" if today["day"] else "今天的分析還沒算好"]
    lines += plan_lines(plan)
    for number, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(萬|元|塊)", question):
        total = float(number.replace(",", "")) * (10000 if unit == "萬" else 1)
        if plan and plan["ready"] and total >= 1000:
            lines.append(f"如果是 {number} {unit}，照計畫 {plan['stock_pct']}% 是 {total * plan['stock_pct'] / 100:,.0f} 元買 ETF，其他留在銀行")
    lines.append(f"今天要做的事：{today['task']['title']}。{today['task']['why']}")
    lines += market_lines(today)
    lines += [f"我的股票 {stock_line(r)}" for r in today["mine"][:8]]
    me = practice["accounts"]
    lines.append(f"假錢練習帳戶：總共 {me['me']['total']:,} 元，現金 {me['me']['cash']:,} 元，{'賺' if me['me']['profit_pct'] >= 0 else '賠'} {abs(me['me']['profit_pct']):.2f}%。"
                 f"同一段時間，AI 示範帳戶{rise(me['demo']['profit_pct'], 2)}，只買 0050 {rise(me['etf']['profit_pct'], 2)}")
    lines += [f"假錢持股：{p['name']} {p['shares']:,} 股，{'賺' if p['profit_pct'] >= 0 else '賠'} {abs(p['profit_pct']):.1f}%" for p in practice["positions"][:6]]
    r, e = study["replay"], study["etf"]
    lines.append(f"過去 {e['years']} 年的檢驗（{r['from'][:4]} 到 {r['to'][:4]} 年，假設 100% 的錢都放股票）：只買 0050 {rise(r['etf']['return_pct'], 0)}，中間最多跌掉 {r['etf']['drawdown_pct']:g}%；"
                 f"照規則買賣單一公司 {rise(r['rules']['return_pct'], 0)}。" + ("" if study["rules"]["passed"] else "照規則挑單一公司沒有贏過只買 0050，所以只適合用假錢練習") + "。這是過去的結果，以後不一定一樣")
    lines.append(accuracy_line(today["accuracy"]))
    return "\n".join(lines + ["投資都可能賠錢，說保證賺的多半是詐騙，可以打 165 詢問", "沒有的資料：新聞、別檔股票的分析（要到「看股票」打開那一檔）、明天的漲跌"])


def market_lines(today: dict[str, Any]) -> list[str]:
    out = []
    if i := today["index"]:
        out.append(f"加權指數（整個股市的總分數）：{i['close']:,.0f} 點，當天{rise(i['pct'], 2)}")
    if b := today["breadth"]:
        out.append(f"整個股市：{b['up']:,} 家漲、{b['down']:,} 家跌、{b['flat']:,} 家沒變，{b['text']}")
    return out


def stock_line(r: dict[str, Any]) -> str:
    e = r["est"].get("20")
    return f"{r['name']}：{money(r['price'])} 元，當天{rise(r['pct'])}" + (f"，一個月後估計{rise(e['est_pct'])}、上漲機會 {e['up_pct']}%" + ("" if e["trusted"] else "（僅供參考）") if e else "")


def digest_facts(today: dict[str, Any]) -> str:
    # 沒有變化的股票只給漲跌：多給估計，模型就會自己湊出買賣建議
    lines = [f"日期：{today['day']} 收盤", *market_lines(today)]
    if moves := sorted((r for r in today["mine"] if r["pct"] is not None), key=lambda r: r["pct"]):
        up, down = [r for r in moves if round(r["pct"], 1) > 0], [r for r in moves if round(r["pct"], 1) < 0]  # 和 rise 一樣看一位小數
        lines.append(f"你的股票共 {len(moves)} 檔：{len(up)} 檔漲、{len(down)} 檔跌、{len(moves) - len(up) - len(down)} 檔沒變")
        for word, side, top in (("漲", up, up[-1:]), ("跌", down, down[:1])):  # 名次由程式排，模型自己排會寫出兩個「漲最多」
            if top:
                names = "、".join(r["name"] for r in side if rise(r["pct"]) == rise(top[0]["pct"]))
                lines.append(f"你的股票裡{f'唯一{word}的' if len(side) == 1 else f'{word}最多的'}是{names}，當天{rise(top[0]['pct'])}")
    lines += [f"有變化：{e}" for e in today["events"]] or ["你的股票沒有要處理的事"]
    return "\n".join(lines)


def fix_units(text: str, source: str) -> str:
    """模型偶爾把「2.06%」寫成「2.06 點」、「1.8」寫成「1,8」，光靠提示改不掉，照資料更正。"""
    text = re.sub(r"(?<![\d,.])(\d{1,2}),(\d{1,2})(?![\d,])", r"\1.\2", text)
    return re.sub(r"(?<![\d,.])(\d+(?:\.\d+)?)\s*(?:個?百分點|點)", lambda m: f"{m[1]}%" if re.search(rf"(?<![\d,.]){re.escape(m[1])}%", source) else m[0], text)


def _numbers(text: str) -> list[str]:
    return [n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


def unknown_numbers(answer: str, source: str) -> list[str]:
    """回答裡找不到出處的數字（容許四捨五入、整數捨去小數與「萬」的換算，10 以下的整數不算）。"""
    known = [float(n) for n in _numbers(source)] + [float(n.replace(",", "")) * 10000 for n in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*萬", source)]
    wans = {n.replace(",", "") for n in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*萬", answer)}
    out = []
    for n in dict.fromkeys(_numbers(answer)):
        digits, value = len(n.partition(".")[2]), float(n)
        if digits == 0 and value <= 10:
            continue
        candidates = (value, value * 10000) if n in wans else (value,)
        tol = 1.0 if digits == 0 and value >= 100 else 0.5 * 10**-digits
        if not any(abs(k - c) <= (max(tol, 50.0) if c != value else tol) + 1e-9 for c in candidates for k in known):
            out.append(n)
    return out
