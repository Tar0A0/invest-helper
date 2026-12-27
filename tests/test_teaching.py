import json
import re
import unittest
from itertools import product
from pathlib import Path

from stockmate.plan import QUESTIONS, make_plan

ETF = {"worst_drop_pct": 34.0, "worst_from": "2022-01-13", "worst_to": "2022-10-25", "years": 10, "avg_year_pct": 12.0}
BASE = {"savings": 200000, "monthly": 10000, "buffer": "yes", "years": "10+", "loss": 20}
LESSONS = json.loads((Path(__file__).parents[1] / "stockmate" / "lessons.json").read_text(encoding="utf-8"))
PLACEHOLDERS = {"p0050", "p2330", "lot2330", "odd2330", "fee10000", "drop0050", "year0050"}
ROUTE = re.compile(r"#(today|plan|learn(/[a-z-]+)?|(practice|look)(/\d{4,6}[A-Z]?\.(TW|TWO))?)")


def plan(**changes):
    return make_plan({**BASE, **changes}, ETF)


class PlanTest(unittest.TestCase):
    def test_arithmetic(self):
        p = plan()
        self.assertTrue(p["ready"])
        self.assertEqual(p["stock_pct"], 55)                      # 20 / 34 = 58.8 → 55
        self.assertEqual((p["lump_etf"], p["keep_cash"], p["monthly_etf"]), (110000, 90000, 5500))
        self.assertEqual((p["single_stock_max"], p["stocks_max_pct"]), (11000, 20))
        self.assertEqual(p["worst_case"], {"pct": 34.0, "amount": 59840})  # (110000 + 5500*12) * 34%
        self.assertTrue(any("58.8%" in line and "55%" in line for line in p["math"]))

    def test_horizon_caps_at_half(self):
        self.assertEqual(plan(loss=50)["stock_pct"], 100)
        self.assertEqual(plan(loss=50, years="3-5")["stock_pct"], 50)
        self.assertEqual(plan(loss=10, years="3-5")["stock_pct"], 25)

    def test_not_ready(self):
        for changes in ({"buffer": "no"}, {"years": "0-3"}, {"savings": 0, "monthly": 0}, {"savings": 100, "monthly": 50}):
            p = plan(**changes)
            self.assertFalse(p["ready"], changes)
            self.assertEqual([p[k] for k in ("stock_pct", "monthly_etf", "lump_etf", "single_stock_max", "stocks_max_pct")], [0] * 5)
            self.assertEqual(p["worst_case"]["amount"], 0)
            self.assertEqual(p["keep_cash"], {**BASE, **changes}["savings"])
            self.assertTrue(p["math"] and p["steps"])
        self.assertIn("10,000 元", plan(buffer="no")["steps"][0]["text"])
        self.assertIn("320,000 元", plan(buffer="no")["steps"][0]["text"])  # 200000 + 10000*12
        self.assertEqual(len(plan(buffer="no", years="0-3")["math"]), 3)    # 兩個原因都要說

    def test_only_monthly_or_only_savings(self):
        p = plan(savings=0, monthly=3000)
        self.assertEqual((p["lump_etf"], p["keep_cash"], p["monthly_etf"]), (0, 0, 1650))
        self.assertGreater(p["worst_case"]["amount"], 0)
        p = plan(monthly=0)
        self.assertEqual((p["monthly_etf"], p["lump_etf"]), (0, 110000))
        self.assertFalse(any("每月買" in s["title"] for s in p["steps"]))

    def test_small_amounts_warn_about_fees(self):
        self.assertTrue(any("手續費" in c for c in plan(savings=0, monthly=500)["cautions"]))
        self.assertFalse(any("手續費" in c for c in plan()["cautions"]))

    def test_unusable_amounts_become_saving_first(self):
        p = plan(savings=0, monthly=100, loss=10)  # 以前會叫人每月買 25 元 ETF
        self.assertFalse(p["ready"])
        self.assertIn("4,000 元", p["steps"][-1]["text"])
        p = plan(savings=9000, monthly=0)  # 一檔個股 495 元沒有意義，不寫金額
        self.assertEqual(p["single_stock_max"], 0)
        self.assertNotIn("一檔不超過", str(p))

    def test_says_that_deeper_falls_happened(self):
        self.assertTrue(any("58%" in line and "102,080 元" in line for line in plan()["math"]))  # 176000 * 58%

    def test_never_more_than_the_person_has(self):
        for savings, monthly, years, loss, worst in product(
                (0, 1, 999, 12345, 1_000_000_000), (0, 1, 333, 10_000_000), ("3-5", "5-10", "10+"), (10, 20, 30, 50), (8.0, 20.0, 33.96, 60.0)):
            a = {"savings": savings, "monthly": monthly, "buffer": "yes", "years": years, "loss": loss}
            with self.subTest(a, worst=worst):
                p = make_plan(a, {**ETF, "worst_drop_pct": worst})
                self.assertEqual(p["lump_etf"] + p["keep_cash"], savings)
                self.assertTrue(0 <= p["lump_etf"] <= savings and 0 <= p["monthly_etf"] <= monthly)
                self.assertLessEqual(p["single_stock_max"], p["lump_etf"] / 10)
                self.assertTrue(0 <= p["stock_pct"] <= 100 and p["stock_pct"] % 5 == 0)
                self.assertLessEqual(p["worst_case"]["amount"], (savings + monthly * 12) * loss / 100 + 1)
                self.assertTrue(p["cautions"][0].startswith("如果有沒繳清的信用卡費"))
                self.assertNotIn(" 0 元", "".join(s["title"] for s in p["steps"]) + p["headline"])

    def test_bad_answers(self):
        bad = [None, [], {}, {**BASE, "savings": -1}, {**BASE, "savings": 10**12}, {**BASE, "monthly": "很多"},
               {**BASE, "monthly": True}, {**BASE, "savings": float("nan")}, {**BASE, "savings": float("inf")},
               {**BASE, "years": "forever"}, {**BASE, "loss": 15}, {**BASE, "buffer": ["yes"]},
               {k: v for k, v in BASE.items() if k != "loss"}]
        for answers in bad:
            with self.subTest(answers), self.assertRaisesRegex(ValueError, "[\u4e00-\u9fff]"):
                make_plan(answers, ETF)

    def test_questions(self):
        self.assertEqual([q["id"] for q in QUESTIONS], ["savings", "monthly", "buffer", "years", "loss"])
        self.assertTrue(all(q["text"] and q["help"] for q in QUESTIONS))


