import random
import unittest

from stockmate import game
from stockmate.engine import ETF


class GameTest(unittest.TestCase):
    def test_deal_stays_inside_the_data_and_the_list(self):
        data, rng = game.load(), random.Random(1)
        for kind in ("etf", "mystery"):
            for _ in range(60):
                d = game.deal(kind, rng)
                self.assertEqual({len(d[k]) for k in ("weeks", "prices", "etf")}, {game.LENGTH + 1})
                self.assertEqual((d["prices"][game.BEFORE], d["etf"][game.BEFORE], d["symbol"] == ETF), (100, 100, kind == "etf"))
                self.assertEqual(d["weeks"], sorted(d["weeks"]))
                if kind == "mystery":
                    self.assertIn(int(d["weeks"][game.BEFORE][:4]), data["stocks"][d["symbol"]]["years"])
        for bad in (None, "", "2330"):
            with self.assertRaises(ValueError):
                game.deal(bad)

    def test_stats_match_the_data(self):
        data = game.load()
        self.assertTrue(set(game.GONE) <= set(data["stocks"]))
        self.assertEqual(data["stats"], game.measure(data))

    def test_weekly_fills_gaps_but_not_after_the_last_day(self):
        weeks = ["2026-01-02", "2026-01-09", "2026-01-16", "2026-01-23", "2026-01-30"]
        self.assertEqual(game.weekly(["2026-01-08", "2026-01-09", "2026-01-22"], [1.0, 2.0, 3.0], weeks), (1, [100.0, 100.0, 150.0]))


if __name__ == "__main__":
    unittest.main()
