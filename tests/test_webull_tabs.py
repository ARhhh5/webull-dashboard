import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from core import db_manager, webull_data


class WebullTabsTest(unittest.TestCase):
    def setUp(self):
        fd, self.db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.remove(self.db)
        self.db_patch = patch.object(db_manager, "DB_PATH", self.db)
        self.db_patch.start()

    def tearDown(self):
        self.db_patch.stop()
        if os.path.exists(self.db):
            os.remove(self.db)

    def render(self, empty=False, missing_prices=False):
        rows, day, summary = webull_data._mock()
        positions, metrics = webull_data.compute_snapshot([] if empty else rows, {} if missing_prices else day, summary)
        portfolio = dict(positions=positions, metrics=metrics, is_mock=True, error="Missing secrets",
                         account_id="DEMO-ACCOUNT", fetched_at=datetime.now())
        orders = pd.DataFrame(webull_data._mock_orders(180), columns=webull_data.ORDER_COLUMNS)
        if empty:
            orders = orders.iloc[:0]
        dividends = pd.DataFrame(columns=["Date", "Symbol", "Dividend"])
        with patch.object(webull_data, "get_portfolio", return_value=portfolio), \
                patch.object(webull_data, "get_order_history", return_value=dict(
                    orders=orders, is_mock=True, error="Missing secrets")), \
                patch.object(webull_data, "get_dividend_history", return_value=dividends):
            app = AppTest.from_file("../pages/2_Webull.py").run(timeout=30)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual([t.label for t in app.tabs], [
            "📊 Dashboard Overview", "📈 Position Performance", "📝 Trade History", "💰 Dividends", "🕒 Sync History"])
        return app

    def test_tab_contents(self):
        app = self.render()
        overview, positions, history, dividends, sync_hist = app.tabs
        self.assertEqual([m.label for m in overview.metric],
                         ["Total Account Value", "Day PnL", "Open PnL", "Cash Balance"])
        self.assertEqual(list(positions.dataframe[0].value.columns), [
            "Symbol", "Quantity", "Average Cost", "Current Price", "Day PnL", "Day PnL %",
            "Open PnL", "Open PnL %", "Previous Close", "Price Change (USD)", "Price Change (%)"])
        table = positions.dataframe[0].value
        for row in table.to_dict("records"):
            change = row["Price Change (USD)"]
            self.assertAlmostEqual(change * row["Quantity"], row["Day PnL"])
            self.assertAlmostEqual(row["Previous Close"] + change, row["Current Price"])
            self.assertAlmostEqual(change / row["Previous Close"] * 100, row["Price Change (%)"])
        self.assertTrue((table["Price Change (USD)"] > 0).any())
        self.assertTrue((table["Price Change (USD)"] < 0).any())
        orders = history.dataframe[0].value
        self.assertEqual(list(orders.columns), ["Symbol", "Side", "Quantity", "Price", "Date"])
        self.assertEqual(set(orders.Side), {"Buy", "Sell"})
        self.assertTrue(orders.Price.isna().any())
        self.assertTrue(any("DEMO" in info.value for info in history.info))
        self.assertTrue(any("estimated" in text.value for text in dividends.caption))
        self.assertEqual(len(overview.dataframe), 0)
        self.assertEqual(len(history.metric), 0)
        self.assertTrue(any("No sync history" in info.value for info in sync_hist.info))

    def test_missing_market_data_stays_blank(self):
        table = self.render(missing_prices=True).tabs[1].dataframe[0].value
        self.assertTrue(table[["Previous Close", "Price Change (USD)", "Price Change (%)"]].isna().all().all())

    def test_empty_positions_and_orders(self):
        app = self.render(empty=True)
        self.assertEqual(len(app.tabs[1].dataframe), 0)
        self.assertEqual(len(app.tabs[2].dataframe), 0)
        self.assertTrue(any("No orders" in info.value for info in app.tabs[2].info))
        self.assertTrue(any("No sync history" in info.value for info in app.tabs[4].info))

    def test_sync_history_tab_shows_records_and_snapshots(self):
        rows, day, summary = webull_data._mock()
        positions, metrics = webull_data.compute_snapshot(rows, day, summary)
        t0 = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)
        pos2 = positions.copy()
        pos2.loc[pos2["Symbol"] == "NVDA", "Last Price"] += 10.0
        pos2["Market Value"] = pos2["Quantity"] * pos2["Last Price"]
        db_manager.save_webull_data({**metrics, "account_id": "ACC-1"},
                                    positions.rename(columns=webull_data.POSITION_DB),
                                    pd.DataFrame(columns=db_manager.WEBULL_ORDER_FIELDS),
                                    synced_at=t0)
        db_manager.save_webull_data({**metrics, "account_id": "ACC-1", "total_value": metrics["total_value"] + 100.0},
                                    pos2.rename(columns=webull_data.POSITION_DB),
                                    pd.DataFrame(columns=db_manager.WEBULL_ORDER_FIELDS),
                                    synced_at=t0 + timedelta(days=5))
        db_manager.log_sync_failure("2FA timeout", account_id="ACC-1", synced_at=t0 + timedelta(days=5, hours=1))

        app = self.render()
        sync_tab = app.tabs[4]
        self.assertEqual([m.label for m in sync_tab.metric],
                         ["Recorded Syncs", "Latest Sync", "Change vs Previous Sync",
                          "Total Value", "Market Value", "Cash", "Open PnL"])
        self.assertEqual(sync_tab.metric[0].value, "3")
        self.assertEqual(sync_tab.metric[2].value, "+$100.00")
        cmp_table = sync_tab.dataframe[0].value
        self.assertEqual(cmp_table.iloc[0]["Symbol"], "NVDA")
        self.assertAlmostEqual(cmp_table.iloc[0]["Change ($)"], 400.0)
        log_table = sync_tab.dataframe[1].value
        self.assertEqual(list(log_table["Status"]), ["FAILED", "SUCCESS", "SUCCESS"])
        self.assertAlmostEqual(log_table.iloc[1]["Change ($)"], 100.0)
        self.assertTrue(pd.isna(log_table.iloc[2]["Change ($)"]))

    def test_compare_sync_positions_handles_new_and_closed_positions(self):
        before = pd.DataFrame([
            {"symbol": "AAPL", "quantity": 10.0, "last_price": 100.0, "market_value": 1000.0},
            {"symbol": "SOLD", "quantity": 5.0, "last_price": 40.0, "market_value": 200.0},
        ])
        after = pd.DataFrame([
            {"symbol": "AAPL", "quantity": 10.0, "last_price": 130.0, "market_value": 1300.0},
            {"symbol": "NEW", "quantity": 2.0, "last_price": 250.0, "market_value": 500.0},
        ])
        cmp = webull_data.compare_sync_positions(before, after).set_index("Symbol")
        self.assertEqual(list(cmp.index), ["NEW", "AAPL", "SOLD"])
        self.assertAlmostEqual(cmp.loc["NEW", "Change ($)"], 500.0)
        self.assertTrue(pd.isna(cmp.loc["NEW", "Change (%)"]))
        self.assertAlmostEqual(cmp.loc["AAPL", "Change ($)"], 300.0)
        self.assertAlmostEqual(cmp.loc["AAPL", "Change (%)"], 30.0)
        self.assertAlmostEqual(cmp.loc["SOLD", "Change ($)"], -200.0)
        self.assertAlmostEqual(cmp.loc["SOLD", "Change (%)"], -100.0)


if __name__ == "__main__":
    unittest.main()
