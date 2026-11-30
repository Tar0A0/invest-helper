"""台股真實交易規則、Yahoo 除權息解析與多帳戶風控隔離單元測試。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.adapters.yahoo import YahooFinanceAdapter, parse_yahoo_events_payload
from app.core.risk_guard import OrderRequest, RiskGuard
from app.core.trading_rules import (
    MINDSET_TAGS,
    calculate_tw_trade_costs,
    estimate_roundtrip_max_loss,
    is_etf_symbol,
    normalize_mindset_tags,
    summarize_mindset_performance,
)
from app.db.database import get_connection, init_db


class TradingRulesTest(unittest.TestCase):
    def test_is_etf_symbol(self) -> None:
        self.assertTrue(is_etf_symbol("0050.TW"))
        self.assertTrue(is_etf_symbol("0056.TW"))
        self.assertTrue(is_etf_symbol("00878.TW"))
        self.assertTrue(is_etf_symbol("006208"))
        self.assertFalse(is_etf_symbol("2330.TW"))
        self.assertFalse(is_etf_symbol("2317.TW"))
        self.assertFalse(is_etf_symbol("1101.TW"))
        self.assertFalse(is_etf_symbol(""))

    def test_calculate_tw_trade_costs_lot_and_odd_stock_and_etf(self) -> None:
        # 1. 台積電整張買進（1000股 @ 1000 = 1,000,000），2.8折手續費 = floor(1,000,000 * 0.001425 * 0.28) = 399
        buy_lot = calculate_tw_trade_costs("2330.TW", "BUY", 1000, 1000.0)
        self.assertEqual(buy_lot["notional"], 1_000_000.0)
        self.assertFalse(buy_lot["is_odd_lot"])
        self.assertEqual(buy_lot["fee"], 399)
        self.assertEqual(buy_lot["tax"], 0)
        self.assertEqual(buy_lot["tax_rate"], 0.0)
        self.assertEqual(buy_lot["total_cost"], 399)
        self.assertEqual(buy_lot["net_cash_delta"], -1_000_399.0)

        # 2. 低價個股整張買進觸發整張低消 20 元（1000股 @ 20 = 20,000，原手續費 7 -> 20）
        buy_min_lot = calculate_tw_trade_costs("1101.TW", "BUY", 1000, 20.0)
        self.assertFalse(buy_min_lot["is_odd_lot"])
        self.assertEqual(buy_min_lot["fee"], 20)
        self.assertEqual(buy_min_lot["net_cash_delta"], -20_020.0)

        # 3. 零股買進觸發零股低消 1 元（10股 @ 100 = 1,000，原手續費 0 -> 1）
        buy_odd = calculate_tw_trade_costs("2330.TW", "BUY", 10, 100.0)
        self.assertTrue(buy_odd["is_odd_lot"])
        self.assertEqual(buy_odd["fee"], 1)
        self.assertEqual(buy_odd["tax"], 0)
        self.assertEqual(buy_odd["net_cash_delta"], -1_001.0)

        # 4. 個股賣出證交稅 0.3%（1000股 @ 100 = 100,000 -> fee=39, tax=300）
        sell_stock = calculate_tw_trade_costs("2330.TW", "SELL", 1000, 100.0)
        self.assertEqual(sell_stock["fee"], 39)
        self.assertEqual(sell_stock["tax_rate"], 0.003)
        self.assertEqual(sell_stock["tax"], 300)
        self.assertEqual(sell_stock["total_cost"], 339)
        self.assertEqual(sell_stock["net_cash_delta"], 99_661.0)

        # 5. ETF 賣出證交稅 0.1%（1000股 @ 100 = 100,000 -> fee=39, tax=100）
        sell_etf = calculate_tw_trade_costs("0050.TW", "SELL", 1000, 100.0)
        self.assertEqual(sell_etf["fee"], 39)
        self.assertEqual(sell_etf["tax_rate"], 0.001)
        self.assertEqual(sell_etf["tax"], 100)
        self.assertEqual(sell_etf["total_cost"], 139)
        self.assertEqual(sell_etf["net_cash_delta"], 99_861.0)

        # 6. 零股數或無效金額回傳 0 成本
        zero = calculate_tw_trade_costs("2330.TW", "BUY", 0, 100.0)
        self.assertEqual(zero["notional"], 0.0)
        self.assertEqual(zero["fee"], 0)
        self.assertEqual(zero["tax"], 0)
        self.assertEqual(zero["net_cash_delta"], 0.0)

    def test_estimate_roundtrip_max_loss(self) -> None:
        # 有停損：買 1000股 @ 100（buy_fee=39），停損 @ 95（sell_fee=37, sell_tax=285）
        with_sl = estimate_roundtrip_max_loss("2330.TW", 1000, 100.0, 95.0)
        self.assertEqual(with_sl["price_loss"], 5_000.0)
        self.assertEqual(with_sl["buy_fee"], 39)
        self.assertEqual(with_sl["est_sell_fee"], 37)
        self.assertEqual(with_sl["est_sell_tax"], 285)
        self.assertEqual(with_sl["net_max_loss"], 5_361.0)

        # ETF 停損：證交稅較低（0.1% -> 95）
        etf_sl = estimate_roundtrip_max_loss("0050.TW", 1000, 100.0, 95.0)
        self.assertEqual(etf_sl["est_sell_tax"], 95)
        self.assertEqual(etf_sl["net_max_loss"], 5_171.0)

        # 未設停損：最大虧損為買進總投入 notional + buy_fee
        no_sl = estimate_roundtrip_max_loss("2330.TW", 1000, 100.0, None)
        self.assertEqual(no_sl["price_loss"], 100_000.0)
        self.assertEqual(no_sl["buy_fee"], 39)
        self.assertEqual(no_sl["est_sell_fee"], 0)
        self.assertEqual(no_sl["est_sell_tax"], 0)
        self.assertEqual(no_sl["net_max_loss"], 100_039.0)

    def test_normalize_and_summarize_mindset_performance(self) -> None:
        self.assertEqual(len(MINDSET_TAGS), 6)
        self.assertEqual(
            normalize_mindset_tags(["system_signal", "invalid_tag", "system_signal", "fomo_chase"]),
            ["system_signal", "fomo_chase"],
        )
        self.assertEqual(
            normalize_mindset_tags("pullback_add, social_tip, bogus, pullback_add"),
            ["pullback_add", "social_tip"],
        )
        self.assertEqual(normalize_mindset_tags(None), [])

        empty = summarize_mindset_performance([])
        self.assertEqual(empty["stats"], [])
        self.assertTrue(bool(empty["insight"]))

        orders = [
            {"realized_pnl": 3500.0, "mindset_tags": "system_signal,pullback_add"},
            {"realized_pnl": 2000.0, "mindset_tags": ["system_signal"]},
            {"realized_pnl": -4200.0, "mindset_tags": ["fomo_chase"]},
            {"realized_pnl": -1800.0, "mindset_tags": "fomo_chase,social_tip"},
            {"realized_pnl": None, "mindset_tags": "fomo_chase"},  # 未平倉買單應略過
        ]
        summary = summarize_mindset_performance(orders)
        self.assertEqual(summary["total_tagged_trades"], 4)
        by_tag = summary["by_tag"]
        self.assertEqual(by_tag["system_signal"]["trades"], 2)
        self.assertEqual(by_tag["system_signal"]["wins"], 2)
        self.assertEqual(by_tag["system_signal"]["win_rate_pct"], 100.0)
        self.assertEqual(by_tag["system_signal"]["total_pnl"], 5500.0)
        self.assertEqual(by_tag["system_signal"]["avg_pnl"], 2750.0)

        self.assertEqual(by_tag["fomo_chase"]["trades"], 2)
        self.assertEqual(by_tag["fomo_chase"]["wins"], 0)
        self.assertEqual(by_tag["fomo_chase"]["win_rate_pct"], 0.0)
        self.assertEqual(by_tag["fomo_chase"]["total_pnl"], -6000.0)
        self.assertIn("怕錯過追高", summary["insight"])
        self.assertIn("系統白話建議", summary["insight"])

    def test_parse_yahoo_events_and_fetch_corporate_actions(self) -> None:
        # 1718236800 UTC = 2024-06-13T00:00:00Z -> 台北 2024-06-13
        # 1718208000 UTC = 2024-06-12T16:00:00Z -> 台北 2024-06-13（驗證台北時區轉換）
        payload = {
            "chart": {
                "result": [
                    {
                        "events": {
                            "dividends": {
                                "1718208000": {"amount": 3.5, "date": 1718208000},
                                "1726070400": {"amount": 4.0, "date": 1726070400},
                            },
                            "splits": {
                                "1692144000": {
                                    "date": 1692144000,
                                    "numerator": 10,
                                    "denominator": 1,
                                    "splitRatio": "10:1",
                                }
                            },
                        }
                    }
                ],
                "error": None,
            }
        }
        actions = parse_yahoo_events_payload("2330.TW", payload)
        self.assertEqual(len(actions), 3)
        self.assertEqual(actions[0]["action_type"], "SPLIT")
        self.assertEqual(actions[0]["ex_date"], "2023-08-16")
        self.assertEqual(actions[0]["amount"], 10.0)
        self.assertEqual(actions[0]["ratio_text"], "10:1")

        self.assertEqual(actions[1]["action_type"], "DIVIDEND")
        self.assertEqual(actions[1]["ex_date"], "2024-06-13")
        self.assertEqual(actions[1]["amount"], 3.5)
        self.assertIsNone(actions[1]["ratio_text"])

        # 測試批次抓取：驗證 URL 帶 events=div,splits 且單檔失敗不中斷整批
        seen_urls: list[str] = []

        def fake_opener(req, timeout=10.0):  # noqa: ARG001
            seen_urls.append(req.full_url)
            if "BAD.TW" in req.full_url:
                raise ConnectionError("network down")
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

        adapter = YahooFinanceAdapter(opener=fake_opener)
        fetched = adapter.fetch_corporate_actions(["2330.TW", "BAD.TW"], range_str="2y")
        self.assertEqual(len(fetched), 3)
        self.assertIn("BAD.TW", adapter.last_errors)
        self.assertTrue(any("events=div,splits" in u and "range=2y" in u for u in seen_urls))

    def test_risk_guard_multi_account_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "multi_acct_risk.db"
            init_db(db_path)
            conn = get_connection(db_path)
            try:
                # 若資料表尚未包含 account_id（舊版 schema），先補上欄位以測試多帳戶隔離行為
                order_cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders);").fetchall()}
                if "account_id" not in order_cols:
                    conn.execute("ALTER TABLE orders ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1;")
                lock_cols = {r["name"] for r in conn.execute("PRAGMA table_info(risk_lockouts);").fetchall()}
                if "account_id" not in lock_cols:
                    conn.execute("ALTER TABLE risk_lockouts ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1;")

                guard = RiskGuard()
                now = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
                order = OrderRequest("2330.TW", "BUY", 5, 1000.0, stop_loss_price=950.0, confirmed_by_user=True)

                # 帳戶 1 連續下 3 筆單並觸發第 4 筆冷靜鎖
                for idx in range(3):
                    res = guard.evaluate_order(
                        conn, order, total_equity=100_000, current_symbol_value=0, daily_realized_pnl=0,
                        now=now + timedelta(minutes=idx * 5), account_id=1,
                    )
                    self.assertTrue(res.allowed)
                    guard.record_order(
                        conn, order, status="FILLED", max_loss_estimate=res.max_loss_estimate,
                        now=now + timedelta(minutes=idx * 5), account_id=1,
                    )

                res_acct1_locked = guard.evaluate_order(
                    conn, order, total_equity=100_000, current_symbol_value=0, daily_realized_pnl=0,
                    now=now + timedelta(minutes=20), account_id=1,
                )
                self.assertFalse(res_acct1_locked.allowed)
                self.assertIsNotNone(res_acct1_locked.locked_until)

                # 帳戶 2 不應受到帳戶 1 的下單次數或冷靜鎖影響
                res_acct2_ok = guard.evaluate_order(
                    conn, order, total_equity=100_000, current_symbol_value=0, daily_realized_pnl=0,
                    now=now + timedelta(minutes=21), account_id=2,
                )
                self.assertTrue(res_acct2_ok.allowed)
                self.assertIsNone(res_acct2_ok.locked_until)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
