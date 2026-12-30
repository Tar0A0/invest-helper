"""教練：每天一句該做什麼、買賣講評、看一檔股票的 5 步（純計算，不碰網路與資料庫）。

每句話都由資料算出來；沒有資料就說沒有，不補猜的。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockmate.engine import ETF
from stockmate.market import INDEX, is_etf, sell_tax_rate
from stockmate.rules import AVOID, ENTER, FINDS, WAIT, money

BROAD = {ETF: "006208", "006208.TW": "0050"}  # 兩檔都照台灣 50 指數買，選一檔就好
START_LESSON = "what-is-stock"
BUSINESS = {  # 每個產業主要在做什麼
    "水泥工業": "生產水泥和混凝土", "食品工業": "生產食品和飲料", "塑膠工業": "生產塑膠原料和製品", "紡織纖維": "生產布料、纖維和衣服",
    "電機機械": "製造機器、馬達和零件", "電器電纜": "製造電線、電纜和電器", "玻璃陶瓷": "生產玻璃和陶瓷", "造紙工業": "生產紙張和紙箱",
    "鋼鐵工業": "生產鋼鐵和鋼製品", "橡膠工業": "生產輪胎和橡膠製品", "汽車工業": "製造或銷售汽車和零件", "建材營造": "蓋房子、賣房子和營造工程",
    "航運業": "用船或飛機運送貨物和旅客", "觀光餐旅": "經營飯店、餐廳和旅遊", "金融保險業": "經營銀行、保險或證券", "貿易百貨": "經營百貨、賣場或進出口買賣",
    "化學工業": "生產化學原料和製品", "生技醫療業": "做藥品、醫療器材或生物科技", "油電燃氣業": "供應油、電或瓦斯", "半導體業": "設計、製造或測試晶片",
    "電腦及週邊設備業": "做電腦、伺服器和相關設備", "光電業": "做面板、鏡頭或照明等產品", "通信網路業": "做網路設備或提供電信服務",
    "電子零組件業": "做電路板、連接器等電子零件", "電子通路業": "把電子零件賣給其他工廠", "資訊服務業": "做軟體和資訊系統",
    "其他電子業": "做其他類型的電子產品或代工", "文化創意業": "做影視、遊戲或出版等內容", "農業科技": "做農業相關的產品和技術",
    "綠能環保": "做再生能源或環保處理", "數位雲端": "做網路平台和雲端服務", "運動休閒": "做運動用品或休閒服務", "居家生活": "做家用品或居家服務"}


def when(day: str) -> str:
    return f"{int(day[5:7])} 月 {int(day[8:10])} 日"


def rise(pct: float, digits: int = 1) -> str:
    return "沒有漲跌" if round(abs(pct), digits) == 0 else f"{'漲' if pct > 0 else '跌'} {abs(pct):.{digits}f}%"


def etf_kind(symbol: str) -> str:
    """broad 整個市場、double 放大、inverse 反向、bond 債券、active 主動、other 其他；從代號最後一碼看。"""
    if symbol in BROAD:
        return "broad"
    return {"L": "double", "R": "inverse", "B": "bond", "U": "future", "A": "active", "D": "bond"}.get(symbol.split(".")[0][-1], "other")


ETF_RISK = {
    "double": "這是每天把漲跌放大 2 倍的 ETF，跌的時候也加倍，放久了結果會和指數差很多。新手不要買。",
    "inverse": "這是和市場反著走的 ETF，市場漲它就跌，放越久越容易賠。新手不要買。",
    "future": "這種 ETF 買的是原油、黃金這類商品的期貨合約，不是公司的股票，每次換約都會花成本。新手不要買。"}


# ------------------------------------------------------------ 今天要做什麼


def today_task(*, alerts: list[dict], plan: dict | None, lessons: list[dict], practiced: bool, buy_etf: bool, notes: list[dict],
               lesson_today: bool, practice_etf_date: str | None, breadth_text: str | None) -> dict:
    """只給一件事，照重要程度排。alerts 和 notes 是 {"title", "why", "label", "href"}。"""
    if alerts:
        return alerts[0]
    if plan is None:
        return {"title": "先回答 5 個問題", "why": "股伴會算出你每個月適合買多少 ETF、最多可能賠多少。大約 2 分鐘。", "label": "開始回答", "href": "#plan"}
    first = next((x for x in lessons if x["id"] == START_LESSON), lessons[0])
    if all(x["score"] is None for x in lessons):
        return {"title": f"上第 1 課：{first['title']}", "why": f"{first['goal']}大約 {first['minutes']} 分鐘。", "label": "開始上課", "href": f"#learn/{first['id']}"}
    if not practiced:
        return {"title": "用假錢買第一筆 0050", "why": "練習帳戶有 10 萬元假錢，用的是真的股價。買 1 股就好，看懂怎麼下單、要付多少費用。", "label": "去練習", "href": "#practice/0050.TW"}
    if buy_etf:
        amount = f"用 {plan['monthly_etf']:,} 元" if plan["monthly_etf"] else "用計畫裡這個月的那一筆錢"
        return {"title": "這個月的 ETF 買了嗎？", "why": f"照你的計畫，這個月{amount}買 0050 或 006208，選一檔就好。要在你的券商 App 裡下單，股伴不會替你買。這個提醒一個月只出現一天。",
                "label": "看我的計畫", "href": "#plan"}
    if notes:
        return notes[0]
    following = next(((i, x) for i, x in enumerate(lessons, 1) if x["score"] is None), None)
    if following and not lesson_today:
        i, x = following
        return {"title": f"有空的話，上第 {i} 課：{x['title']}", "why": f"{x['goal']}大約 {x['minutes']} 分鐘。今天不想上也沒關係，你的股票沒有要處理的事。", "label": "開始上課", "href": f"#learn/{x['id']}"}
    why = ["你的股票沒有跌到停損價，也沒有要處理的事。"]
    why.append("這個月該買的 ETF 已經提醒過了，下個月初再看就好。" if plan["ready"] else "你的計畫是先存錢，股票用假錢練習就好。")
    if practice_etf_date:
        why.append(f"示範帳戶下一次買 0050 大約在 {practice_etf_date}。")
    return {"title": "今天不用做任何事", "why": "".join(why) + (breadth_text and f"{breadth_text}，每天漲跌都很平常，不用跟著買賣。" or ""), "label": None, "href": None}


def breadth_text(up: int, down: int) -> str:
    if up == down:
        return "漲的和跌的公司一樣多"
    many, few = max(up, down), min(up, down)
    return f"{'漲的比跌的多' if up > down else '跌的比漲的多'}" + (f"，{many / few:.1f} 倍" if few else "")


# ------------------------------------------------------------ 自動找到的事

FOUND = {  # 名稱、是什麼意思、新手容易誤會的地方
    "volume": ("成交量突然變大", f"這一天買賣的股數，是平常（前 20 個交易日平均）的 {FINDS['volume']} 倍以上。", "有人大買，就有人大賣。量變大不代表會漲，先看當天是漲還是跌。"),
    "high": ("漲到一年來最高", "把股利也算進去，這一天收在最近一年最高的位置。", "之後可能再漲，也可能回頭跌。不要因為怕錯過就追著買。"),
    "low": ("跌到一年來最低", "把股利也算進去，這一天收在最近一年最低的位置。", "最低不等於便宜，之後還可能更低。"),
    "buying": ("大機構連續買進", f"外資和國內基金合起來，連續 {FINDS['days']} 個交易日以上買的比賣的多，而且占成交量 {FINDS['share']:.0%} 以上。", "這是已經買完的紀錄，明天也可能改成賣，不用跟著買。"),
    "selling": ("大機構連續賣出", f"外資和國內基金合起來，連續 {FINDS['days']} 個交易日以上賣的比買的多，而且占成交量 {FINDS['share']:.0%} 以上。", "賣出的原因很多，不一定是公司出問題。"),
    "warned": ("現在被列為注意或處置股票", "交易所發現這些股票最近的買賣不太正常。", "還沒買的先不要買。處置股票的買賣會受限制，想賣時不一定能馬上賣掉。"),
}


def find_text(key: str, value: Any) -> str:
    if key == "volume":
        return f"平常的 {value} 倍"
    if key in ("buying", "selling"):
        return f"連續 {value[0]} 天，占成交量 {value[1]}%"
    return {"notice": "注意股票", "punish": "處置股票"}[value] if key == "warned" else ""


# ------------------------------------------------------------ 買賣講評


def review_trade(t: dict, before: dict, *, name: str, prices: dict[str, float], plan: dict | None, warning: str | None, past5: float | None, verdict: str | None) -> dict:
    """我的每一筆買賣：哪裡做得好、哪裡要小心。before 是成交前的帳戶，prices 是帳戶裡每一檔的現價。"""
    good, risk = [], []
    symbol, value = t["symbol"], t["price"] * t["shares"]
    single, held = not is_etf(symbol), before["positions"].get(symbol)
    worth = before["cash"] + sum(p["shares"] * prices.get(s, p["avg"]) for s, p in before["positions"].items())
    if t["side"] == "buy":
        mine = value + (held["shares"] * t["price"] if held else 0)
        others = {s: p["shares"] * prices.get(s, p["avg"]) for s, p in before["positions"].items() if s != symbol}
        weight = mine / worth * 100
        if single:
            if weight > 10.05:
                over = min(t["shares"], int((mine - worth * 0.1) / t["price"]) + 1)
                risk.append(f"{name}占了你總資金的 {weight:.0f}%。只買一家公司最多放一成，它出事才不會傷太重。" + (f"這次少買 {over:,} 股就剛好。" if over < t["shares"] else "這次先不加買就好。"))
            else:
                good.append(f"{name}只占總資金的 {weight:.1f}%，就算看錯，也不會傷太重。")
            stocks = (mine + sum(v for s, v in others.items() if not is_etf(s))) / worth * 100
            if stocks > 20.05:
                risk.append(f"單一公司的股票加起來占了 {stocks:.0f}%。股伴的建議是合計最多兩成，其他放一次買很多家公司的 ETF。")
            if t.get("stop"):
                good.append(f"停損價已經替你記好：{money(t['stop'])} 元。跌到那裡就賣，小賠不會變大賠。")
        elif symbol in BROAD:
            good.append("你買的是一次包含 50 家公司的 ETF，一家公司出事，只會傷到一小部分。")
        elif risky := ETF_RISK.get(etf_kind(symbol)):
            risk.append(risky)
        if warning:
            risk.append("這檔正在注意股票的名單上，表示交易所發現它最近的買賣不太正常。新手先不要碰。" if warning == "notice"
                        else "這檔是處置股票，交易所正在限制它的買賣，想賣的時候不一定賣得掉。新手先不要碰。")
        if past5 is not None and past5 >= 8:
            risk.append(f"買進前一個星期，它已經漲了 {past5:.1f}%。看到大漲才追著買，比較容易買在高點。")
        if single and verdict == AVOID:
            risk.append("買的時候，股伴對它的判斷是「先不要買」。用假錢試沒關係，用真錢時先看完 5 個步驟再決定。")
        if single and held and t["price"] < held["avg"] * 0.97:
            risk.append(f"你原本平均一股 {money(held['avg'])} 元買的，跌了又再買，這叫攤平。如果是公司變差才跌，會越賠越多。")
        invested = (mine + sum(others.values())) / worth * 100
        if plan and plan["ready"] and invested > plan["stock_pct"] + 5:
            risk.append(f"買完以後，總資金有 {invested:.0f}% 在股票裡，比你計畫的 {plan['stock_pct']}% 多。用真錢時要留在計畫以內。")
    else:
        got = value - t["fee"] - t["tax"]
        gain = got - held["cost"] * t["shares"] / held["shares"]
        days = (date.fromisoformat(t["day"]) - date.fromisoformat(held["since"])).days
        result = f"{'賺' if gain >= 0 else '賠'} {abs(gain):,.0f} 元"
        stop = held["stop"]
        if single and stop and t["price"] <= stop:
            if t["price"] >= stop * 0.97:
                good.append(f"跌到停損價 {money(stop)} 元就照計畫賣，沒有等它漲回來。這筆扣掉費用和稅，{result}。")
            else:
                risk.append(f"停損價是 {money(stop)} 元，你賣在 {money(t['price'])} 元，晚了一步，多賠了一些。下次跌到停損價那天就賣。")
        elif gain >= 0:
            good.append(f"扣掉費用和稅以後，這筆{result}。")
        elif single and stop:
            risk.append(f"還沒跌到停損價 {money(stop)} 元就賣了，這筆{result}。當初買的理由如果還在，照計畫等就好。")
        if not single and gain < 0:
            risk.append(f"這筆{result}。每月買 ETF 是放很多年的計畫，除非要用錢或計畫變了，跌的時候不用賣。")
        if days < 30:
            risk.append(f"從買進到賣出只有 {days} 天。每買賣一次都要付手續費和稅，次數越多，付掉的越多。")
    if value < 1000:
        cost = (t["fee"] + t["tax"]) / value * 100
        risk.append(f"這筆只有 {value:,.0f} 元，費用占了 {cost:.1f}%。練習沒關係，用真錢時一次約 1,000 元以上比較划算。")
    if not good and not risk:
        good.append("這筆沒有發現問題。記得寫下當初為什麼買賣，之後回頭看才學得到東西。")
    return {"good": good, "risk": risk}


# ------------------------------------------------------------ 看一檔股票的 5 步


def fact(label: str, value: str, note: str = "", tone: str = "plain") -> dict:
    return {"label": label, "value": value, "note": note, "tone": tone}


def step(key: str, title: str, verdict_text: str, facts: list[dict], text: str) -> dict:
    return {"key": key, "title": title, "verdict_text": verdict_text, "facts": facts, "text": text}


def steps(d: dict) -> list[dict]:
    """d 是 service.stock 整理好的資料：name, symbol, kind, industry, close, turnover, rank, yearly（近一年配息）, eps, valuation, revenue, past, forecast, ..."""
    return [_what(d), _earn(d), _price(d), _move(d), _decide(d)]


def _traded(d: dict) -> dict:
    t = d["turnover"]
    if t is None:
        return fact("每天成交", "還沒有資料", "上市不久，先觀察一陣子。")
    value = f"約 {t / 1e8:,.1f} 億元" if t >= 1e8 else f"約 {t / 1e4:,.0f} 萬元"
    rank = f"成交金額在 {d['rank'][1]:,} 檔股票和 ETF 裡排第 {d['rank'][0]:,}。" if d.get("rank") else ""
    return fact("最近每天成交", value, rank + ("買賣的人夠多，想賣通常賣得掉。" if t >= 3e7 else "買賣的人很少，急著賣時可能要賣得比較便宜。"), "good" if t >= 3e7 else "bad")


def _what(d: dict) -> dict:
    name, symbol = d["name"], d["symbol"]
    if d["kind"] == "index":
        return step("what", "這是什麼", "全部上市股票合起來的分數，不能直接買", [
            fact("代表什麼", "上市公司整體的漲跌", "公司越大，影響越多。台積電漲跌，指數就跟著動。"),
            fact("想買整個市場", "買 0050 或 006208", "它們一次買進台灣最大的 50 家公司，漲跌和這個指數很接近。")],
            "新聞說的「大盤」就是它。它告訴你整個股市今天好不好，不代表你買的那一檔。")
    if d["kind"] == "etf":
        kind = etf_kind(symbol)
        facts = [fact("ETF 是什麼", "一籃子股票或債券", "基金公司先買好一籃子，你買 1 股，就等於每一樣都買了一點點。")]
        if kind == "broad":
            head = "一次買進台灣最大的 50 家上市公司"
            facts.append(fact("裡面有什麼", "50 家公司的股票", "不是每家都買一樣多，台積電一家就占一半以上，所以它大跌時，這檔也會跟著跌。"))
            text = f"{symbol.split('.')[0]} 和 {BROAD[symbol]} 照同一份 50 家公司的名單買，選一檔就好，兩檔都買不會更分散。"
        else:
            head = {"double": "把每天的漲跌放大的 ETF，風險很高", "inverse": "和市場反著走的 ETF，風險很高", "future": "買商品期貨的 ETF，風險很高",
                    "bond": "買債券的 ETF，不是買股票", "active": "由基金經理人挑股票的 ETF"}.get(kind, "一次買進很多檔的 ETF，內容要先查清楚")
            facts.append(fact("裡面有什麼", "要到基金公司的網站查", "股伴沒有這檔的成分清單。查「前十大成分」，看看錢都放在哪裡。"))
            text = ETF_RISK.get(kind) or {"bond": "債券是借錢給政府或公司，賺的是利息。利率上升時，債券 ETF 也會跌。買國外債券還會受匯率影響。",
                                          "active": "它賺不賺錢，要看經理人挑得準不準，收的管理費通常也比較高。"}.get(kind, "說得出這檔 ETF 照什麼規則挑股票，再考慮要不要買。")
        return step("what", "這是什麼", head, facts + [_traded(d)], text)
    does = BUSINESS.get(d["industry"])
    listed = "上市" if symbol.endswith(".TW") else "上櫃"
    facts = [fact("做哪一行", d["industry"], f"這一行的公司主要是{does}。" if does else "這一類的公司做的事情差很多，要到公司網站查。")] if d["industry"] else []
    facts += [fact("在哪裡買賣", f"{listed}股票", "在證券交易所買賣，大公司多半在這裡。" if listed == "上市" else "在櫃買中心買賣，公司規模通常比較小。用同一個券商 App 就能買。"), _traded(d)]
    return step("what", "這是什麼公司", f"{name}是{d['industry'] if d['industry'] not in (None, '其他') else ''}的{listed}公司" if d["industry"] else f"{name}是一家{listed}公司", facts,
                "先試著用一句話說出它賣什麼、賣給誰。說不出來就先不要買，可以到公司網站看介紹。")


def _dividend(d: dict) -> dict | None:
    if d["yearly"] is None:
        return None
    if not d["yearly"]:
        return fact("最近一年發的現金", "沒有", "這一年沒有發現金股利。")
    return fact("最近一年發的現金", f"每股 {money(d['yearly'])} 元", f"照現在的股價，每 100 元約拿到 {d['yearly'] / d['close'] * 100:.1f} 元。發現金那天股價會跟著扣掉，不是白拿的。")


def _earn(d: dict) -> dict:
    if d["kind"] != "stock":
        year = d["past"].get("250")
        facts = [fact("過去一年", rise(year), "已經把發出來的股利算進去。", "good" if year > 0 else "bad")] if year is not None else []
        if d["kind"] == "etf" and (paid := _dividend(d)):
            facts.append(paid)
        if d.get("avg_year") is not None:
            facts.append(fact(f"過去 {d['years']:.0f} 年平均一年", rise(d["avg_year"]), "這是過去的結果，以後可能比較少，也可能賠。"))
        if d["past"].get("worst_drop_pct") is not None:
            facts.append(fact("最慘的時候", f"從最高點跌掉 {d['past']['worst_drop_pct']:.0f}%", f"資料從 {d['first'][:4]} 年開始算。以後可能跌得更多。", "bad"))
        if d["kind"] == "etf":
            return step("earn", "有沒有賺錢", "ETF 自己不做生意，靠裡面的東西賺錢或發利息", facts, "所以不用看它的營收，要看它過去漲跌多少，和跌得最慘的時候你撐不撐得住。")
        return step("earn", "有沒有賺錢", "指數不是公司，沒有營收和獲利", facts, "它的長期漲跌，反映的是整體上市公司賺不賺錢。")
    facts, good, bad = [], 0, 0
    if d["revenue3"] is not None:
        up = d["revenue3"] > 0
        good, bad = good + up, bad + (not up)
        facts.append(fact("最近 3 個月的營收", f"比去年{'多' if up else '少'} {abs(d['revenue3']):.1f}%", "營收是賣東西收到的錢，還沒扣掉成本。和去年同月比，才不會被淡季旺季騙到。", "good" if up else "bad"))
    if len(d["eps"]) >= 4:
        now, before = sum(d["eps"][-4:]), sum(d["eps"][-8:-4]) if len(d["eps"]) >= 8 else None
        change = f"再前一年是 {money(before)} 元。" if before is not None else ""
        profit = now > 0
        good, bad = good + profit, bad + (not profit)
        facts.append(fact("最近四季，每股賺多少", f"{money(now)} 元" if profit else f"賠 {money(-now)} 元", f"公司賺的錢平均分到每一股，叫每股盈餘。{change}", "good" if profit and (before is None or now >= before) else "bad"))
    elif d["valuation"]:
        profit = bool(d["valuation"][0])
        good, bad = good + profit, bad + (not profit)
        facts.append(fact("最近一年", "有賺錢" if profit else "沒有賺錢", "從交易所公布的本益比看出來的。" if profit else "交易所沒有公布它的本益比，表示最近四季合計沒有賺錢。", "good" if profit else "bad"))
    if paid := _dividend(d):
        facts.append(paid)
    profit = facts and (sum(d["eps"][-4:]) > 0 if len(d["eps"]) >= 4 else bool(d["valuation"] and d["valuation"][0]))
    if not good and not bad:
        head = "還沒有這家公司的營收和獲利資料"
    elif len(d["eps"]) < 4 and not d["valuation"]:
        head = "生意比去年好，賺不賺錢還沒有資料" if d["revenue3"] > 0 else "生意比去年差，賺不賺錢還沒有資料"
    elif not profit:
        head = "最近一年沒有賺錢" + ("，不過生意比去年多" if (d["revenue3"] or 0) > 0 else "")
    elif d["revenue3"] is None:
        head = "最近一年有賺錢"
    else:
        head = "有賺錢，生意也比去年好" if d["revenue3"] > 0 else "有賺錢，但最近的生意比去年差"
    return step("earn", "有沒有賺錢", head, facts, "資料還在補，晚一點再打開看看。" if not good and not bad else "賣得多不一定賺得多，所以兩個都要看。公司現在賺錢，也不保證股價會漲。")


def _price(d: dict) -> dict:
    high, facts = d["year_high"], []
    from_high = (d["close"] / high - 1) * 100 if high else None
    if from_high is not None:
        facts.append(fact("和一年內最高點比", "就在最高點附近" if from_high > -1 else f"低 {abs(from_high):.1f}%", "跌很多不代表便宜，漲很多也不代表一定會跌。"))
    if d["kind"] == "index":
        return step("price", "貴不貴", "指數沒有便宜或貴的標準答案", facts, "沒有人能每次都猜中低點。每個月固定買 ETF，就不用猜現在貴不貴。")
    if d["kind"] == "etf":
        tax = sell_tax_rate(d["symbol"]) * 100
        facts.append(fact("買賣一次的費用", "手續費 0.1425%", f"買和賣各付一次，很多券商有折扣。賣的時候{'不用付稅' if not tax else f'再付 {tax:g}% 的稅，股票要付 0.3%'}。"))
        facts.append(fact("每年的管理費", "已經算在股價裡", "基金公司會從這檔 ETF 裡自動扣，你不會另外收到帳單。各檔收的不一樣，可以到基金公司的網站查。"))
        return step("price", "貴不貴", "ETF 不用猜貴不貴，要看費用高不高", facts, "每個月固定買，貴的時候買到的股數少，便宜的時候買到的多，不用猜哪一天最便宜。" if etf_kind(d["symbol"]) in ("broad", "other") else "先確定自己懂它買什麼，再看費用。")
    v = d["valuation"]
    if not v:
        return step("price", "貴不貴", "還沒有本益比的資料，先不能判斷", facts, "本益比是股價除以公司一年替每股賺的錢，用來看買得貴不貴。")
    if not v[0]:
        return step("price", "貴不貴", "最近一年沒有賺錢，不能用本益比看貴不貴", facts, "公司賠錢時，股價靠的是大家對以後的期待，猜錯時會跌得很快。新手先避開。")
    facts.insert(0, fact("本益比", f"{v[0]:.1f} 倍", f"股價是公司一年替每股賺的錢的 {v[0]:.1f} 倍。倍數越高，買得越貴。", "good" if v[0] <= 20 else "bad"))
    head = f"股價是一年獲利的 {v[0]:.0f} 倍，" + ("不算貴" if v[0] <= 20 else "偏貴")
    if d["per_rank"] is not None:
        share, years = d["per_rank"]
        level = "偏貴" if share >= 70 else "偏便宜" if share <= 30 else "不貴也不便宜"
        facts.insert(1, fact("和自己的過去比", level, f"過去 {years} 年裡，有 {share:.0f}% 的日子，倍數比現在低。", "bad" if share >= 70 else "good" if share <= 30 else "plain"))
        head = f"和自己過去 {years} 年比，現在{level}" + (f"，但股價是一年獲利的 {v[0]:.0f} 倍，還是要小心" if v[0] > 20 and share < 70 else "")
    if v[2] is not None and d["yearly"] is None:  # 第 2 步已經用實際發的現金算過，兩種算法數字不同會看不懂
        facts.append(fact("殖利率", f"{v[2]:.1f}%", f"照最近一年發的現金股利，每 100 元股票一年約拿到 {v[2]:.1f} 元。"))
    return step("price", "貴不貴", head, facts, "貴不代表會跌，便宜也不代表會漲。公司的獲利變了，倍數也會跟著變。")


def _move(d: dict) -> dict:
    past, e = d["past"], next((x for x in d["forecast"] if x["days"] == 20), None)
    facts = [fact(f"最近{t}", rise(past[k]), "", "good" if past[k] > 0 else "bad" if past[k] < 0 else "plain") for k, t in (("5", "一週"), ("20", "一個月"), ("60", "三個月"), ("250", "一年")) if past.get(k) is not None]
    head = f"最近一個月{rise(past['20'])}" if past.get("20") is not None else "上市不久，股價紀錄還很短"
    if not e:
        return step("move", "漲跌分析", f"{head}，資料還不夠估計之後的漲跌", facts, "至少要有 60 個交易日的股價，才看得出平常怎麼震盪。")
    lean = "漲跌的機會差不多" if 45 <= e["up_pct"] <= 55 else f"上漲的機會大約 {e['up_pct']}%"
    return step("move", "漲跌分析", f"{head}。估計一個月後{lean}" + ("" if e["trusted"] else "，僅供參考"), facts,
                "估計是用過去的資料算出來的，不是保證。遇到新的消息，股價可能跑到範圍外面。")


def _decide(d: dict) -> dict:
    """結論第一句一定以「適合買」「現在不適合買」或「不適合」開頭，原因放後面。看股票第 5 步、問股伴和 AI 都用這一句。"""
    plan, title, facts = d["plan"], "能不能買、買多少、何時賣", []
    if d["kind"] == "index":
        return step("decide", title, "不適合買：指數不能直接買，想買整個市場就看 0050", [fact("可以怎麼做", "每個月買 0050 或 006208", "選一檔就好。")], "0050 裡是台灣最大的 50 家公司，漲跌和指數很接近。")
    if d["exdate"]:
        x = d["exdate"]
        facts.append(fact("快要除權息了", when(x["day"]), "那天股價會先扣掉要發的股利或股票，看起來像下跌，不是賠錢。" + (f"每股發 {money(x['cash'])} 元現金。" if x["cash"] else "")))
    if d["warning"]:
        return step("decide", title, "不適合買：交易所正在警告這一檔", facts, "它最近的買賣不太正常，或是買賣受到限制。新手等警告結束，看清楚原因再說。")
    if d["kind"] == "etf":
        kind = etf_kind(d["symbol"])
        if risky := ETF_RISK.get(kind):
            return step("decide", title, "不適合買：新手不要買這種 ETF", facts, risky + "想買 ETF，先從 0050 或 006208 開始。")
        if kind != "broad":
            return step("decide", title, "現在不適合買：先弄清楚裡面買什麼再說", facts + [fact("新手可以先看", "0050 或 006208", "它們一次買進台灣最大的 50 家公司，內容最單純。")],
                        "股伴的計畫只用 0050 和 006208。其他 ETF 的規則和風險都不一樣，沒有替你檢驗過。")
        if plan is None:
            return step("decide", title, "適合買，但要每個月固定買，不要一次全押", facts + [fact("現在可以做的", "用假錢買 1 股", "先看懂怎麼下單、要付多少費用。")], "下面有一項符合，就不適合買：沒有 6 個月的生活費、這筆錢 3 年內要用、跌三成會急著賣。每個月買多少，到「我的計畫」回答 5 個問題就會算好。")
        if not plan["ready"]:
            return step("decide", title, "現在不適合買：照你的計畫，先存錢，用假錢練習就好", facts + [fact("現在可以做的", "用假錢買", "計畫準備好以前，不用真錢買。")], "先把生活費存夠，或等這筆錢三年內用不到了，再回來重新算一次計畫。")
        amount = f"每月 {plan['monthly_etf']:,} 元" if plan["monthly_etf"] else f"總共 {plan['lump_etf']:,} 元，照計畫分批"
        return step("decide", title, "適合買：照你的計畫，每個月固定買，不要一次全押", facts + [
            fact("買多少", amount, "0050 和 006208 選一檔就好，不用管今天漲還是跌。", "good"),
            fact("什麼時候賣", "要用錢，或計畫變了", "不用設停損價。跌的時候照計畫繼續買，所以每月金額要選一個跌了也付得起的數字。")],
            f"它一樣會大跌，過去最多跌掉 {plan['worst_case']['pct']:g}%。照計畫放進去的錢，跌的時候才撐得住。")
    missing = [c["title"] for c in d["checks"] if not c["ok"]]
    if d["held"]:
        h = d["held"]
        facts.append(fact("你用真錢買的", f"一股 {money(h['price'])} 元", h["rights"] or (f"跌到 {money(h['stop'])} 元就照計畫賣，還沒跌到就先不用動。" if h["stop"] else "")))
    if plan and plan["ready"] and plan["single_stock_max"]:
        facts.append(fact("照你的計畫", f"一家公司最多 {plan['single_stock_max']:,} 元", "這是你準備放在股市的錢的一成。和「最多放多少錢」比，照比較少的那個。先買 ETF，最後才考慮單一公司的股票。"))
    if d["verdict"] is None:
        return step("decide", title, "現在不適合買：上市太短，股伴還不能判斷", facts, "至少要有 140 個交易日的股價，才看得出長期的走勢。新手先看別檔。")
    if d["verdict"] == AVOID:
        thin = any(c["key"] == "liquid" and not c["ok"] for c in d["checks"])
        return step("decide", title, "現在不適合買：" + ("買賣的人太少" if thin else "半年來的走勢往下"), facts,
                    "想急著賣時，可能沒有人接手。" if thin else "下跌的股票看起來便宜，常常會更便宜。等走勢轉好再看。")
    if d["verdict"] == WAIT:
        return step("decide", title, f"現在不適合買：還有 {len(missing)} 個條件沒達到", facts, f"還沒達到的是：{'、'.join(missing)}。每一個都達到，才算可以考慮。不買也是一種決定。")
    if d["learning_only"]:
        return step("decide", title, "不適合用真錢買：條件都達到了，但只適合用假錢練習", facts, "用過去 10 年的資料檢驗，照這些條件買單一公司，沒有贏過只買 0050。所以拿它來學怎麼看股票，不建議用真錢照著買。")
    return step("decide", title, "適合買：條件都達到了，金額照計畫", facts, "條件達到不代表一定會漲。買之前先寫下：為什麼買、最多花多少錢、跌到多少就賣。")


def against(forecast: list[dict], confidence: list[dict], drops: dict) -> list[str]:
    """0050 為什麼可能不漲：估計多半是漲，所以反面的事實要放在旁邊。每一句都照數字寫，不給 AI 自由發揮。"""
    out, month = [], next((c for c in confidence if c["days"] == 20), None)
    if month and (worst := month["worst"]):
        out.append(f"每次都猜一個月後會漲，在最差的 {worst['year']} 年，100 次只對 {worst['pct']} 次。")
    now, index = drops["etf"]["now_pct"], drops["index"]
    if now is not None and now <= -10:
        depth = "20" if now <= -20 else "10"
        d = index["drops"][depth]["250"]
        out.append(f"現在比最近一年的最高點低 {-now:g}%，但跌很多不代表跌完了。大盤從 {index['from']} 年到現在，跌 {depth}% 後買進、放一年，{d['times']} 次有 {d['times'] - d['up']} 次沒有漲，最差的一次又跌 {-d['worst_pct']:g}%。")
    if e := next((e for e in forecast if e["days"] == 20), None):
        out.append(f"一個月後就算{rise(e['low_pct'], 0)}，也還在這次估計的範圍裡，而且可能跌更多。")
    out.append("台積電一家就占 0050 的一半以上，它大跌時，0050 也會跟著跌。")
    return out


def drops_text(drops: dict) -> str:
    """跌很多以後買有沒有比較好，給 AI 回答用；0050 和大盤一定一起說，只說 0050 會太樂觀。"""
    def told(name: str, d: dict) -> str:
        x, usual = d["drops"]["20"]["250"], d["any"]["250"]
        if not x["times"]:
            return f"{name}還沒有跌 20% 後又過了一年的紀錄"
        return f"{name}從 {d['from']} 年起，比最近一年最高點跌 20% 後買進、放一年，{x['times']} 次漲 {x['up']} 次，最差的一次{rise(x['worst_pct'], 0)}；任何一天買，100 次漲 {usual['up_pct']} 次"
    return f"跌很多以後買有沒有比較好：次數太少，看不出來，不能只因為跌多了就買或加碼，能不能買還是照「結論」。{told('0050 ', drops['etf'])}。{told('整個股市', drops['index'])}"


LABELS = {ENTER: "條件都達到了", WAIT: "先等等", AVOID: "先不要買"}


def changed_verdict(before: str | None, now: str | None) -> str | None:
    return f"股伴的判斷從「{LABELS[before]}」變成「{LABELS[now]}」" if before and now and before != now else None


def changed_estimate(before: float | None, now: float | None) -> str | None:
    """一個月後的估計從漲變跌，或從跌變漲。"""
    if before is None or now is None or (before > 0) == (now > 0) or max(abs(before), abs(now)) < 0.1:
        return None
    return f"一個月後的估計從{rise(before)}變成{rise(now)}"
