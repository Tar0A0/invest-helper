"""投資計畫：5 個問題，加上每一步都看得懂的加減乘除。"""

_MONEY_MAX = {"savings": 1_000_000_000, "monthly": 10_000_000}

QUESTIONS = [
    {"id": "savings", "type": "money", "min": 0, "max": _MONEY_MAX["savings"],
     "text": "你現在有多少存款可以拿來投資？",
     "help": "不要把生活費算進來。沒有就填 0，每個月慢慢存也可以。"},
    {"id": "monthly", "type": "money", "min": 0, "max": _MONEY_MAX["monthly"],
     "text": "你每個月可以多拿多少錢來投資？",
     "help": "薪水扣掉所有花費以後，真的會剩下的錢。寧可填少一點。"},
    {"id": "buffer", "type": "choice",
     "options": [{"value": "yes", "label": "有"}, {"value": "no", "label": "還沒有"}],
     "text": "除了上面那筆錢，你有沒有另外存好 6 個月的生活費？",
     "help": "臨時沒工作或生病時要用的錢。沒有這筆錢，就可能得在股票大跌時賣掉。"},
    {"id": "years", "type": "choice",
     "options": [{"value": "0-3", "label": "3 年內"}, {"value": "3-5", "label": "3 到 5 年"},
                 {"value": "5-10", "label": "5 到 10 年"}, {"value": "10+", "label": "10 年以上"}],
     "text": "這筆錢最快什麼時候要用？",
     "help": "想想學費、結婚、買房的頭期款。股票大跌以後，可能要好幾年才漲回來。"},
    {"id": "loss", "type": "choice",
     "options": [{"value": 10, "label": "10%（10 萬元變 9 萬元）"}, {"value": 20, "label": "20%（10 萬元變 8 萬元）"},
                 {"value": 30, "label": "30%（10 萬元變 7 萬元）"}, {"value": 50, "label": "50%（10 萬元變 5 萬元）"}],
     "text": "投資的錢最多少掉多少，你還能照計畫走，不會急著賣掉？",
     "help": "想像打開帳戶看到那個數字的那一天。拿不定主意，就選比較小的。"},
]

_DEBT = "如果有沒繳清的信用卡費或信用貸款，先還清再投資。利息一定要付，股票不一定會賺。"


def _check(answers):
    if not isinstance(answers, dict):
        raise ValueError("請先回答 5 個問題。")
    clean = {}
    for q in QUESTIONS:
        key, value = q["id"], answers.get(q["id"])
        if value is None or value == "":
            raise ValueError(f"還有一題沒回答：{q['text']}")
        if q["type"] == "choice":
            if value not in [o["value"] for o in q["options"]]:
                raise ValueError(f"請從選項裡選一個：{q['text']}")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
                raise ValueError(f"請填數字：{q['text']}")
            if not q["min"] <= value <= q["max"]:
                raise ValueError(f"請填 0 到 {q['max']:,} 元之間的數字：{q['text']}")
            value = int(value)
        clean[key] = value
    return clean


CRASH = 58  # 加權指數收盤 2007-10-29 的 9,810 點到 2008-11-20 的 4,090 點


