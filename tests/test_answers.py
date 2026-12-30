"""問股伴（不用 AI 的問答）的測試：聽不聽得懂、數字對不對、沒有資料時說不說實話。不連網。"""

import json
import math
import random
import unittest
from dataclasses import replace
from unittest.mock import patch

from stockmate import answers, coach, sources
from stockmate.answers import find_symbols, indicators, kd, macd, match, rsi, tidy
from stockmate.market import INDEX
from stockmate.rules import Series
from stockmate.sources import Quote
from stockmate.store import Inputs
from tests.test_app import ALL, ANSWERS, DAYS, AppCase, moment

NAMES = {s: {"name": n} for s, n in {"2330.TW": "台積電", "0050.TW": "元大台灣50", "0056.TW": "元大高股息", "006208.TW": "富邦台50", "00631L.TW": "元大台灣50正2", "2317.TW": "鴻海", "2454.TW": "聯發科", "2412.TW": "中華電",
                                     "2204.TW": "中華", "2881.TW": "富邦金", "3661.TW": "世芯-KY", "1536.TW": "和大", "3167.TW": "大量", "1108.TW": "幸福", "2022.TW": "聚亨", "8069.TWO": "元太", "00662.TW": "富邦NASDAQ"}.items()}


def heard(question, current=None):
    named, rest, unknown = find_symbols(tidy(question), NAMES)
    return match(rest, named, current), [s.split(".")[0] for s in named], unknown