class LessonsTest(unittest.TestCase):
    def test_shape(self):
        self.assertEqual([x["id"] for x in LESSONS], ["what-is-stock", "place-order", "costs", "why-lose",
                                                      "spread-out", "read-a-stock", "when-to-sell", "scams"])
        for lesson in LESSONS:
            with self.subTest(lesson["id"]):
                self.assertTrue(lesson["title"] and lesson["goal"])
                self.assertEqual(lesson["minutes"], 3)
                self.assertTrue(4 <= len(lesson["cards"]) <= 6)
                for card in lesson["cards"]:
                    self.assertTrue(card["title"])
                    self.assertLessEqual(len(card["text"]), 95, card["title"])
                    self.assertLessEqual(len(card.get("example", "")), 65, card["title"])
                self.assertEqual(len(lesson["quiz"]), 3)
                for quiz in lesson["quiz"]:
                    self.assertEqual(len(set(quiz["options"])), 3)
                    self.assertIn(quiz["answer"], (0, 1, 2))
                    self.assertTrue(quiz["q"] and quiz["why"])
                self.assertEqual({q["answer"] for q in lesson["quiz"]}, {0, 1, 2})
                self.assertTrue(lesson["practice"]["label"])
                self.assertRegex(lesson["practice"]["href"], f"^{ROUTE.pattern}$")
                self.assertTrue(lesson["sources"])
                for source in lesson["sources"]:
                    self.assertTrue(source["title"])
                    self.assertTrue(source["url"].startswith("https://"))

    def test_text(self):
        text = json.dumps(LESSONS, ensure_ascii=False)
        self.assertLessEqual(set(re.findall(r"\{\{(.*?)\}\}", text)), PLACEHOLDERS)
        self.assertNotRegex(re.sub(r"\{\{\w+\}\}", "", text), r"\{\{|\}\}")
        self.assertNotRegex(text, "[!！]")


class ScamTest(unittest.TestCase):
    def test_every_path_ends_and_money_adds_up(self):
        script = json.loads((Path(__file__).parents[1] / "stockmate" / "scam.json").read_text(encoding="utf-8"))
        scenes, seen, ends = script["scenes"], set(), set()

        def walk(at, hand, day, path):
            self.assertNotIn(at, path)  # 不會繞圈
            scene = scenes[at]
            seen.add(at)
            hand += scene.get("back", 0)
            self.assertGreaterEqual(scene["day"], day)
            self.assertTrue(any(c.get("end") in ("left", "called") and not c.get("pay") for c in scene["choices"]), at)  # 每一步都能不付錢就走
            for c in scene["choices"]:
                left = hand - c.get("pay", 0)
                self.assertGreaterEqual(left, 0)
                self.assertNotEqual("go" in c, "end" in c)
                if "go" in c:
                    walk(c["go"], left, scene["day"], [*path, at])
                else:
                    ends.add((c["end"], left))

        walk(script["start"], script["cash"], 1, [])
        self.assertEqual(seen, set(scenes))
        self.assertEqual({left for end, left in ends if end == "left"}, {script["cash"]})  # 付錢之前離開，一毛都沒少
        self.assertEqual({left for end, left in ends if end == "kicked"}, {2000})
        lines = [x for s in scenes.values() for x in s["lines"]]
        self.assertTrue(all(x.get("trap") for x in lines if "who" in x))  # 詐騙集團說的每一句都要解釋
        self.assertLessEqual({x["who"] for x in lines if "who" in x}, set(script["who"]))
        self.assertNotRegex(json.dumps(script, ensure_ascii=False), "[!！]")


if __name__ == "__main__":
    unittest.main()