def make_plan(answers, etf):
    """etf 是 study.json 的 "etf"。

    worst_case：照計畫買滿一年後，0050 再跌一次過去最深的跌幅（pct）會少掉的錢（amount）。
    single_stock_max 只用現有存款算，不把還沒存到的錢算進去。
    """
    a = _check(answers)
    worst = etf["worst_drop_pct"]
    reasons = []
    if a["buffer"] == "no":
        reasons.append("你還沒有 6 個月的生活費。突然要用錢時，可能得在股票大跌時賣掉，所以先不買股票。")
    if a["years"] == "0-3":
        reasons.append("這筆錢 3 年內要用。股票大跌以後，3 年不一定漲得回來，所以先不買股票。")
    year = a["savings"] + a["monthly"] * 12
    if not reasons and year < 1000:
        reasons.append(f"存款加上一整年可以投資的錢是 {year:,} 元，不到 1,000 元。買這麼少，手續費占的比例太重，所以先存錢。")
    if reasons:
        return _save_first(a, worst, reasons)
    plan = _invest(a, etf, worst)
    invested = plan["lump_etf"] + plan["monthly_etf"] * 12
    if invested < 1000:  # 一年湊不到 1,000 元，連買 1 股都可能不夠
        need = -(-100_000 // plan["stock_pct"])
        first = _save_first(a, worst, [*plan["math"][:2], f"照這個比例，一整年只有 {invested:,} 元可以買 ETF，不到 1,000 元。買這麼少，手續費占的比例太重，所以先存錢。"])
        first["steps"][-1]["text"] = f"存到約 {need:,} 元，再回來重新回答這 5 題。"
        return first
    return plan


def _save_first(a, worst, math):
    savings, monthly = a["savings"], a["monthly"]
    year = savings + monthly * 12
    if monthly:
        math.append(f"存款 {savings:,} 元，加上每月 {monthly:,} 元存 12 個月，一年後是 {year:,} 元。")
    if a["buffer"] == "no":
        goal = "目標是 6 個月的生活費：存款除以你一個月的花費，滿 6 就夠了。"
        after = "存夠 6 個月的生活費以後，再回來重新回答這 5 題。"
    elif a["years"] == "0-3":
        goal = "這筆錢留在銀行，到時候才拿得出來。"
        after = "如果其中有一部分是 3 年內用不到的，只用那一部分的金額重新回答這 5 題。"
    else:
        goal = ""
        after = "存到 1,000 元以上，再回來重新回答這 5 題。"
    if monthly:
        save = f"每個月領到薪水，先把 {monthly:,} 元轉到另一個戶頭。一年後，連同現在的存款會有 {year:,} 元。{goal}"
    else:
        save = f"先記一個月的帳，找出每個月能固定留下多少錢，就算 500 元也可以。{goal}"
    return {
        "ready": False,
        "headline": "先存錢，股票先用假錢練習",
        "steps": [
            {"title": "先存錢", "text": save},
            {"title": "同時用假錢練習", "text": "練習頁有 10 萬元假錢，用的是真的股價。先買一次 0050，看看漲跌時自己的心情。"},
            {"title": "什麼時候再回來", "text": after},
        ],
        "stock_pct": 0, "keep_cash": savings, "monthly_etf": 0, "lump_etf": 0,
        "single_stock_max": 0, "stocks_max_pct": 0,
        "worst_case": {"pct": worst, "amount": 0},
        "math": math, "cautions": [_DEBT],
    }


def _invest(a, etf, worst):
    savings, monthly, loss = a["savings"], a["monthly"], a["loss"]
    share = loss * 100 / worst
    pct = min(100, int(share // 5 * 5))
    math = [f"過去 {etf['years']} 年，0050 從最高點往下，最多跌過 {worst:g}%（{etf['worst_from']} 到 {etf['worst_to']}）。"]
    if share >= 100:
        math.append(f"你能接受少 {loss}%。{loss} ÷ {worst:g} = {share:.1f}%，超過 100%，所以股票最多就是 100%。")
    else:
        math.append(f"你能接受少 {loss}%。{loss} ÷ {worst:g} = {share:.1f}%，往下取 5 的倍數，股票最多放 {pct}%。")
    if a["years"] == "3-5" and pct > 50:
        pct = 50
        math.append("這筆錢 3 到 5 年後就要用，大跌後可能來不及漲回來，所以股票最多放 50%。")

    lump, monthly_etf = savings * pct // 100, monthly * pct // 100
    keep, monthly_keep = savings - lump, monthly - monthly_etf
    one, group = (lump // 10, lump // 5) if lump >= 10_000 else (0, 0)  # 一檔不到 1,000 元的個股沒有意義
    # 金額小就少分幾次，免得每次都被收最低手續費
    months = min(12 if loss <= 20 else 6, max(1, lump // 1000))
    year = lump + monthly_etf * 12
    hurt = round(year * worst / 100)
    total = savings + monthly * 12

    steps = [{"title": "先用假錢買一次", "text": "到練習頁用假錢買 0050，看懂怎麼下單、要付多少費用，再用真錢。"}]
    if savings:
        math.append(f"存款 {savings:,} 元 × {pct}% = {lump:,} 元買 ETF" + (f"，剩下 {keep:,} 元留在銀行。" if keep else "。"))
    if monthly:
        math.append(f"每月 {monthly:,} 元 × {pct}% = {monthly_etf:,} 元買 ETF" + (f"，剩下 {monthly_keep:,} 元存銀行。" if monthly_keep else "。"))
    if monthly_etf:
        rest = f"另外 {monthly_keep:,} 元存銀行。" if monthly_keep else ""
        steps.append({"title": f"每月買 {monthly_etf:,} 元 ETF",
                      "text": f"每個月領到薪水後，用 {monthly_etf:,} 元買 0050 或 006208，選一檔就好。{rest}"
                              + ("金額不到 1,000 元，可以先存著，湊到約 1,000 元再買一次。" if monthly_etf < 1000 else "")})
    if lump:
        if months > 1:
            math.append(f"{lump:,} 元分 {months} 個月買，每個月約 {lump // months:,} 元。")
            how = (f"這 {lump:,} 元分 {months} 個月買同一檔 ETF，每個月約 {lump // months:,} 元。"
                   "過去一次全部買進，結果比較好的次數更多；分批只是避免剛好全部買在最高點。")
        else:
            how = f"這 {lump:,} 元不多，一次買完同一檔 ETF 就好，分太多次反而多付手續費。"
        steps.append({"title": "現有的存款慢慢放進去", "text": how})
    if keep:
        steps.append({"title": f"留 {keep:,} 元在銀行", "text": "這筆錢不買股票。股票大跌時，它不會跟著變少。"})
    math.append(f"買滿一年，放進股票的錢是 {year:,} 元。0050 再跌 {worst:g}% 的話，會少約 {hurt:,} 元。")
    math.append(f"那時你全部的錢是 {total:,} 元，少 {hurt:,} 元等於少 {hurt * 100 / total:.1f}%，沒有超過你選的 {loss}%。")
    crash = round(year * CRASH / 100)
    math.append(f"但是更早以前跌得更深：2007 到 2008 年，整個股市跌了約 {CRASH}%。再來一次的話，會少約 {crash:,} 元，等於少 {crash * 100 / total:.1f}%。")
    if one:
        math.append(f"個股（單一公司的股票）最多占 {lump:,} 元的兩成，合計 {group:,} 元；一檔最多一成，{one:,} 元。")
        limit = f"個股合計不超過 {group:,} 元，一檔不超過 {one:,} 元，用來代替一部分 ETF，不是另外再加錢。"
    else:
        limit = "等 ETF 存多了再考慮。個股合計最多占買股票的錢的兩成，一檔最多一成。"
    steps += [
        {"title": "個股最後再碰", "text": "先上完 8 堂課，也用假錢練過買和賣。" + limit},
        {"title": "一年檢查一次", "text": "每年，或是換工作、結婚、要買房時，回來重新回答這 5 題。"},
    ]

    cautions = [_DEBT, f"過去 {etf['years']} 年最多跌 {worst:g}%，不代表以後不會跌更多。2007 到 2008 年，整個股市跌過約 {CRASH}%。",
                "0050 裡台積電一家就占很大一部分。再另外買台積電，不會更分散。"]
    if 0 < monthly_etf < 1000 or 0 < lump < 1000:
        cautions.append("一次買不到 1,000 元時，最低手續費占的比例很重。可以先存著，湊到約 1,000 元再買一次。")

    parts = ([f"存款的 {pct}%"] if lump else []) + ([f"每月 {monthly_etf:,} 元"] if monthly_etf else [])
    return {
        "ready": True,
        "headline": "，".join(parts) + "，慢慢買進 ETF" + ("" if pct == 100 else "，其他留在銀行"),
        "steps": steps,
        "stock_pct": pct, "keep_cash": keep, "monthly_etf": monthly_etf, "lump_etf": lump,
        "single_stock_max": one, "stocks_max_pct": 20,
        "worst_case": {"pct": worst, "amount": hurt},
        "math": math, "cautions": cautions,
    }