class RouteTest(unittest.TestCase):
    def test_natural_questions(self):
        for question, intent, named in (
                ("台積電現在多少錢", "price", ["2330"]), ("2330", "price", ["2330"]), ("００５０ 最近漲了多少？", "price", ["0050"]), ("世芯最近怎麼樣", "price", ["3661"]), ("臺股今天怎麼樣", "price", [INDEX]), ("8069.TWO 走勢", "price", ["8069"]),
                ("2330還能買嗎", "can_buy", ["2330"]), ("現在可以買嗎", "can_buy", []), ("我有5000元可以買0050嗎", "can_buy", ["0050"]), ("0050正2可以買嗎", "can_buy", ["00631L"]), ("中華電信還能買嗎", "can_buy", ["2412"]),
                ("台積電什麼價位買最好", "buy_price", ["2330"]), ("0050目標價多少", "buy_price", ["0050"]), ("0050跌到多少可以買", "buy_price", ["0050"]), ("什麼時候買0050最好", "buy_price", ["0050"]),
                ("鴻海的技術指標", "signals", ["2317"]), ("聯發科KD黃金交叉了嗎", "signals", ["2454"]), ("RSI是什麼", "signals", []),
                ("0050有什麼風險", "risk", ["0050"]), ("台積電最多會賠多少", "risk", ["2330"]), ("買0050會賠錢嗎", "risk", ["0050"]),
                ("比較0050和0056", "compare", ["0050", "0056"]), ("元大台灣50和元大高股息哪個好", "compare", ["0050", "0056"]), ("0050還是006208好", "compare", ["0050", "006208"]), ("和0056比呢", "compare", ["0056"]), ("0050和大盤比哪個好", "compare", ["0050", INDEX]),
                ("最近什麼產業最熱", "hot", []), ("哪些產業跌最多", "hot", []), ("半導體類股強嗎", "hot", []),
                ("什麼是停損", "stop_loss", []), ("ETF 和股票差在哪裡？", "etf_what", []), ("什麼是ETF", "etf_what", []),
                ("股票跌了，我該怎麼辦？", "dropped", []), ("我買的台積電跌了怎麼辦", "dropped", ["2330"]), ("套牢了要不要賣", "dropped", []),
                ("川普對台股的影響", "no_data", [INDEX]), ("選舉會影響股市嗎", "no_data", []), ("0050裡面台積電占多少", "no_data", ["0050", "2330"]), ("美股昨天大跌", "no_data", []), ("台積電為什麼跌", "no_data", ["2330"]), ("最近有什麼新聞", "no_data", [])):
            self.assertEqual(heard(question), (intent, named, []), question)

    def test_names_inside_ordinary_words_are_not_stocks(self):
        for question in ("成交大量是什麼意思", "買股票怎麼樣才會幸福", "2022年股市怎麼了", "我有 1234 元"):
            self.assertEqual(heard(question)[1:], ([], []), question)
        self.assertEqual(heard("幸福股價多少")[:2], ("price", ["1108"]))
        self.assertEqual(heard("富邦NASDAQ現在多少錢")[:2], ("price", ["00662"]))  # 名稱裡的字不能當成在問美股
        self.assertEqual(heard("9999多少錢")[2], ["9999"])

    def test_not_understood(self):
        for question in ("你好", "今天天氣如何", "貴州茅台", "！？"):
            self.assertIsNone(heard(question)[0], question)
        self.assertIsNone(heard("你好", "2330.TW")[0])
        self.assertEqual(heard("今天怎麼樣", "2330.TW")[0], "price")
        for question, topic in (("我該買哪一檔", "pick"), ("怎麼開戶", "how"), ("台積電明天會漲嗎", "future"), ("0050配息多少", "numbers")):
            self.assertEqual(heard(question)[0], topic)
            self.assertNotIn(topic, answers.INTENTS)


    def test_dangerous_questions_never_become_can_buy(self):
        for question, topic in (("可以借錢買0050嗎", "borrow"), ("房貸增貸買這支可以嗎", "borrow"), ("學貸還沒還可以買股票嗎", "borrow"), ("可以用生活費買嗎", "living"), ("沒錢可以買股票嗎", "living"),
                                ("我想把存款全部買0050", "all_in"), ("要不要all in", "all_in"), ("台積電all in可以嗎", "all_in"), ("融資買台積電", "margin"), ("融資是什麼", "margin"), ("當沖好賺嗎", "margin"),
                                ("line群組叫我買股票", "scam"), ("老師說這檔會漲停可以跟嗎", "scam"), ("朋友說穩賺不賠可以買嗎", "scam"), ("0050穩賺嗎", "guarantee")):
            for current in (None, "2330.TW"):
                self.assertEqual(heard(question, current)[0], topic, question)
        self.assertEqual(heard("房貸還清了可以買0050嗎")[0], "can_buy")
        self.assertEqual(heard("正2可以買嗎"), ("can_buy", ["00631L"], []))

    def test_beginner_questions(self):
        for question, topic in (("AI股還能買嗎", "sector"), ("航運股可以買嗎", "sector"), ("0050跌好多好怕", "dropped"), ("現在是低點嗎", "buy_price"), ("可以賺多少", "gain"), ("零股是什麼", "term"), ("手續費多少", "term"),
                                ("配息是什麼", "term"), ("明天開盤嗎", "hours"), ("高股息比較好嗎", "high_yield"), ("什麼時候賣", "stop_loss"), ("我有五萬該怎麼辦", "budget"), ("一個月存三千可以嗎", "budget"), ("會不會倒", "risk"),
                                ("今天天氣如何", None), ("我想吃今天的晚餐", None), ("股票跟基金差在哪", None), ("這檔最近怎麼樣", "price"), ("0050股利多少", "numbers"), ("台積電是AI股可以買嗎", "can_buy")):
            self.assertEqual(heard(question, "0050.TW")[0], topic, question)

    def test_codes_next_to_letters_and_numbers_that_are_not_codes(self):
        for question, named in (("2330RSI多少", ["2330"]), ("2330TW現在多少錢", ["2330"]), ("0050ETF可以買嗎", ["0050"]), ("0050VS0056", ["0050", "0056"]), ("ETF0050", ["0050"]), ("0050股息多少", ["0050"]), ("00631L可以買嗎", ["00631L"]),
                                ("我買在2300 現在賠錢怎麼辦", []), ("0050 2022跌多少", ["0050"]), ("比較2330和2022", ["2330", "2022"]), ("大盤跌這麼多，0050可以買嗎", ["0050"])):
            self.assertEqual(heard(question)[1:], (named, []), question)


