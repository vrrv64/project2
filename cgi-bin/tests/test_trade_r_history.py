
import sqlite3
import unittest

import trade_r


class ClosedLotRHistoryTests(unittest.TestCase):

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row

        self.db.executescript("""
            CREATE TABLE portfolios (
                id INTEGER PRIMARY KEY
            );

            CREATE TABLE trades (
                id INTEGER PRIMARY KEY,
                portfolio_id INTEGER NOT NULL,
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                type TEXT NOT NULL,
                quantity REAL,
                price REAL,
                fees REAL DEFAULT 0,
                split_numerator INTEGER,
                split_denominator INTEGER
            );

            CREATE TABLE sale_allocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sell_trade_id INTEGER NOT NULL,
                buy_trade_id INTEGER NOT NULL,
                quantity REAL NOT NULL,
                unit_cost REAL NOT NULL,
                cost_basis REAL NOT NULL
            );

            CREATE TABLE trade_r_episode_buys (
                buy_trade_id INTEGER PRIMARY KEY,
                episode_id INTEGER NOT NULL
            );

            CREATE TABLE trade_lot_r_level_progress (
                portfolio_id INTEGER NOT NULL,
                buy_trade_id INTEGER NOT NULL,
                r_level INTEGER NOT NULL,
                reached INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (
                    portfolio_id,
                    buy_trade_id,
                    r_level
                )
            );

            CREATE TABLE trade_lot_r_level_history (
                portfolio_id INTEGER NOT NULL,
                buy_trade_id INTEGER NOT NULL,
                r_level INTEGER NOT NULL,
                reached INTEGER NOT NULL DEFAULT 1,
                progress_updated_at TEXT NOT NULL,
                archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (
                    portfolio_id,
                    buy_trade_id,
                    r_level
                )
            );

            CREATE TABLE trade_r_lot_configs (
                buy_trade_id INTEGER PRIMARY KEY,
                initial_stop REAL NOT NULL,
                current_stop REAL,
                total_initial_risk_amount REAL NOT NULL
            );

            INSERT INTO portfolios VALUES (1);
        """)

    def tearDown(self):
        self.db.close()

    def add_buy(self, buy_id, quantity, date):
        self.db.execute("""
            INSERT INTO trades (
                id, portfolio_id, trade_date,
                symbol, type, quantity, price, fees
            )
            VALUES (?, 1, ?, 'NVDA', 'BUY', ?, 100, 0)
        """, (buy_id, date, quantity))

        self.db.execute("""
            INSERT INTO trade_r_episode_buys
            VALUES (?, ?)
        """, (buy_id, buy_id))

    def add_sell(
        self, sell_id, buy_id, quantity, date
    ):
        self.db.execute("""
            INSERT INTO trades (
                id, portfolio_id, trade_date,
                symbol, type, quantity, price, fees
            )
            VALUES (?, 1, ?, 'NVDA', 'SELL', ?, 110, 0)
        """, (sell_id, date, quantity))

        self.db.execute("""
            INSERT INTO sale_allocations (
                sell_trade_id,
                buy_trade_id,
                quantity,
                unit_cost,
                cost_basis
            )
            VALUES (?, ?, ?, 100, ?)
        """, (
            sell_id,
            buy_id,
            quantity,
            quantity * 100
        ))

    def add_progress(self, buy_id):
        self.db.executemany("""
            INSERT INTO trade_lot_r_level_progress (
                portfolio_id,
                buy_trade_id,
                r_level,
                reached
            )
            VALUES (1, ?, ?, 1)
        """, [
            (buy_id, 1),
            (buy_id, 2),
        ])

    def add_config(self, buy_id):
        self.db.execute("""
            INSERT INTO trade_r_lot_configs (
                buy_trade_id,
                initial_stop,
                current_stop,
                total_initial_risk_amount
            )
            VALUES (?, 90, 105, 100)
        """, (buy_id,))

    def test_partial_sale_retains_active_progress(self):
        self.add_buy(101, 10, "2026-01-01")
        self.add_sell(201, 101, 4, "2026-01-02")
        self.add_progress(101)
        self.add_config(101)

        archived = (
            trade_r.archive_closed_trade_lot_r_progress(
                self.db, 1
            )
        )

        self.assertEqual(archived, [])

        active = self.db.execute("""
            SELECT COUNT(*)
            FROM trade_lot_r_level_progress
            WHERE buy_trade_id = 101
        """).fetchone()[0]

        history = self.db.execute("""
            SELECT COUNT(*)
            FROM trade_lot_r_level_history
            WHERE buy_trade_id = 101
        """).fetchone()[0]

        self.assertEqual(active, 2)
        self.assertEqual(history, 0)

    def test_full_closure_archives_progress(self):
        self.add_buy(101, 10, "2026-01-01")
        self.add_sell(201, 101, 10, "2026-01-02")
        self.add_progress(101)
        self.add_config(101)

        archived = (
            trade_r.archive_closed_trade_lot_r_progress(
                self.db, 1
            )
        )

        self.assertEqual(archived, [101])

        active = self.db.execute("""
            SELECT COUNT(*)
            FROM trade_lot_r_level_progress
            WHERE buy_trade_id = 101
        """).fetchone()[0]

        history = self.db.execute("""
            SELECT COUNT(*)
            FROM trade_lot_r_level_history
            WHERE buy_trade_id = 101
        """).fetchone()[0]

        self.assertEqual(active, 0)
        self.assertEqual(history, 2)

        # Permanent configuration must survive.
        config = self.db.execute("""
            SELECT initial_stop, current_stop,
                   total_initial_risk_amount
            FROM trade_r_lot_configs
            WHERE buy_trade_id = 101
        """).fetchone()

        self.assertEqual(config["initial_stop"], 90)
        self.assertEqual(config["current_stop"], 105)
        self.assertEqual(
            config["total_initial_risk_amount"], 100
        )

    def test_archival_is_idempotent(self):
        self.add_buy(101, 10, "2026-01-01")
        self.add_sell(201, 101, 10, "2026-01-02")
        self.add_progress(101)

        trade_r.archive_closed_trade_lot_r_progress(
            self.db, 1
        )

        trade_r.archive_closed_trade_lot_r_progress(
            self.db, 1
        )

        count = self.db.execute("""
            SELECT COUNT(*)
            FROM trade_lot_r_level_history
            WHERE buy_trade_id = 101
        """).fetchone()[0]

        self.assertEqual(count, 2)

    def test_reopened_symbol_has_independent_progress(self):
        # First NVDA position closes.
        self.add_buy(101, 10, "2026-01-01")
        self.add_sell(201, 101, 10, "2026-01-02")

        # A new NVDA position is opened.
        self.add_buy(102, 5, "2026-01-03")

        self.add_progress(101)
        self.add_progress(102)

        self.add_config(101)
        self.add_config(102)

        archived = (
            trade_r.archive_closed_trade_lot_r_progress(
                self.db, 1
            )
        )

        self.assertEqual(archived, [101])

        old_history = self.db.execute("""
            SELECT COUNT(*)
            FROM trade_lot_r_level_history
            WHERE buy_trade_id = 101
        """).fetchone()[0]

        new_active = self.db.execute("""
            SELECT COUNT(*)
            FROM trade_lot_r_level_progress
            WHERE buy_trade_id = 102
        """).fetchone()[0]

        self.assertEqual(old_history, 2)
        self.assertEqual(new_active, 2)


if __name__ == "__main__":
    unittest.main()

