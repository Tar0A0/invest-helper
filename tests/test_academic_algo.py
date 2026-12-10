"""30 篇投資與經濟學論文重構演算法專屬單元測試。

涵蓋：
1. TSMOM 與平靜趨勢多頭（Moskowitz 2012, Moreira & Muir 2017, Kelly 1956）
2. 高波動體制強制封鎖重壓防動能崩盤（Hamilton 1989, Daniel & Moskowitz 2016）
3. 注意力爆量急衝追高陷阱攔截（Barber & Odean 2008）
4. Amihud 低流動性／檸檬市場防線（Amihud 2002, Akerlof 1970, Kyle 1985）
5. 樂透型投機股懲罰（Kumar 2009, Ang et al. 2006）
6. 條件式預測下跌非對稱流動性螺旋（Brunnermeier & Pedersen 2009, Baker & Wurgler 2006）
7. 回測台股成本摩擦、Sharpe/Sortino 與 Bailey & López de Prado (2014) PSR 檢定
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.adapters.base import Quote
from app.core.reality_check import TW_ROUND_TRIP_COST_PCT, evaluate_strategy_accuracy
from app.core.strategy import analyze_quotes, simulate_conditional_forecast
from app.core.validator import save_validated_quotes, validate_quotes
from app.db.database import get_connection, init_db


def _make_quotes(closes: list[float], volumes: list[int] | None = None) -> list[dict]:
    vols = volumes or [2_000_000 for _ in closes]
    return [
        {
            "high": round(c * 1.008, 2),
            "low": round(c * 0.992, 2),
            "close": c,
            "volume": v,
        }
        for c, v in zip(closes, vols)
    ]


class AcademicAlgorithmTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "algo_test.db"
        init_db(self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_tsmom_and_calm_trend_allows_heavy_buy_with_position_sizing(self) -> None:
        # 前 20 天在 100~102 溫和整理，最後兩天穩步放量站上月線約 +2.5%
        closes = [
            100.0, 100.2, 99.8, 100.4, 100.1, 100.5, 100.3, 100.7, 100.9, 100.6,
            101.0, 100.8, 101.2, 101.1, 101.5, 101.3, 101.8, 102.0, 102.6, 103.8,
        ]
        volumes = [1_000_000] * 18 + [1_400_000, 1_750_000]
        res = analyze_quotes("0050.TW", "台灣50", _make_quotes(closes, volumes))

        self.assertEqual(res["regime"], "CALM_TREND")
        self.assertEqual(res["action"], "HEAVY_BUY")
        self.assertGreater(res["tsmom_z"], 0.4)
        self.assertFalse(res["liquidity_warning"])
        self.assertFalse(res["attention_trap"])
        self.assertFalse(res["lottery_risk"])
        self.assertGreater(res["suggested_position_pct"], 0.0)
        self.assertLessEqual(res["suggested_position_pct"], 20.0)
        self.assertEqual(res["model_framework"], "academic_30p_v2")

    def test_regime_gate_blocks_heavy_buy_in_high_volatility_turbulence(self) -> None:
        # 劇烈洗盤震盪（日振幅 +/-4%~5%，年化波動 > 45%），即便收盤剛好站上月線與放量亦不可重壓
        calm_closes = [100.0 + i * 0.2 for i in range(20)]
        calm_res = analyze_quotes("2412.TW", "中華電", _make_quotes(calm_closes, [1_000_000] * 19 + [1_500_000]))

        turbulent_closes = [
            100.0, 105.0, 99.5, 106.0, 99.0, 107.0, 98.5, 106.5, 99.5, 108.0,
            100.0, 107.5, 99.0, 108.5, 99.5, 107.0, 98.0, 106.0, 102.0, 106.2,
        ]
        turbulent_vols = [1_000_000] * 19 + [1_450_000]
        turb_res = analyze_quotes("6505.TW", "劇烈波動股", _make_quotes(turbulent_closes, turbulent_vols))

        self.assertIn(turb_res["regime"], ("HIGH_VOL", "PANIC"))
        self.assertNotEqual(turb_res["action"], "HEAVY_BUY")
        self.assertGreater(turb_res["annualized_vol_pct"], 40.0)
        # Moreira & Muir (2017)：高波動部位上限顯著低於平靜低波動標的
        self.assertLess(turb_res["suggested_position_pct"], calm_res["suggested_position_pct"])

    def test_attention_trap_blocks_heavy_buy_and_warns(self) -> None:
        # Barber & Odean (2008)：前 19 天橫盤，最後一天單日急漲 +6.5% 且 3.2 倍爆量 + RSI 偏熱
        closes = [100.0] * 15 + [100.5, 101.0, 101.5, 102.0, 108.6]
        volumes = [1_000_000] * 19 + [3_600_000]
        res = analyze_quotes("2603.TW", "爆量關注股", _make_quotes(closes, volumes))

        self.assertTrue(res["attention_trap"])
        self.assertNotEqual(res["action"], "HEAVY_BUY")
        self.assertIn("追高", res["plain_reason"])

    def test_amihud_illiquidity_warning_on_thin_volume(self) -> None:
        # Amihud (2002) & Akerlof (1970)：低價股 12 元但日成交僅 6,000 股（日成交額 ~7.2 萬元）
        closes = [12.0, 12.1, 11.9, 12.2, 12.0, 12.3, 12.1, 12.2, 12.4, 12.5, 12.6, 12.8]
        volumes = [6_000] * 11 + [9_000]
        res = analyze_quotes("9999.TW", "冷門水餃股", _make_quotes(closes, volumes))

        self.assertTrue(res["liquidity_warning"])
        self.assertNotEqual(res["action"], "HEAVY_BUY")
        self.assertLessEqual(res["suggested_position_pct"], 5.0)

    def test_lottery_stock_risk_penalized(self) -> None:
        # Kumar (2009)：高年化波動加上右偏單日狂飆型樂透走勢
        closes = [
            100.0, 99.0, 98.5, 99.2, 98.0, 97.5, 98.0, 97.0, 96.5, 97.2,
            96.0, 96.8, 95.5, 96.2, 95.0, 95.8, 95.2, 96.0, 114.0, 118.0,
        ]
        res = analyze_quotes("8888.TW", "樂透炒作股", _make_quotes(closes, [1_500_000] * 20))

        self.assertTrue(res["lottery_risk"])
        self.assertNotEqual(res["action"], "HEAVY_BUY")

    def test_conditional_forecast_asymmetric_downside_spiral(self) -> None:
        # Brunnermeier & Pedersen (2009)：下跌＋放量＋利空造成的下檔區間寬度應大於等幅上漲上檔寬度
        recent_closes = [100.0 + (i % 3 - 1) * 1.2 for i in range(20)]
        bear_sim = simulate_conditional_forecast(
            100.0,
            100.0,
            recent_closes,
            market_change_pct=-5.0,
            volume_multiplier=2.5,
            news_sentiment="negative",
        )
        bull_sim = simulate_conditional_forecast(
            100.0,
            100.0,
            recent_closes,
            market_change_pct=5.0,
            volume_multiplier=2.5,
            news_sentiment="positive",
        )

        self.assertLessEqual(bear_sim["low_price"], bear_sim["expected_price"])
        self.assertLessEqual(bear_sim["expected_price"], bear_sim["high_price"])
        self.assertGreater(bear_sim["downside_band_pct"], bear_sim["upside_band_pct"])
        self.assertGreater(bear_sim["downside_band_pct"], bull_sim["upside_band_pct"])
        self.assertEqual(bear_sim["risk_level"], "高")

    def test_reality_check_cost_drag_sharpe_and_psr(self) -> None:
        conn = get_connection(self.db_path)
        try:
            base = datetime(2026, 7, 1, tzinfo=timezone.utc)
            prices = [
                100.0, 100.4, 100.8, 101.2, 101.6, 102.0, 102.3, 102.7, 103.0, 103.4,
                103.8, 104.1, 104.5, 104.9, 105.3, 105.8, 106.2, 106.5, 107.0, 107.4,
                108.0, 109.2, 111.0, 114.0, 119.5, 116.0, 112.0, 108.0, 104.5, 102.0,
                103.0, 105.0, 108.0, 110.5, 113.0, 109.5, 106.0, 103.5, 101.0, 102.0,
                103.5, 105.5, 107.5, 109.5, 112.0, 115.0, 113.0, 111.0, 112.5, 114.0,
            ]
            quotes = [
                Quote(
                    "2330.TW",
                    base + timedelta(days=i),
                    p,
                    round(p * 1.01, 2),
                    round(p * 0.99, 2),
                    p,
                    1_200_000 + (600_000 if i % 4 == 0 else 0),
                    "yahoo",
                )
                for i, p in enumerate(prices)
            ]
            save_validated_quotes(conn, validate_quotes(quotes, max_daily_change_pct=0.25, now=base + timedelta(days=60)))

            rc = evaluate_strategy_accuracy(conn, {"2330.TW": "台積電"}, source="yahoo", horizon_days=5)
            self.assertEqual(rc["round_trip_cost_pct"], TW_ROUND_TRIP_COST_PCT)
            self.assertIn("net_avg_signal_return_pct", rc)
            self.assertIn("sharpe_ratio", rc)
            self.assertIn("sortino_ratio", rc)
            self.assertIn("probabilistic_sharpe_pct", rc)
            self.assertIn("sample_warning", rc)
            if rc["directional_signals"] > 0:
                self.assertLessEqual(rc["net_avg_signal_return_pct"], rc["avg_signal_return_pct"])
            if rc["directional_signals"] < 20:
                self.assertTrue(rc["sample_warning"])
            if rc["probabilistic_sharpe_pct"] is not None:
                self.assertGreaterEqual(rc["probabilistic_sharpe_pct"], 0.0)
                self.assertLessEqual(rc["probabilistic_sharpe_pct"], 100.0)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