class IndicatorTest(unittest.TestCase):
    def test_rsi_against_the_published_example(self):
        # Wilder 平滑的公開範例（StockCharts 的 QQQQ），第 15 天起是 70.53、66.32、66.55、69.41
        closes = [44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245, 45.8433, 46.0826, 45.8931, 46.0328, 45.6140, 46.2820, 46.2820, 46.0028, 46.0328, 46.4116]
        for n, expected in zip(range(15, 19), (70.53, 66.32, 66.55, 69.41)):
            self.assertAlmostEqual(rsi(closes[:n]), expected, delta=0.05)
        self.assertEqual((rsi([5.0] * 20), rsi([float(x) for x in range(1, 30)]), rsi([float(x) for x in range(30, 1, -1)])), (50, 100, 0))

    def test_kd_and_macd_against_closed_forms(self):
        bars = [b for b in ALL["2330.TW"]][-120:]
        closes = [b[4] for b in bars]
        # 另一種算法：把遞迴展開成加權總和
        rsv = [(bars[i][4] - min(b[3] for b in bars[i - 8:i + 1])) / (max(b[2] for b in bars[i - 8:i + 1]) - min(b[3] for b in bars[i - 8:i + 1])) * 100 for i in range(8, len(bars))]
        smooth = lambda values, n: [50 * (2 / 3) ** (m + 1) + sum(v / 3 * (2 / 3) ** (m - j) for j, v in enumerate(values[:m + 1])) for m in range(n)]
        k = smooth(rsv, len(rsv))
        self.assertAlmostEqual(kd(bars)[0], k[-1], places=8)
        self.assertAlmostEqual(kd(bars)[1], smooth(k, len(k))[-1], places=8)

        def ema_at(values, n, i):  # values[i] 那天的 n 日指數平均，起點是前 n 天的平均
            a, m = 2 / (n + 1), i - n + 1
            return (1 - a) ** m * sum(values[:n]) / n + sum(a * (1 - a) ** (i - j) * values[j] for j in range(n, i + 1))
        dif = [ema_at(closes, 12, i) - ema_at(closes, 26, i) for i in range(25, len(closes))]
        self.assertAlmostEqual(macd(closes)[0], dif[-1], places=8)
        self.assertAlmostEqual(macd(closes)[1], ema_at(dif, 9, len(dif) - 1), places=8)
        for v in kd([("", 10.0, 10.0, 10.0, 10.0, 0)] * 40):
            self.assertAlmostEqual(v, 50)

    def test_short_history_is_none(self):
        bars = ALL["2330.TW"]
        closes = [b[4] for b in bars]
        self.assertEqual((rsi(closes[:14]), kd(bars[:29]), macd(closes[:33])), (None, None, None))
        self.assertNotIn(None, (rsi(closes[:15]), kd(bars[:30]), macd(closes[:34])))
        s = Series(Inputs("2330.TW", bars[:5], {}, {}, {}, {}, {}, [], [], ALL[INDEX][:5]))
        self.assertEqual(set(indicators(s).values()), {None})


class AnswerTest(AppCase):
    """用 2026-12-23 晚上的假資料回答每一種問題。"""

    def setUp(self):
        super().setUp()
        self.evening()
        rng, price, self.market.bars["0056.TW"] = random.Random(56), 40.0, []
        for d in DAYS:
            price = round(price * math.exp(rng.gauss(0.0005, 0.008)), 2)
            self.market.bars["0056.TW"].append((d, price, price + 0.2, price - 0.2, price, 3_000_000))
        self.service.names = {s: c | {"name": NAMES.get(s, c)["name"]} for s, c in self.service.names.items()} | {"0056.TW": {"symbol": "0056.TW", "name": "元大高股息", "industry": "ETF", "market": "TW"}}

    def ask(self, **body):
        out = self.service.quick(body)
        self.check(out)
        return out

    def check(self, out):
        """每個回答都要符合約定的格式，也不能出現看不懂或騙人的字。"""
        self.assertEqual(set(out), {"id", "title", "symbol", "lead", "facts", "table", "warn", "source", "next"})
        self.assertLessEqual(len(out["facts"]), 5)
        self.assertTrue(2 <= len(out["next"]) <= 4, out["next"])
        for f in out["facts"]:
            self.assertEqual(set(f), {"label", "value", "note", "tone"})
            self.assertIn(f["tone"], ("good", "bad", "plain"))
            self.assertTrue(all(isinstance(v, str) for v in f.values()) and f["label"] and f["value"], f)
        if out["table"]:
            self.assertEqual({len(r) for r in out["table"]["rows"]}, {len(out["table"]["head"])})
            self.assertTrue(all(isinstance(c, str) for r in out["table"]["rows"] for c in r))
        for n in out["next"]:
            self.assertIn(n["id"], answers.INTENTS)
            self.assertTrue(set(n) <= {"id", "text", "symbol", "other"} and n["text"])
        text = json.dumps(out | {"id": "", "next": [n["text"] for n in out["next"]]}, ensure_ascii=False)
        self.assertNotRegex(text, r"None|nan|inf\b|一定會漲|穩賺|保證獲利|。。|undefined")

    def no_quotes(self):
        p = patch.object(sources, "fetch_quotes", return_value={})
        p.start()
        self.addCleanup(p.stop)

    def value(self, out, label):
        return next(f for f in out["facts"] if f["label"].startswith(label))

    def test_every_intent_for_every_kind(self):
        for intent in answers.INTENTS:
            for symbol in ("0050.TW", "006208.TW", "0056.TW", "2330.TW", INDEX, None):
                with self.subTest(intent=intent, symbol=symbol):
                    out = self.ask(id=intent, symbol=symbol)
                    self.assertEqual(out["id"], intent)
                    if intent in answers.ABOUT_STOCK:
                        self.assertEqual(out["symbol"], symbol or "0050.TW")
        self.assertIn("你沒有說是哪一檔", self.ask(id="price")["lead"])

    def test_price(self):
        bars = [b for b in ALL["2330.TW"] if b[0] <= "2026-12-23"]
        out = self.ask(question="台積電現在多少錢")
        self.assertEqual((out["id"], out["symbol"]), ("price", "2330.TW"))
        self.assertIn(f"12 月 23 日收盤一股 {answers.money(bars[-1][4])} 元", out["lead"])
        self.assertIn(f"{abs(bars[-1][4] / bars[-2][4] - 1) * 100:.2f}%", out["lead"])
        for (text, shown), n in zip(out["table"]["rows"], (5, 20, 60, 250)):
            self.assertEqual(shown, answers.rise((bars[-1][4] / bars[-1 - n][4] - 1) * 100), text)
        self.assertIn("2026-12-23", out["source"])
        self.now = moment("2026-12-24T10:00")  # 盤中用即時報價，過去的漲跌仍然只算到昨天收盤
        q = Quote("2330.TW", "台積電", "2026-12-24", "2026-12-24T10:00:00+08:00", 110.0, 100.0, 101.0, 111.0, 99.0, 5000)
        self.service.quotes |= {"2330.TW": q, INDEX: self.quote(INDEX)}
        live = self.ask(id="price", symbol="2330.TW")
        self.assertIn("現在一股 110 元，比前一個交易日漲 10 元（10.00%）", live["lead"])
        self.assertIn("2026-12-24 10:00", live["source"])
        self.assertEqual(live["table"], out["table"])

    def test_no_future_data(self):
        before = {i: self.ask(id=i, symbol="2330.TW", other="0056.TW") for i in ("signals", "compare", "risk")}
        k = DAYS.index("2026-12-23") + 1
        for s in ("2330.TW", "0056.TW", INDEX):  # 把之後的股價改得很誇張，今天的答案不能跟著變
            self.market.bars[s][k:] = [(d, 9e4, 9e4, 9e4, 9e4, 1) for d, *_ in self.market.bars[s][k:]]
        self.service._tried.clear()
        with self.service.store.db() as c:
            c.execute("DELETE FROM bars WHERE symbol IN ('2330.TW', '0056.TW')")
        self.assertEqual({i: self.ask(id=i, symbol="2330.TW", other="0056.TW") for i in before}, before)

    def test_signals(self):
        s = self.service.series("2330.TW")
        out, x = self.ask(question="台積電RSI多少"), indicators(s)
        self.assertEqual(out["warn"], answers.UNTESTED)
        self.assertEqual(self.value(out, "RSI")["value"], str(round(x["rsi"])))
        self.assertEqual(self.value(out, "一個月平均價")["value"], f"{answers.money(sum(s.close[-20:]) / 20)} 元")
        self.assertEqual({f["tone"] for f in out["facts"]}, {"plain"})  # 沒檢驗過，不能用顏色暗示買賣

    def test_can_buy_only_repeats_the_existing_verdict(self):
        for symbol in ("2330.TW", "0050.TW", "0056.TW", INDEX):
            step, out = self.service.stock(symbol)["steps"][-1], self.ask(id="can_buy", symbol=symbol)
            self.assertTrue(out["lead"].startswith(step["verdict_text"]))
            self.assertRegex(out["lead"], "^(適合買|現在不適合買|不適合買|不適合用真錢買)")  # 第一句直接說適不適合
        self.service.save_plan(ANSWERS)
        self.assertIn("每個月固定買", self.ask(question="0050可以買嗎")["lead"])
        self.service.save_plan(ANSWERS | {"buffer": "no"})
        self.assertIn("先存錢", self.ask(question="0050可以買嗎")["lead"])

    def test_buy_price_never_names_a_price(self):
        for symbol in ("2330.TW", "0050.TW"):
            out = self.ask(id="buy_price", symbol=symbol)
            self.assertIn("沒有人能可靠地知道", out["lead"])
            self.assertNotRegex(out["lead"], r"\d+(\.\d+)? 元")
            bars = [b for b in ALL[symbol] if b[0] <= "2026-12-23"][-250:]
            self.assertEqual(self.value(out, "最近一年")["value"], f"{answers.money(min(b[3] for b in bars))} 到 {answers.money(max(b[2] for b in bars))} 元")
        stock = self.service.stock("2330.TW")
        for verdict, warning in (("enter", None), ("avoid", None), ("wait", None), ("enter", {"kind": "notice"})):
            with patch.object(self.service, "stock", return_value=stock | {"verdict": verdict, "warning": warning}):
                labels = {f["label"] for f in self.ask(id="buy_price", symbol="2330.TW")["facts"]}
            self.assertEqual("跌到多少就賣" in labels, verdict == "enter" and not warning)

    def test_fixed_answers_ignore_the_plan_and_never_say_buy(self):
        self.service.save_plan(ANSWERS)
        for question in ("可以借錢買0050嗎", "要不要all in", "可以用生活費買嗎", "融資買台積電", "群組叫我買", "0050 會不會一定賺", "AI股可以買嗎", "可以賺多少", "什麼是殖利率", "EPS是什麼"):
            out = self.ask(question=question, symbol="2330.TW")
            self.assertIsNotNone(out["id"], question)
            self.assertFalse(out["lead"].startswith("適合買"), question)
        self.assertTrue(self.ask(question="可以借錢買0050嗎")["lead"].startswith("不適合買：不要借錢"))
        self.assertIn("一次只能比兩檔", self.ask(question="0050 0056 2330 哪個好")["lead"])

    def test_buy_price_and_drops_do_not_contradict_the_plan(self):
        self.service.save_plan(ANSWERS | {"buffer": "no"})
        self.assertIn("現在不適合買", self.ask(id="buy_price", symbol="0050.TW")["lead"])
        self.assertNotIn("固定買", self.ask(id="buy_price", symbol="0050.TW")["lead"])
        self.assertNotIn("固定買就好", coach.drops_text(self.service.stock("0050.TW")["drops"]))
        self.service.store.save_rows("warnings", [("0050.TW", "notice", "2026-12-23", "2026-12-29", "")])
        self.assertTrue(self.ask(id="can_buy", symbol="0050.TW")["lead"].startswith("不適合買"))

    def test_old_quote_is_fetched_again(self):
        self.now = moment("2026-12-24T11:00")
        old = Quote("2330.TW", "台積電", "2026-12-24", "2026-12-24T10:00:00+08:00", 110.0, 100.0, 101.0, 111.0, 99.0, 5000)
        self.service.quotes |= {"2330.TW": old, INDEX: self.quote(INDEX)}
        with patch.object(sources, "fetch_quotes", return_value={"2330.TW": replace(old, time="2026-12-24T11:00:00+08:00", price=120.0)}) as fetch:
            self.assertIn("現在一股 120 元", self.ask(id="price", symbol="2330.TW")["lead"])
            self.ask(id="price", symbol="2330.TW")
            self.assertEqual(fetch.call_count, 1)
        self.now = moment("2026-12-24T13:40")
        self.service._tried.clear()
        with patch.object(sources, "fetch_quotes", side_effect=OSError):  # 抓不到收盤價，就不能把 11 點的價錢說成收盤
            self.assertNotIn("收盤", self.ask(id="price", symbol="2330.TW")["lead"])

    def test_risk(self):
        d, out = self.service.stock("0050.TW"), self.ask(id="risk", symbol="0050.TW")
        self.assertTrue(set(d["against"]) <= {f["note"] for f in out["facts"]})
        self.assertNotIn("為什麼可能不漲", {f["label"] for f in out["facts"]})
        self.service.store.save_rows("warnings", [("2330.TW", "punish", "2026-12-23", "2026-12-29", "")])
        out = self.ask(id="risk", symbol="2330.TW")
        self.assertIn("交易所警告", out["lead"])
        self.assertEqual(out["facts"][0]["value"], "處置股票")

    def test_compare_uses_the_same_period(self):
        self.market.bars["0056.TW"] = self.market.bars["0056.TW"][100:]  # 比較晚上市
        self.no_quotes()
        self.market.dividends["0056.TW"] = {"2026-10-20": 2.0}
        out = self.ask(question="比較0050和0056")
        self.assertEqual((out["symbol"], out["table"]["head"]), ("0050.TW", ["", "元大台灣50", "元大高股息"]))
        rows = {r[0]: r[1:] for r in out["table"]["rows"]}
        end = DAYS.index("2026-12-23")
        etf = [b[4] for b in ALL["0050.TW"]]
        whole = next(v for k, v in rows.items() if k.endswith("總共"))
        self.assertEqual(whole[0], answers.rise((etf[end] / etf[100] - 1) * 100))
        high = [b[4] for b in self.market.bars["0056.TW"]]
        k = DAYS.index("2026-10-20") - 100
        self.assertEqual(whole[1], answers.rise((high[end - 100] / high[0] * (high[k] + 2) / high[k] - 1) * 100))
        self.assertEqual(rows["最近一個月"][0], answers.rise((etf[end] / etf[end - 20] - 1) * 100))
        self.assertEqual(rows["最近一年"], ["沒有同一段期間的資料"] * 2)
        self.assertEqual(rows["最近一年發的現金"][1], "上市還不到一年")
        self.assertNotIn("上市還不到一年", rows["最近一年發的現金"][0])  # 0050 上市很久了
        self.assertNotIn("約 0.0%", rows["平常一天漲跌"])
        self.assertIn("沒有哪一檔一定比較好", out["lead"])
        self.assertEqual(self.ask(id="compare", symbol="0050.TW")["table"], out["table"])
        self.assertEqual(self.ask(question="和0056比呢", symbol="2330.TW")["table"]["head"][1:], ["台積電", "元大高股息"])
        self.assertIn("選一檔就好", self.ask(question="0050還是006208好")["lead"])
        self.assertIn("沒有把股利算進去", self.ask(question="0050和大盤比")["lead"])

    def test_short_history(self):
        self.no_quotes()
        self.market.bars["1101.TW"] = ALL["1101.TW"][DAYS.index("2026-12-21"):]
        with self.service.store.db() as c:
            c.execute("DELETE FROM bars WHERE symbol = '1101.TW'")
            c.execute("DELETE FROM synced WHERE key = 'long 1101.TW'")
        for intent in answers.INTENTS:
            out = self.ask(id=intent, symbol="1101.TW")
            if intent == "signals":
                self.assertEqual(out["facts"], [])
                self.assertIn("上市還不夠久", out["lead"])
            if intent == "price":
                self.assertEqual({r[1] for r in out["table"]["rows"]}, {"上市還不夠久"})

    def test_market_and_concepts(self):
        out = self.ask(question="最近什麼產業最熱")
        self.assertIn("水泥工業（上市），漲 1.5%", out["lead"])
        self.assertIn("沒有新聞", json.dumps(out["facts"], ensure_ascii=False))
        many = {"day": "2026-12-23", "sectors": [{"name": f"產業{i}", "market": "TW", "pct": 5.0 - i, "up": 1, "down": 2} for i in range(9)]}
        with patch.object(self.service, "sectors", return_value=many):
            self.assertEqual([r[0] for r in self.ask(id="hot")["table"]["rows"]], [f"產業{i}（上市）" for i in (0, 1, 2, 6, 7, 8)])
        with patch.object(self.service, "sectors", return_value={"day": None, "sectors": []}):
            self.assertIsNone(self.ask(id="hot")["table"])
        for question, text in (("川普對台股的影響", "沒有新聞"), ("0050裡面台積電占多少", "基金公司"), ("美股會漲嗎", "只有台灣股市")):
            out = self.ask(question=question)
            self.assertEqual(out["id"], "no_data")
            self.assertIn(text, out["lead"])

    def test_dropped_follows_the_users_own_stop(self):
        self.service.store.save_rows("holdings", [("2330.TW", "2026-12-01", 100.0, 1.0)])
        self.assertIn("還沒跌到你的停損價", self.ask(question="我的台積電跌了怎麼辦")["lead"])
        self.assertIn("停損價 1 元", self.value(self.ask(id="stop_loss", symbol="2330.TW"), "你記錄的")["value"])
        self.service.store.save_rows("holdings", [("2330.TW", "2026-12-01", 100.0, 99999.0)])
        self.assertIn("已經跌到你的停損價", self.ask(question="我的台積電跌了怎麼辦")["lead"])
        self.assertIn("不用賣", self.ask(question="0050跌了怎麼辦")["lead"])

    def test_named_stock_beats_the_current_one_and_unknown_is_said(self):
        self.assertEqual(self.ask(question="鴻海股價", symbol="2330.TW")["symbol"], "2317.TW")
        self.assertEqual(self.ask(question="現在多少錢", symbol="2330.TW")["symbol"], "2330.TW")
        for body in ({"question": "你好"}, {"question": "推薦一檔"}, {"question": "台積電明天會漲嗎"}, {"question": "台積電是什麼公司"}):
            self.assertIsNone(self.ask(**body)["id"])
        with patch.object(sources, "fetch_quotes", return_value={}):
            out = self.ask(question="9999多少錢", symbol="2330.TW")
        self.assertIsNone(out["id"])
        self.assertIn("找不到代號 9999", out["lead"])

    def test_bad_input_and_http(self):
        for body in ({}, {"question": "  "}, {"id": "nope"}, {"id": ["price"]}, {"question": 5}, {"question": "x" * 501}, {"id": "price", "symbol": "bad"}, {"id": "price", "symbol": 5},
                     {"id": "compare", "symbol": "0050.TW", "other": "x"}, {"id": "compare", "symbol": "0050.TW", "other": "0050.TW"}, {"id": "price", "symbol": "9999.TW"}):
            with self.assertRaises(ValueError) as e:
                self.service.quick(body)
            self.assertRegex(str(e.exception), "[\u4e00-\u9fff]")
        port = self.serve()
        status, text = self.call(port, "POST", "/api/quick", {"question": "2330還能買嗎"})
        self.assertEqual((status, json.loads(text)["id"], json.loads(text)["symbol"]), (200, "can_buy", "2330.TW"))
        status, text = self.call(port, "POST", "/api/quick", {"id": "nope"})
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(text))
        self.assertEqual(self.call(port, "GET", "/api/quick")[0], 404)
        self.assertEqual(self.call(port, "POST", "/api/quick", {"id": "hot"}, {"Origin": "http://evil.example"})[0], 403)


if __name__ == "__main__":
    unittest.main()
