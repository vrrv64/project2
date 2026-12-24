#!/usr/bin/env python3

import os
import re
import sys
import time
import math
import json
import sqlite3
import urllib.parse
import urllib.request
from datetime import date, timedelta
from urllib.parse import parse_qs

import trade_r

import logging

logging.basicConfig(filename=os.environ.get("SP_LOG_FILE"), level=logging.DEBUG)

BASE_DIR = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "portfolio.db")
MOUNT = os.path.expanduser("~/data")

EPSILON = 0.000000001

VALID_CURRENCIES = {"USD", "INR"}
VALID_TYPES = {"BUY", "SELL", "SPLIT"}

SYMBOL_RE = re.compile(r"^[A-Z0-9.\-]{1,20}$")


# ------------------------------------------------------------
# HTTP / CGI helpers
# ------------------------------------------------------------

def send_json(data, status=200):
    print(f"Status: {status}")
    print("Content-Type: application/json; charset=utf-8")
    print("Cache-Control: no-store")
    print()
    print(json.dumps(data, default=str))


def error(message, status=400):
    send_json({"error": message}, status)
    raise SystemExit


def read_request():
    method = os.environ.get("REQUEST_METHOD", "GET").upper()

    # Query-string parameters are present for both GET and POST.
    query_string = os.environ.get("QUERY_STRING", "")
    query_params = parse_qs(query_string)

    query_data = {
        key: values[-1]
        for key, values in query_params.items()
    }

    if method == "GET":
        return query_data

    if method == "POST":
        length = int(
            os.environ.get("CONTENT_LENGTH", "0")
        )

        body = sys.stdin.read(length)

        body_data = {}

        if body:
            try:
                body_data = json.loads(body)
            except json.JSONDecodeError:
                error("Invalid JSON request.")

        # Combine URL parameters and JSON body.
        #
        # JSON body values take precedence if there is a collision.
        return {
            **query_data,
            **body_data
        }

    error("Unsupported HTTP method.", 405)


# ------------------------------------------------------------
# Database
# ------------------------------------------------------------

def get_db():
    os.makedirs(DATA_DIR, exist_ok=True)

    db = sqlite3.connect(
        DB_PATH,
        timeout=10
    )

    db.row_factory = sqlite3.Row

    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 10000")

    return db


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS portfolios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            name TEXT NOT NULL,

            currency TEXT NOT NULL
                CHECK(currency IN ('USD', 'INR')),

            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );


        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            portfolio_id INTEGER NOT NULL,

            trade_date TEXT NOT NULL,

            symbol TEXT NOT NULL,

            type TEXT NOT NULL
                CHECK(type IN ('BUY', 'SELL', 'SPLIT')),

            quantity REAL,

            price REAL,

            split_numerator INTEGER,

            split_denominator INTEGER,

            notes TEXT,

            tags TEXT,

            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

            FOREIGN KEY(portfolio_id)
                REFERENCES portfolios(id)
                ON DELETE CASCADE
        );


        /*
         * Derived FIFO relationship.
         *
         * One SELL can have many BUYs.
         * One BUY can be consumed by many SELLs.
         */
        CREATE TABLE IF NOT EXISTS sale_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            sell_trade_id INTEGER NOT NULL,

            buy_trade_id INTEGER NOT NULL,

            quantity REAL NOT NULL,

            unit_cost REAL NOT NULL,

            cost_basis REAL NOT NULL,

            FOREIGN KEY(sell_trade_id)
                REFERENCES trades(id)
                ON DELETE CASCADE,

            FOREIGN KEY(buy_trade_id)
                REFERENCES trades(id)
                ON DELETE CASCADE
        );


        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );


        CREATE TABLE IF NOT EXISTS portfolio_group_configs (
            portfolio_id INTEGER PRIMARY KEY,

            version INTEGER NOT NULL DEFAULT 1,

            config_json TEXT NOT NULL,

            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

            FOREIGN KEY(portfolio_id)
                REFERENCES portfolios(id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS portfolio_equity_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            portfolio_id INTEGER NOT NULL,
            recorded_date TEXT NOT NULL,
            equity REAL NOT NULL,
            equity_peak REAL NOT NULL,
            drawdown_percent REAL NOT NULL,
            cash_balance REAL NOT NULL DEFAULT 0,

            UNIQUE(portfolio_id, recorded_date),

            FOREIGN KEY(portfolio_id)
                REFERENCES portfolios(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_trades_portfolio
            ON trades(portfolio_id);

        CREATE INDEX IF NOT EXISTS idx_trades_portfolio_symbol_date
            ON trades(portfolio_id, symbol, trade_date, id);

        CREATE INDEX IF NOT EXISTS idx_alloc_sell
            ON sale_allocations(sell_trade_id);

        CREATE INDEX IF NOT EXISTS idx_alloc_buy
            ON sale_allocations(buy_trade_id);
    """)

    # Optional initial capital migration.
    columns = {
        row["name"]
        for row in db.execute(
            "PRAGMA table_info(portfolios)"
        ).fetchall()
    }

    if "initial_capital" not in columns:
        db.execute("""
            ALTER TABLE portfolios
            ADD COLUMN initial_capital REAL DEFAULT NULL
        """)


    db.executescript("""
        CREATE TABLE IF NOT EXISTS capital_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            portfolio_id INTEGER NOT NULL,
            transaction_date TEXT NOT NULL,
            type TEXT NOT NULL
                CHECK(type IN ('DEPOSIT', 'WITHDRAWAL')),
            amount REAL NOT NULL CHECK(amount > 0),
            units REAL NOT NULL,
            nav REAL NOT NULL,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(portfolio_id)
                REFERENCES portfolios(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_capital_transactions_portfolio
        ON capital_transactions(portfolio_id, transaction_date, id);

        CREATE TABLE IF NOT EXISTS portfolio_nav_state (
            portfolio_id INTEGER PRIMARY KEY,
            units REAL NOT NULL,
            peak_nav REAL NOT NULL DEFAULT 100,
            baseline_equity REAL NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(portfolio_id)
                REFERENCES portfolios(id)
                ON DELETE CASCADE
        );
    """)

    history_columns = {
        row["name"]
        for row in db.execute(
            "PRAGMA table_info(portfolio_equity_history)"
        ).fetchall()
    }

    if "nav" not in history_columns:
        db.execute("""
            ALTER TABLE portfolio_equity_history
            ADD COLUMN nav REAL
        """)

    if "peak_nav" not in history_columns:
        db.execute("""
            ALTER TABLE portfolio_equity_history
            ADD COLUMN peak_nav REAL
        """)

    if "units" not in history_columns:
        db.execute("""
            ALTER TABLE portfolio_equity_history
            ADD COLUMN units REAL
        """)

    if "cash_balance" not in history_columns:
        db.execute("""
            ALTER TABLE portfolio_equity_history
            ADD COLUMN cash_balance REAL NOT NULL DEFAULT 0
        """)

    db.commit()


# ------------------------------------------------------------
# Validation
# ------------------------------------------------------------

def required(data, name):
    value = data.get(name)

    if value is None or str(value).strip() == "":
        error(f"{name} is required.")

    return value


def as_float(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError):
        error(f"{name} must be a number.")

    if not math.isfinite(number):
        error(f"{name} must be a finite number.")

    return number


def as_positive_float(value, name):
    number = as_float(value, name)

    if number <= 0:
        error(f"{name} must be greater than zero.")

    return number


def as_positive_int(value, name):
    try:
        number = int(value)
    except (TypeError, ValueError):
        error(f"{name} must be an integer.")

    if number <= 0:
        error(f"{name} must be greater than zero.")

    return number


def validate_date(value):
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        error("trade_date must be YYYY-MM-DD.")


def validate_symbol(symbol):
    symbol = str(symbol).upper().strip()

    if not SYMBOL_RE.fullmatch(symbol):
        error(
            "Invalid symbol. Use letters, numbers, '.', or '-'."
        )

    return symbol


VALID_FEE_TYPES = {
    "NONE",
    "PER_TRADE",
    "PER_SHARE",
    "PERCENT"
}


def calculate_trade_fee(
    fee_type,
    fee_value,
    quantity,
    price
):
    fee_type = str(fee_type or "NONE").upper()
    fee_value = float(fee_value or 0)

    if fee_type == "NONE":
        return 0.0

    if fee_type == "PER_TRADE":
        return fee_value

    if fee_type == "PER_SHARE":
        return quantity * fee_value

    if fee_type == "PERCENT":
        return (
            quantity * price * fee_value / 100.0
        )

    raise ValueError("Invalid fee type.")


def validate_trade_fee(value):
    fee = as_float(value, "fees")

    if fee < 0:
        error("Transaction fees cannot be negative.")

    return fee


def get_trade_fee(data, portfolio, quantity, price):
    """
    Use explicitly submitted fees when present.
    Otherwise calculate the portfolio default.
    """
    if "fees" in data:
        return validate_trade_fee(data["fees"])

    return calculate_trade_fee(
        portfolio["fee_type"],
        portfolio["fee_value"],
        quantity,
        price
    )

# ------------------------------------------------------------
# Portfolio operations
# ------------------------------------------------------------

def list_portfolios(db):
    rows = db.execute("""
        SELECT id, name, currency, created_at, initial_capital,
        fee_type, fee_value
        FROM portfolios
        ORDER BY name
    """).fetchall()

    return {
        "portfolios": [dict(row) for row in rows]
    }


def create_portfolio(db, data):
    name = str(required(data, "name")).strip()
    currency = str(required(data, "currency")).upper().strip()

    if not name:
        error("Portfolio name cannot be empty.")

    if currency not in VALID_CURRENCIES:
        error("Currency must be USD or INR.")

    initial_capital = data.get("initial_capital")

    if initial_capital in (None, ""):
        initial_capital = None
    else:
        initial_capital = as_positive_float(
            initial_capital,
            "initial_capital"
        )

    cursor = db.execute("""
        INSERT INTO portfolios(name, currency, initial_capital)
        VALUES (?, ?, ?)
    """, (name, currency, initial_capital))

    db.commit()

    row = db.execute("""
        SELECT id, name, currency, created_at, initial_capital,
        fee_type, fee_value
        FROM portfolios
        WHERE id = ?
    """, (cursor.lastrowid,)).fetchone()

    return {
        "portfolio": dict(row)
    }


def get_portfolio(db, portfolio_id):
    row = db.execute("""
        SELECT id, name, currency, created_at, initial_capital,
        fee_type, fee_value
        FROM portfolios
        WHERE id = ?
    """, (portfolio_id,)).fetchone()

    if not row:
        error("Portfolio not found.", 404)

    return dict(row)


def delete_portfolio(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    portfolio = get_portfolio(db, portfolio_id)

    # First confirmation: exact portfolio name
    entered_name = str(
        required(data, "portfolio_name")
    )

    if entered_name != portfolio["name"]:
        error("Portfolio name does not match.")

    # Second confirmation: today's date
    entered_date = str(
        required(data, "confirmation_date")
    )

    try:
        parsed_date = date.fromisoformat(entered_date)
    except ValueError:
        error("Invalid confirmation date.")

    if (
        parsed_date.isoformat() != entered_date
        or entered_date != date.today().isoformat()
    ):
        error("The confirmation date must be today's date.")

    try:
        db.execute("BEGIN IMMEDIATE")

        # Remove archived trade history first.
        db.execute("""
            DELETE FROM trade_r_history
            WHERE portfolio_id = ?
        """, (portfolio_id,))

        # Remove lot configurations that reference trades.
        db.execute("""
            DELETE FROM trade_r_lot_configs
            WHERE buy_trade_id IN (
                SELECT id
                FROM trades
                WHERE portfolio_id = ?
            )
        """, (portfolio_id,))

        # Remove all trades.
        # FIFO allocations and trade-lot R progress cascade.
        db.execute("""
            DELETE FROM trades
            WHERE portfolio_id = ?
        """, (portfolio_id,))

        # Remove the portfolio.
        # Capital, NAV, equity history, holding R levels,
        # group configurations and other portfolio records
        # cascade automatically.
        db.execute("""
            DELETE FROM portfolios
            WHERE id = ?
        """, (portfolio_id,))

        # Remove the portfolio-specific view preference.
        db.execute("""
            DELETE FROM app_settings
            WHERE key = ?
        """, (f"portfolio_view_{portfolio_id}",))

        # If this was the selected portfolio, select another.
        selected_id = get_setting(
            db,
            "selected_portfolio_id"
        )

        if selected_id == str(portfolio_id):

            next_portfolio = db.execute("""
                SELECT id
                FROM portfolios
                ORDER BY id
                LIMIT 1
            """).fetchone()

            if next_portfolio:
                db.execute("""
                    UPDATE app_settings
                    SET value = ?
                    WHERE key = 'selected_portfolio_id'
                """, (str(next_portfolio["id"]),))
            else:
                db.execute("""
                    DELETE FROM app_settings
                    WHERE key = 'selected_portfolio_id'
                """)

        db.commit()

    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "deleted_portfolio_id": portfolio_id,
        "deleted_portfolio_name": portfolio["name"]
    }

def set_initial_capital(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    value = data.get("initial_capital")

    if value in (None, ""):
        capital = None
    else:
        capital = as_positive_float(
            value,
            "initial_capital"
        )

    try:
        db.execute("BEGIN IMMEDIATE")

        db.execute("""
            UPDATE portfolios
            SET initial_capital = ?
            WHERE id = ?
        """, (
            capital,
            portfolio_id
        ))

        if capital is None:

            db.execute("""
                DELETE FROM portfolio_equity_history
                WHERE portfolio_id = ?
            """, (portfolio_id,))

            db.execute("""
                DELETE FROM portfolio_nav_state
                WHERE portfolio_id = ?
            """, (portfolio_id,))

        else:

            # Changing initial capital changes the
            # opening baseline. Always rebuild fully.
            rebuild_portfolio_performance(
                db,
                portfolio_id
            )

        db.commit()

    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    except Exception:
        db.rollback()
        raise

    return {
        "portfolio_id": portfolio_id,
        "initial_capital": capital
    }

def save_portfolio_fees(db, data):
    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    fee_type = str(
        data.get("fee_type") or "NONE"
    ).upper().strip()

    if fee_type not in VALID_FEE_TYPES:
        error("Invalid fee type.")

    fee_value = as_float(
        data.get("fee_value", 0),
        "fee_value"
    )

    if fee_value < 0:
        error("Fee value cannot be negative.")

    if fee_type == "NONE":
        fee_value = 0.0

    db.execute("""
        UPDATE portfolios
        SET
            fee_type = ?,
            fee_value = ?
        WHERE id = ?
    """, (
        fee_type,
        fee_value,
        portfolio_id
    ))

    db.commit()

    return {
        "portfolio_id": portfolio_id,
        "fee_type": fee_type,
        "fee_value": fee_value
    }

def get_allocated_buy_fee(
    db,
    buy_trade_id,
    sell_trade_id,
    allocated_quantity
):
    """
    Allocate BUY fees proportionately to the quantity sold.

    Stock splits are accounted for so that the original
    BUY fee remains correctly distributed across the
    adjusted share quantity.
    """

    buy = db.execute("""
        SELECT
            id,
            symbol,
            trade_date,
            quantity,
            fees
        FROM trades
        WHERE id = ?
          AND type = 'BUY'
    """, (buy_trade_id,)).fetchone()

    sell = db.execute("""
        SELECT id, trade_date
        FROM trades
        WHERE id = ?
          AND type = 'SELL'
    """, (sell_trade_id,)).fetchone()

    if not buy or not sell:
        return 0.0

    original_quantity = float(buy["quantity"])
    original_fees = float(buy["fees"] or 0)

    if original_quantity <= EPSILON:
        return 0.0

    # Account for splits occurring after the BUY
    # and before the SELL.
    splits = db.execute("""
        SELECT
            split_numerator,
            split_denominator
        FROM trades
        WHERE portfolio_id = (
            SELECT portfolio_id
            FROM trades
            WHERE id = ?
        )
          AND symbol = ?
          AND type = 'SPLIT'
          AND (
              trade_date > ?
              OR (
                  trade_date = ?
                  AND id > ?
              )
          )
          AND (
              trade_date < ?
              OR (
                  trade_date = ?
                  AND id < ?
              )
          )
        ORDER BY trade_date, id
    """, (
        buy_trade_id,
        buy["symbol"],
        buy["trade_date"],
        buy["trade_date"],
        buy_trade_id,
        sell["trade_date"],
        sell["trade_date"],
        sell_trade_id
    )).fetchall()

    split_multiplier = 1.0

    for split in splits:
        split_multiplier *= (
            float(split["split_numerator"])
            / float(split["split_denominator"])
        )

    adjusted_quantity = (
        original_quantity * split_multiplier
    )

    if adjusted_quantity <= EPSILON:
        return 0.0

    fee_per_share = (
        original_fees / adjusted_quantity
    )

    return (
        fee_per_share * float(allocated_quantity)
    )


def calculate_sell_realized_pl(db, sell_trade_id):
    """
    Calculate fee-inclusive realized P/L for one SELL.

    Includes:
        - Gross sale proceeds
        - Fee-exclusive FIFO purchase cost
        - Proportionately allocated BUY fees
        - SELL fees (deducted once)
    """

    sell = db.execute("""
        SELECT id, price, fees
        FROM trades
        WHERE id = ?
          AND type = 'SELL'
    """, (sell_trade_id,)).fetchone()

    if not sell:
        return 0.0

    allocations = db.execute("""
        SELECT
            buy_trade_id,
            quantity,
            cost_basis
        FROM sale_allocations
        WHERE sell_trade_id = ?
    """, (sell_trade_id,)).fetchall()

    realized_pl = 0.0

    for allocation in allocations:
        quantity = float(allocation["quantity"])

        realized_pl += (
            quantity * float(sell["price"])
            - float(allocation["cost_basis"])
        )

        realized_pl -= get_allocated_buy_fee(
            db,
            allocation["buy_trade_id"],
            sell_trade_id,
            quantity
        )

    realized_pl -= float(sell["fees"] or 0)

    return realized_pl


def calculate_portfolio_realized_pl(db, portfolio_id):
    """
    Calculate cumulative fee-inclusive realized P/L.
    """

    sells = db.execute("""
        SELECT id
        FROM trades
        WHERE portfolio_id = ?
          AND type = 'SELL'
        ORDER BY trade_date, id
    """, (portfolio_id,)).fetchall()

    return sum(
        calculate_sell_realized_pl(db, row["id"])
        for row in sells
    )


# ------------------------------------------------------------
# Chronological portfolio performance engine
# ------------------------------------------------------------

def collect_portfolio_events(
    db,
    portfolio_id,
    from_date=None
):
    """
    Collect all portfolio events in deterministic processing order.

    Same-day ordering:
        1. BUY / SELL / SPLIT
        2. DIVIDEND / INTEREST
        3. DEPOSIT / WITHDRAWAL

    Within each category, ascending transaction ID.
    """

    events = []

    # --------------------------------------------------------
    # Stock trades
    # --------------------------------------------------------

    rows = db.execute("""
        SELECT
            id,
            trade_date,
            type,
            quantity,
            price,
            fees
        FROM trades
        WHERE portfolio_id = ?
            AND (? IS NULL OR trade_date >= ?)
        ORDER BY trade_date, id
    """, (portfolio_id, from_date, from_date)).fetchall()

    for row in rows:
        events.append({
            "date": row["trade_date"],
            "priority": 1,
            "id": row["id"],
            "source": "TRADE",
            "type": row["type"],
            "quantity": float(row["quantity"] or 0),
            "price": float(row["price"] or 0),
            "fees": float(row["fees"] or 0)
        })

    # --------------------------------------------------------
    # Dividends and interest
    # --------------------------------------------------------

    rows = db.execute("""
        SELECT
            id,
            transaction_date,
            type,
            amount
        FROM portfolio_income
        WHERE portfolio_id = ?
            AND (? IS NULL OR transaction_date >= ?)
        ORDER BY transaction_date, id
    """, (portfolio_id, from_date, from_date)).fetchall()

    for row in rows:
        events.append({
            "date": row["transaction_date"],
            "priority": 2,
            "id": row["id"],
            "source": "INCOME",
            "type": row["type"],
            "amount": float(row["amount"])
        })

    # --------------------------------------------------------
    # Capital transactions
    # --------------------------------------------------------

    rows = db.execute("""
        SELECT
            id,
            transaction_date,
            type,
            amount
        FROM capital_transactions
        WHERE portfolio_id = ?
            AND (? IS NULL OR transaction_date >= ?)
        ORDER BY transaction_date, id
    """, (portfolio_id, from_date, from_date)).fetchall()

    for row in rows:
        events.append({
            "date": row["transaction_date"],
            "priority": 3,
            "id": row["id"],
            "source": "CAPITAL",
            "type": row["type"],
            "amount": float(row["amount"])
        })

    # --------------------------------------------------------
    # Deterministic chronological ordering
    # --------------------------------------------------------

    events.sort(
        key=lambda event: (
            event["date"],
            event["priority"],
            event["id"]
        )
    )

    return events


def rebuild_portfolio_performance(
    db,
    portfolio_id,
    from_date=None
):
    """
    Rebuild realized portfolio performance.

    Full rebuild:
        from_date=None

    Incremental rebuild:
        Resume from the last snapshot before from_date.

    The caller must manage the database transaction.
    FIFO allocations must already be rebuilt.
    """

    portfolio = get_portfolio(
        db,
        portfolio_id
    )

    initial_capital = portfolio["initial_capital"]

    if initial_capital is None:
        raise ValueError(
            "Initial capital must be configured before "
            "rebuilding portfolio performance."
        )

    initial_capital = float(initial_capital)

    if (
        not math.isfinite(initial_capital)
        or initial_capital <= 0
    ):
        raise ValueError(
            "Initial capital must be greater than zero."
        )

    # Validate incremental date.
    if from_date is not None:
        try:
            parsed_date = date.fromisoformat(
                str(from_date)
            )
        except (TypeError, ValueError):
            raise ValueError(
                "Invalid performance rebuild date."
            )

        if parsed_date.isoformat() != str(from_date):
            raise ValueError(
                "Invalid performance rebuild date."
            )

    # Find the earliest event in the portfolio.
    earliest_row = db.execute("""
        SELECT MIN(event_date) AS earliest_date
        FROM (
            SELECT trade_date AS event_date
            FROM trades
            WHERE portfolio_id = ?

            UNION ALL

            SELECT transaction_date AS event_date
            FROM portfolio_income
            WHERE portfolio_id = ?

            UNION ALL

            SELECT transaction_date AS event_date
            FROM capital_transactions
            WHERE portfolio_id = ?
        )
    """, (
        portfolio_id,
        portfolio_id,
        portfolio_id
    )).fetchone()

    earliest_date = earliest_row["earliest_date"]

    expected_baseline_date = None

    if earliest_date:
        expected_baseline_date = (
            date.fromisoformat(earliest_date)
            - timedelta(days=1)
        ).isoformat()

    incremental = False
    snapshot = None

    # --------------------------------------------------------
    # Decide whether incremental rebuilding is safe.
    # --------------------------------------------------------

    if from_date is not None and expected_baseline_date:

        first_history = db.execute("""
            SELECT recorded_date
            FROM portfolio_equity_history
            WHERE portfolio_id = ?
            ORDER BY recorded_date
            LIMIT 1
        """, (portfolio_id,)).fetchone()

        # The existing opening baseline must still match
        # the current earliest event.
        if (
            first_history is not None
            and first_history["recorded_date"]
                == expected_baseline_date
            and from_date > expected_baseline_date
        ):

            snapshot = db.execute("""
                SELECT
                    recorded_date,
                    equity,
                    equity_peak,
                    cash_balance,
                    nav,
                    peak_nav,
                    units
                FROM portfolio_equity_history
                WHERE portfolio_id = ?
                  AND recorded_date < ?
                ORDER BY recorded_date DESC
                LIMIT 1
            """, (
                portfolio_id,
                from_date
            )).fetchone()

            if snapshot is not None:
                incremental = True

    # --------------------------------------------------------
    # Restore state or initialize a full rebuild.
    # --------------------------------------------------------

    if incremental:

        equity = float(snapshot["equity"])
        equity_peak = float(snapshot["equity_peak"])
        cash_balance = float(snapshot["cash_balance"])
        nav = float(snapshot["nav"])
        peak_nav = float(snapshot["peak_nav"])
        units = float(snapshot["units"])

        baseline_date = expected_baseline_date

        # Retain all snapshots before the rebuild date.
        db.execute("""
            DELETE FROM portfolio_equity_history
            WHERE portfolio_id = ?
              AND recorded_date >= ?
        """, (
            portfolio_id,
            from_date
        ))

        # Fetch only events that need replaying.
        events = collect_portfolio_events(
            db,
            portfolio_id,
            from_date
        )

    else:

        # Full rebuild / recovery.
        equity = initial_capital
        cash_balance = initial_capital

        nav = 100.0
        peak_nav = 100.0
        units = initial_capital / 100.0

        equity_peak = initial_capital

        baseline_date = expected_baseline_date

        events = collect_portfolio_events(
            db,
            portfolio_id
        )

        db.execute("""
            DELETE FROM portfolio_equity_history
            WHERE portfolio_id = ?
        """, (portfolio_id,))

        # Opening baseline snapshot.
        if baseline_date is not None:

            db.execute("""
                INSERT INTO portfolio_equity_history (
                    portfolio_id,
                    recorded_date,
                    equity,
                    equity_peak,
                    drawdown_percent,
                    nav,
                    peak_nav,
                    units,
                    cash_balance
                )
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)
            """, (
                portfolio_id,
                baseline_date,
                equity,
                equity_peak,
                nav,
                peak_nav,
                units,
                cash_balance
            ))

    # --------------------------------------------------------
    # Process events one by one.
    #
    # Store one final snapshot per transaction date.
    # --------------------------------------------------------

    current_date = None

    def save_daily_snapshot(recorded_date):

        nonlocal equity_peak
        nonlocal peak_nav

        if equity <= EPSILON:
            raise ValueError(
                "Realized equity must remain positive "
                "to maintain valid NAV."
            )

        if cash_balance < -EPSILON:
            raise ValueError(
                "Transaction would result in negative "
                "cash balance on {}.".format(recorded_date)
            )

        nav_value = equity / units

        if not math.isfinite(nav_value) or nav_value <= 0:
            raise ValueError(
                "Invalid NAV on {}.".format(recorded_date)
            )

        equity_peak = max(
            equity_peak,
            equity
        )

        peak_nav = max(
            peak_nav,
            nav_value
        )

        drawdown_percent = (
            (nav_value / peak_nav - 1.0) * 100.0
        )

        db.execute("""
            INSERT INTO portfolio_equity_history (
                portfolio_id,
                recorded_date,
                equity,
                equity_peak,
                drawdown_percent,
                nav,
                peak_nav,
                units,
                cash_balance
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            portfolio_id,
            recorded_date,
            equity,
            equity_peak,
            drawdown_percent,
            nav_value,
            peak_nav,
            units,
            max(0.0, cash_balance)
        ))

    for event in events:

        event_date = event["date"]

        # Save the completed previous day before
        # processing the next day's events.

        if (
            current_date is not None
            and event_date != current_date
        ):
            save_daily_snapshot(current_date)

        current_date = event_date

        # ----------------------------------------------------
        # STOCK TRADES
        # ----------------------------------------------------

        if event["source"] == "TRADE":

            trade_type = event["type"]

            quantity = event["quantity"]
            price = event["price"]
            fees = event["fees"]

            if trade_type == "BUY":

                cash_balance -= (
                    quantity * price + fees
                )

            elif trade_type == "SELL":

                # Actual net cash proceeds.
                cash_balance += (
                    quantity * price - fees
                )

                # Realized P&L from authoritative FIFO
                # allocations, including allocated BUY fees.
                realized_pl = calculate_sell_realized_pl(
                    db,
                    event["id"]
                )

                equity += realized_pl

            elif trade_type == "SPLIT":

                # No cash or realized equity impact.
                pass

        # ----------------------------------------------------
        # DIVIDENDS AND INTEREST
        # ----------------------------------------------------

        elif event["source"] == "INCOME":

            amount = event["amount"]

            cash_balance += amount
            equity += amount

        # ----------------------------------------------------
        # DEPOSITS AND WITHDRAWALS
        # ----------------------------------------------------

        elif event["source"] == "CAPITAL":

            amount = event["amount"]

            if equity <= EPSILON or units <= EPSILON:
                raise ValueError(
                    "Cannot process a capital transaction "
                    "when portfolio equity or NAV units "
                    "are exhausted."
                )

            # NAV immediately before the capital flow.
            nav_before = equity / units

            units_delta = amount / nav_before

            if event["type"] == "DEPOSIT":

                cash_balance += amount
                equity += amount
                units += units_delta

            elif event["type"] == "WITHDRAWAL":

                cash_balance -= amount
                equity -= amount
                units -= units_delta

                if cash_balance < -EPSILON:
                    raise ValueError(
                        "Withdrawal transaction #{} on {} "
                        "exceeds available cash.".format(
                            event["id"],
                            event_date
                        )
                    )

                if units <= EPSILON:
                    raise ValueError(
                        "Withdrawal transaction #{} would "
                        "redeem all portfolio NAV units."
                        .format(event["id"])
                    )

            # Update historical NAV and units associated
            # with this capital transaction.
            #
            # units stores the absolute number of units
            # issued or redeemed, as in the existing schema.

            db.execute("""
                UPDATE capital_transactions
                SET
                    nav = ?,
                    units = ?
                WHERE id = ?
                  AND portfolio_id = ?
            """, (
                nav_before,
                units_delta,
                event["id"],
                portfolio_id
            ))

        # ----------------------------------------------------
        # Validate after every individual event.
        # ----------------------------------------------------

        if cash_balance < -EPSILON:

            raise ValueError(
                "Transaction #{} on {} would result in "
                "negative cash balance.".format(
                    event["id"],
                    event_date
                )
            )

        if equity <= EPSILON:

            raise ValueError(
                "Transaction #{} on {} would result in "
                "non-positive realized equity.".format(
                    event["id"],
                    event_date
                )
            )

        if units <= EPSILON:

            raise ValueError(
                "Transaction #{} on {} would result in "
                "invalid NAV units.".format(
                    event["id"],
                    event_date
                )
            )

        # Prevent tiny floating-point negative balances.
        if abs(cash_balance) <= EPSILON:
            cash_balance = 0.0

    # --------------------------------------------------------
    # Save final transaction date
    # --------------------------------------------------------

    if current_date is not None:
        save_daily_snapshot(current_date)

    # --------------------------------------------------------
    # Update current NAV state.
    #
    # Retained temporarily for backward compatibility.
    # --------------------------------------------------------

    db.execute("""
        INSERT INTO portfolio_nav_state (
            portfolio_id,
            units,
            peak_nav,
            baseline_equity,
            updated_at
        )
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)

        ON CONFLICT(portfolio_id)
        DO UPDATE SET
            units = excluded.units,
            peak_nav = excluded.peak_nav,
            baseline_equity = excluded.baseline_equity,
            updated_at = CURRENT_TIMESTAMP
    """, (
        portfolio_id,
        units,
        peak_nav,
        initial_capital
    ))

    return {
        "portfolio_id": portfolio_id,
        "initial_capital": initial_capital,
        "baseline_date": baseline_date,
        "equity": equity,
        "cash_balance": max(0.0, cash_balance),
        "nav": equity / units,
        "peak_nav": peak_nav,
        "equity_peak": equity_peak,
        "drawdown_percent": (
            (equity / units / peak_nav - 1.0) * 100.0
        ),
        "units": units,
        "event_count": len(events)
    }

def rebuild_portfolio_performance_if_enabled(
    db,
    portfolio_id,
    from_date
):
    portfolio = get_portfolio(
        db,
        portfolio_id
    )

    if portfolio["initial_capital"] is None:
        return None

    return rebuild_portfolio_performance(
        db,
        portfolio_id,
        from_date
    )

def get_normalized_trade_r_configs(db, portfolio_id):
    """
    Return fee-exclusive R configurations for every BUY lot.

    Uses the same normalization logic as the R tracker.
    """

    lots = trade_r.get_trade_lot_performance(
        db,
        portfolio_id
    )

    return {
        lot["buy_trade_id"]: lot["config"]
        for lot in lots
    }

# ------------------------------------------------------------
# FIFO engine
# ------------------------------------------------------------

def rebuild_fifo(db, portfolio_id):
    """
    Rebuild all FIFO allocations for one portfolio.

    Trades remain the source of truth.

    For each symbol we process transactions chronologically.

    BUY:
        creates a FIFO lot.

    SPLIT:
        adjusts every currently-open lot:
            quantity *= numerator / denominator
            unit_cost *= denominator / numerator

    SELL:
        consumes lots from oldest to newest.

    This is deliberately rebuilt whenever a trade is added.
    That means inserting a historical trade or split does not
    leave stale FIFO allocations behind.
    """

    db.execute("""
        DELETE FROM sale_allocations
        WHERE sell_trade_id IN (
            SELECT id
            FROM trades
            WHERE portfolio_id = ?
        )
    """, (portfolio_id,))

    trades = db.execute("""
        SELECT *
        FROM trades
        WHERE portfolio_id = ?
        ORDER BY symbol, trade_date, id
    """, (portfolio_id,)).fetchall()

    lots_by_symbol = {}

    for trade in trades:
        symbol = trade["symbol"]

        if symbol not in lots_by_symbol:
            lots_by_symbol[symbol] = []

        lots = lots_by_symbol[symbol]

        trade_type = trade["type"]

        if trade_type == "BUY":
            quantity = float(trade["quantity"])
            price = float(trade["price"])

            lots.append({
                "buy_trade_id": trade["id"],
                "quantity": quantity,
                "unit_cost": price
            })

        elif trade_type == "SPLIT":
            numerator = trade["split_numerator"]
            denominator = trade["split_denominator"]

            multiplier = (
                float(numerator) /
                float(denominator)
            )

            cost_multiplier = (
                float(denominator) /
                float(numerator)
            )

            for lot in lots:
                lot["quantity"] *= multiplier
                lot["unit_cost"] *= cost_multiplier

        elif trade_type == "SELL":
            remaining = float(trade["quantity"])

            while remaining > EPSILON:

                # Remove empty lots.
                while (
                    lots and
                    lots[0]["quantity"] <= EPSILON
                ):
                    lots.pop(0)

                if not lots:
                    raise ValueError(
                        f"Insufficient holdings of {symbol} "
                        f"for SELL transaction #{trade['id']}."
                    )

                lot = lots[0]

                consumed = min(
                    remaining,
                    lot["quantity"]
                )

                cost_basis = (
                    consumed *
                    lot["unit_cost"]
                )

                db.execute("""
                    INSERT INTO sale_allocations(
                        sell_trade_id,
                        buy_trade_id,
                        quantity,
                        unit_cost,
                        cost_basis
                    )
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    trade["id"],
                    lot["buy_trade_id"],
                    consumed,
                    lot["unit_cost"],
                    cost_basis
                ))

                lot["quantity"] -= consumed
                remaining -= consumed

    # If we reach this point the entire portfolio is valid.
    return lots_by_symbol


def get_portfolio_metrics(
    db,
    portfolio_id,
    valuation=None
):
    """
    Return portfolio metrics.

    Performance history is maintained exclusively by
    rebuild_portfolio_performance().

    This function is read-only with respect to performance
    history and NAV state.

    Unrealized P&L and market valuation do not affect
    realized performance.
    """

    portfolio = get_portfolio(
        db,
        portfolio_id
    )

    capital = portfolio["initial_capital"]

    # --------------------------------------------------------
    # Realized trading P&L from authoritative FIFO allocations.
    # --------------------------------------------------------

    realized_pl = calculate_portfolio_realized_pl(
        db,
        portfolio_id
    )

    # --------------------------------------------------------
    # Income breakdown
    # --------------------------------------------------------

    income_row = db.execute("""
        SELECT
            COALESCE(SUM(amount), 0) AS total_income,

            COALESCE(SUM(
                CASE
                    WHEN type = 'DIVIDEND'
                    THEN amount
                    ELSE 0
                END
            ), 0) AS dividend_income,

            COALESCE(SUM(
                CASE
                    WHEN type = 'INTEREST'
                    THEN amount
                    ELSE 0
                END
            ), 0) AS interest_income

        FROM portfolio_income
        WHERE portfolio_id = ?
    """, (portfolio_id,)).fetchone()

    total_income = float(
        income_row["total_income"]
    )

    dividend_income = float(
        income_row["dividend_income"]
    )

    interest_income = float(
        income_row["interest_income"]
    )

    portfolio_realized_profit = (
        realized_pl + total_income
    )

    # --------------------------------------------------------
    # Capital contributions and withdrawals
    # --------------------------------------------------------

    capital_flow = db.execute("""
        SELECT
            COALESCE(
                SUM(
                    CASE
                        WHEN type = 'DEPOSIT'
                            THEN amount

                        WHEN type = 'WITHDRAWAL'
                            THEN -amount

                        ELSE 0
                    END
                ),
                0
            ) AS net_contributions

        FROM capital_transactions
        WHERE portfolio_id = ?
    """, (portfolio_id,)).fetchone()

    net_contributions = float(
        capital_flow["net_contributions"]
    )

    # --------------------------------------------------------
    # Initial capital not configured
    # --------------------------------------------------------

    if capital is None:

        return {
            "enabled": False,
            "realized_pl": realized_pl,
            "available_cash": None,
            "current_equity": None,
            "equity_peak": None,
            "drawdown_percent": None,
            "nav": None,
            "peak_nav": None,
            "units": None,
            "net_contributions": net_contributions,
            "trading_capital": None,
            "total_income": total_income,
            "dividend_income": dividend_income,
            "interest_income": interest_income,
            "portfolio_realized_profit":
                portfolio_realized_profit
        }

    capital = float(capital)

    # --------------------------------------------------------
    # Read the latest authoritative performance snapshot.
    # --------------------------------------------------------

    history = db.execute("""
        SELECT
            recorded_date,
            equity,
            equity_peak,
            drawdown_percent,
            cash_balance,
            nav,
            peak_nav,
            units

        FROM portfolio_equity_history

        WHERE portfolio_id = ?

        ORDER BY recorded_date DESC, id DESC

        LIMIT 1
    """, (portfolio_id,)).fetchone()

    # --------------------------------------------------------
    # Performance values from reconstructed history.
    # --------------------------------------------------------

    if history is not None:

        current_equity = float(
            history["equity"]
        )

        available_cash = float(
            history["cash_balance"]
        )

        equity_peak = float(
            history["equity_peak"]
        )

        drawdown_percent = float(
            history["drawdown_percent"]
        )

        nav = (
            float(history["nav"])
            if history["nav"] is not None
            else None
        )

        peak_nav = (
            float(history["peak_nav"])
            if history["peak_nav"] is not None
            else None
        )

        units = (
            float(history["units"])
            if history["units"] is not None
            else None
        )

    else:

        # ----------------------------------------------------
        # Fallback for portfolios without reconstructed
        # performance history.
        #
        # This is a temporary compatibility fallback.
        # Patch 2 transaction integration will ensure that
        # configured portfolios are rebuilt when their
        # transactions are modified.
        # ----------------------------------------------------

        current_equity = (
            capital
            + net_contributions
            + realized_pl
            + total_income
        )

        cash_row = db.execute("""
            SELECT
                COALESCE(
                    SUM(
                        CASE
                            WHEN type = 'BUY'
                                THEN quantity * price + fees

                            WHEN type = 'SELL'
                                THEN -(quantity * price - fees)

                            ELSE 0
                        END
                    ),
                    0
                ) AS net_cash_used

            FROM trades
            WHERE portfolio_id = ?
        """, (portfolio_id,)).fetchone()

        available_cash = (
            capital
            + net_contributions
            - float(cash_row["net_cash_used"])
            + total_income
        )

        equity_peak = None
        drawdown_percent = None
        nav = None
        peak_nav = None
        units = None

    # --------------------------------------------------------
    # Preserve existing dashboard response fields.
    # --------------------------------------------------------

    trading_capital = current_equity

    return {
        "enabled": True,

        "realized_pl": realized_pl,

        "available_cash": available_cash,

        "current_equity": current_equity,

        "equity_peak": equity_peak,

        "drawdown_percent": drawdown_percent,

        "nav": nav,

        "peak_nav": peak_nav,

        "units": units,

        "net_contributions": net_contributions,

        "trading_capital": trading_capital,

        "total_income": total_income,

        "dividend_income": dividend_income,

        "interest_income": interest_income,

        "portfolio_realized_profit":
            portfolio_realized_profit
    }

def create_trade(db, data):
    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    portfolio = get_portfolio(db, portfolio_id)

    trade_date = required(data, "trade_date")
    validate_date(trade_date)

    trade_type = str(
        required(data, "type")
    ).upper()

    if trade_type not in VALID_TYPES:
        error("type must be BUY, SELL, or SPLIT.")

    symbol = validate_symbol(
        required(data, "symbol")
    )

    notes = str(data.get("notes") or "").strip()
    tags = str(data.get("tags") or "").strip()

    quantity = None
    price = None
    split_numerator = None
    split_denominator = None

    if trade_type in {"BUY", "SELL"}:
        quantity = as_positive_float(
            required(data, "quantity"),
            "quantity"
        )

        price = as_float(
            required(data, "price"),
            "price"
        )

        fees = get_trade_fee(
            data,
            portfolio,
            quantity,
            price
        )

        if price < 0:
            error("price cannot be negative.")

    else:
        split_numerator = as_positive_int(
            required(data, "split_numerator"),
            "split_numerator"
        )

        split_denominator = as_positive_int(
            required(data, "split_denominator"),
            "split_denominator"
        )

        fees = 0.0

    try:
        db.execute("BEGIN IMMEDIATE")

        # -------------------------------------------------
        # 1. Insert the transaction.
        # -------------------------------------------------

        cursor = db.execute("""
            INSERT INTO trades(
                portfolio_id,
                trade_date,
                symbol,
                type,
                quantity,
                price,
                fees,
                split_numerator,
                split_denominator,
                notes,
                tags
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            portfolio_id,
            trade_date,
            symbol,
            trade_type,
            quantity,
            price,
            fees,
            split_numerator,
            split_denominator,
            notes,
            tags
        ))

        trade_id = cursor.lastrowid

        # -------------------------------------------------
        # 2. Rebuild authoritative FIFO allocations.
        # -------------------------------------------------

        rebuild_fifo(
            db,
            portfolio_id
        )

        # -------------------------------------------------
        # 3. Adjust individual BUY-lot stops for splits.
        # -------------------------------------------------

        if trade_type == "SPLIT":

            multiplier = (
                float(split_numerator) /
                float(split_denominator)
            )

            trade_r.adjust_trade_lot_stops_for_split(
                db,
                portfolio_id,
                symbol,
                multiplier,
                trade_id
            )

        # -------------------------------------------------
        # 4. Archive R-level progress for fully closed
        #    BUY lots.
        # -------------------------------------------------

        trade_r.archive_closed_trade_lot_r_progress(
            db,
            portfolio_id
        )

        rebuild_portfolio_performance_if_enabled(
            db,
            portfolio_id,
            trade_date
        )

        # -------------------------------------------------
        # 5. Commit everything atomically.
        # -------------------------------------------------

        db.commit()

    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    except sqlite3.Error as exc:
        db.rollback()
        error(f"Database error: {exc}", 500)

    row = db.execute("""
        SELECT *
        FROM trades
        WHERE id = ?
    """, (trade_id,)).fetchone()

    return {
        "trade": dict(row),
        "portfolio": portfolio
    }

# ------------------------------------------------------------
# Holdings
# ------------------------------------------------------------

def get_holdings(db, portfolio_id):
    portfolio = get_portfolio(db, portfolio_id)

    # rebuild_fifo is normally already up to date, but rebuilding
    # here also makes this function safe after importing old data.
    try:
        lots_by_symbol = rebuild_fifo(db, portfolio_id)
        db.commit()
    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    holdings = []

    for symbol, lots in sorted(lots_by_symbol.items()):
        total_quantity = 0.0
        total_cost = 0.0

        for lot in lots:
            if lot["quantity"] <= EPSILON:
                continue

            total_quantity += lot["quantity"]

            total_cost += (
                lot["quantity"] *
                lot["unit_cost"]
            )

        if total_quantity <= EPSILON:
            continue

        holdings.append({
            "symbol": symbol,
            "quantity": total_quantity,
            "cost_basis": total_cost,
            "average_cost": (
                total_cost /
                total_quantity
            ),
            "currency": portfolio["currency"]
        })

    return holdings

# ------------------------------------------------------------
# Current holding trades
# ------------------------------------------------------------

def get_holding_trades(db, portfolio_id, symbol):
    portfolio = get_portfolio(db, portfolio_id)

    symbol = validate_symbol(symbol)

    try:
        lots_by_symbol = rebuild_fifo(
            db,
            portfolio_id
        )
        db.commit()

    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    lots = lots_by_symbol.get(symbol, [])

    if not lots:
        return []

    buy_trade_ids = [
        lot["buy_trade_id"]
        for lot in lots
        if lot["quantity"] > EPSILON
    ]

    if not buy_trade_ids:
        return []

    placeholders = ",".join(
        "?" for _ in buy_trade_ids
    )

    rows = db.execute(f"""
        SELECT
            id,
            trade_date,
            symbol,
            type,
            quantity,
            price,
            fees,
            notes,
            tags
        FROM trades
        WHERE id IN ({placeholders})
        ORDER BY trade_date, id
    """, buy_trade_ids).fetchall()

    trades_by_id = {
        row["id"]: dict(row)
        for row in rows
    }

    result = []

    for lot in lots:
        quantity = float(lot["quantity"])

        if quantity <= EPSILON:
            continue

        trade = trades_by_id.get(
            lot["buy_trade_id"]
        )

        if not trade:
            continue

        result.append({
            "trade_id": trade["id"],
            "trade_date": trade["trade_date"],
            "symbol": trade["symbol"],
            "type": trade["type"],

            # This is the quantity still contributing
            # to the current holding, not necessarily the
            # original BUY quantity.
            "quantity": quantity,

            # FIFO lot cost after any stock splits.
            "price": float(lot["unit_cost"]),

            "currency": portfolio["currency"],

            "original_quantity": (
                float(trade["quantity"])
                if trade["quantity"] is not None
                else None
            ),

            "original_price": (
                float(trade["price"])
                if trade["price"] is not None
                else None
            ),

            "notes": trade["notes"],
            "tags": trade["tags"]
        })

    return result

# ------------------------------------------------------------
# Transaction history
# ------------------------------------------------------------


def get_trades(db, portfolio_id):
    portfolio = get_portfolio(db, portfolio_id)

    rows = db.execute("""
        SELECT
            id,
            portfolio_id,
            trade_date,
            symbol,
            type,
            quantity,
            price,
            fees,
            split_numerator,
            split_denominator,
            notes,
            tags,
            created_at
        FROM trades
        WHERE portfolio_id = ?
        ORDER BY trade_date DESC, id DESC
        LIMIT 10
    """, (portfolio_id,)).fetchall()

    trades = []

    normalized_r_configs = get_normalized_trade_r_configs(
        db,
        portfolio_id
    )

    for row in rows:
        item = dict(row)
        item["currency"] = portfolio["currency"]

        # BUY and SPLIT transactions have no realized
        # performance values.
        item["realized_pl"] = None
        item["realized_pl_percent"] = None
        item["realized_r"] = None

        if item["type"] == "SELL":

            allocation = db.execute("""
                SELECT
                    COUNT(sa.id) AS allocation_count,

                    COUNT(cfg.buy_trade_id)
                        AS configured_count,

                    COALESCE(
                        SUM(
                            sa.quantity * s.price
                            - sa.cost_basis
                        ),
                        0
                    ) AS proceeds_minus_cost,

                    COALESCE(
                        SUM(sa.cost_basis),
                        0
                    ) AS allocated_cost_basis

                FROM trades s

                LEFT JOIN sale_allocations sa
                    ON sa.sell_trade_id = s.id

                LEFT JOIN trade_r_lot_configs cfg
                    ON cfg.buy_trade_id = sa.buy_trade_id

                WHERE s.id = ?
                  AND s.portfolio_id = ?
                  AND s.type = 'SELL'

            """, (
                item["id"],
                portfolio_id
            )).fetchone()

            allocation_count = allocation["allocation_count"]

            risk_rows = db.execute("""
                SELECT buy_trade_id, quantity
                FROM sale_allocations
                WHERE sell_trade_id = ?
            """, (item["id"],)).fetchall()

            initial_risk = 0.0
            has_valid_risk = bool(risk_rows)

            for risk_row in risk_rows:
                config = normalized_r_configs.get(
                    risk_row["buy_trade_id"]
                )

                if (
                    not config
                    or not config.get(
                        "risk_configuration_valid",
                        False
                    )
                ):
                    has_valid_risk = False
                    break

                risk_per_share = float(
                    config["initial_risk_per_share"]
                )

                if risk_per_share <= EPSILON:
                    has_valid_risk = False
                    break

                initial_risk += (
                    float(risk_row["quantity"])
                    * risk_per_share
                )

            realized_pl = calculate_sell_realized_pl(
                db,
                item["id"]
            )

            cost_basis = float(
                allocation["allocated_cost_basis"]
            )

            item["realized_pl"] = realized_pl

            if cost_basis > EPSILON:
                item["realized_pl_percent"] = (
                    realized_pl / cost_basis * 100.0
                )

            # R is valid only if every allocated BUY lot
            # has an R configuration.

            if (
                allocation_count > 0
                and has_valid_risk
                and initial_risk > EPSILON
            ):
                item["realized_r"] = (
                    realized_pl / initial_risk
                )

        trades.append(item)

    return trades


# ------------------------------------------------------------
# Reporting-ready FIFO allocation endpoint
# ------------------------------------------------------------

def get_allocations(db, portfolio_id):
    get_portfolio(db, portfolio_id)

    rows = db.execute("""
        SELECT
            a.id,
            a.sell_trade_id,
            a.buy_trade_id,
            a.quantity,
            a.unit_cost,
            a.cost_basis,

            s.trade_date AS sell_date,
            s.symbol AS symbol,
            s.price AS sell_price,
            s.fees AS sell_fees,
            s.quantity AS sell_quantity,

            b.trade_date AS buy_date,
            b.price AS original_buy_price,
            b.fees AS buy_fees

        FROM sale_allocations a

        JOIN trades s
            ON s.id = a.sell_trade_id

        JOIN trades b
            ON b.id = a.buy_trade_id

        WHERE s.portfolio_id = ?

        ORDER BY
            s.trade_date,
            s.id,
            a.id
    """, (portfolio_id,)).fetchall()

    allocations = []

    for row in rows:
        item = dict(row)

        item["proceeds"] = (
            item["quantity"] *
            item["sell_price"]
        )

        item["realized_pl"] = (
            item["proceeds"]
            - item["cost_basis"]
            - get_allocated_buy_fee(
                db,
                item["buy_trade_id"],
                item["sell_trade_id"],
                item["quantity"]
            )
            - (
                float(item["sell_fees"] or 0)
                * item["quantity"]
                / float(item["sell_quantity"])
            )
        )

        allocations.append(item)

    return allocations

def protect_archived_trade(db, portfolio_id, symbol, trade_date):
    row = db.execute("""
        SELECT episode_id
        FROM trade_r_history
        WHERE portfolio_id = ?
          AND symbol = ?
          AND ? BETWEEN opened_date AND closed_date
        LIMIT 1
    """, (
        portfolio_id,
        symbol,
        trade_date
    )).fetchone()

    if row:
        error(
            "This transaction belongs to an archived R episode. "
            "Editing or deleting it is disabled to protect "
            "historical trade analytics.",
            409
        )

def update_trade(db, data):
    trade_id = as_positive_int(
        required(data, "trade_id"),
        "trade_id"
    )

    existing = db.execute("""
        SELECT *
        FROM trades
        WHERE id = ?
    """, (trade_id,)).fetchone()

    if not existing:
        error("Transaction not found.", 404)

    protect_archived_trade(
        db,
        existing["portfolio_id"],
        existing["symbol"],
        existing["trade_date"]
    )

    portfolio_id = existing["portfolio_id"]
    portfolio = get_portfolio(db, portfolio_id)

    trade_date = required(data, "trade_date")
    validate_date(trade_date)

    trade_type = str(
        required(data, "type")
    ).upper()

    if trade_type not in VALID_TYPES:
        error("type must be BUY, SELL, or SPLIT.")

    symbol = validate_symbol(
        required(data, "symbol")
    )

    protect_archived_trade(
        db,
        existing["portfolio_id"],
        symbol,
        trade_date
    )

    notes = str(
        data.get("notes") or ""
    ).strip()

    tags = str(
        data.get("tags") or ""
    ).strip()

    quantity = None
    price = None
    split_numerator = None
    split_denominator = None

    if trade_type in {"BUY", "SELL"}:

        quantity = as_positive_float(
            required(data, "quantity"),
            "quantity"
        )

        price = as_float(
            required(data, "price"),
            "price"
        )

        fees = get_trade_fee(
            data,
            portfolio,
            quantity,
            price
        )

        if price < 0:
            error("price cannot be negative.")

    else:

        split_numerator = as_positive_int(
            required(data, "split_numerator"),
            "split_numerator"
        )

        split_denominator = as_positive_int(
            required(data, "split_denominator"),
            "split_denominator"
        )

        fees = 0.0

    rebuild_from_date = min(
        existing["trade_date"],
        trade_date
    )

    try:
        db.execute("BEGIN IMMEDIATE")

        db.execute("""
            UPDATE trades
            SET
                trade_date = ?,
                symbol = ?,
                type = ?,
                quantity = ?,
                price = ?,
                fees = ?,
                split_numerator = ?,
                split_denominator = ?,
                notes = ?,
                tags = ?
            WHERE id = ?
        """, (
            trade_date,
            symbol,
            trade_type,
            quantity,
            price,
            fees,
            split_numerator,
            split_denominator,
            notes,
            tags,
            trade_id
        ))

        # Rebuild all FIFO relationships because changing
        # any historical transaction can affect later sells.

        lots_by_symbol = rebuild_fifo(
            db,
            portfolio_id
        )

        rebuild_portfolio_performance_if_enabled(
            db,
            portfolio_id,
            rebuild_from_date
        )

        db.commit()

    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    except sqlite3.Error as exc:
        db.rollback()
        error(f"Database error: {exc}", 500)

    row = db.execute("""
        SELECT *
        FROM trades
        WHERE id = ?
    """, (trade_id,)).fetchone()

    return {
        "trade": dict(row)
    }

def delete_trade(db, data):
    trade_id = as_positive_int(
        required(data, "trade_id"),
        "trade_id"
    )

    existing = db.execute("""
        SELECT *
        FROM trades
        WHERE id = ?
    """, (trade_id,)).fetchone()

    if not existing:
        error("Transaction not found.", 404)

    protect_archived_trade(
        db,
        existing["portfolio_id"],
        existing["symbol"],
        existing["trade_date"]
    )

    portfolio_id = existing["portfolio_id"]

    rebuild_from_date = existing["trade_date"]

    try:
        db.execute("BEGIN IMMEDIATE")

        db.execute("""
            DELETE FROM trades
            WHERE id = ?
        """, (trade_id,))

        # Rebuild FIFO and remove stale R-level records.

        lots_by_symbol = rebuild_fifo(
            db,
            portfolio_id
        )

        rebuild_portfolio_performance_if_enabled(
            db,
            portfolio_id,
            rebuild_from_date
        )

        db.commit()
    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    except sqlite3.Error as exc:
        db.rollback()
        error(f"Database error: {exc}", 500)

    return {
        "deleted": True,
        "trade_id": trade_id
    }

# ------------------------------------------------------------
# Market prices / valuation
# ------------------------------------------------------------

def get_ltp_url():
    """
    Return the URL of the local LTP CGI endpoint.

    LTP_API_URL can be configured in the web server environment.

    Example:
        LTP_API_URL=http://localhost/cgi-bin/ltp

    If it isn't configured, construct the URL from the current
    CGI request.
    """

    configured = os.environ.get("LTP_API_URL")

    if configured:
        return configured.rstrip("/")

    scheme = "https"

    if os.environ.get("HTTPS", "").lower() in {
        "",
        "off",
        "0"
    }:
        scheme = "http"

    host = os.environ.get("HTTP_HOST")

    if not host:
        error(
            "Unable to determine LTP API host."
        )

    return f"{scheme}://{host}/cgi-bin/ltp"


def get_market_prices(symbols):
    """
    Fetch last-close prices for all requested symbols.

    Returns:

        {
            "AAPL": {
                "price": 310.34,
                "timestamp": "..."
            },
            ...
        }

    A failure to retrieve market data does not make the entire
    portfolio unavailable. In that case an empty dictionary is
    returned and the holdings will show unavailable prices.
    """

    symbols = sorted({
        str(symbol).upper().strip()
        for symbol in symbols
        if symbol
    })

    if not symbols:
        return {}

    #query = urllib.parse.urlencode({
    #    "symbols": ",".join(symbols)
    #})
    query = "symbols=" + ",".join(symbols)

    url = f"{get_ltp_url()}?{query}"


    try:
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Accept": "application/json"
            }
        )

        with urllib.request.urlopen(
            request,
            timeout=10
        ) as response:

            raw = response.read().decode("utf-8")

        payload = json.loads(raw)["quoteResponse"]["result"]
        #payload = json.loads(raw)

    except Exception:
        # Market data should never make the portfolio itself
        # unusable.
        return {}

    prices = {}

    if not isinstance(payload, list):
        return prices

    dt_format = "%d %b %Y %H:%M %Z"
    for item in payload:

        os.environ["TZ"] = item.get("exchangeTimezoneName")
        time.tzset()

        if not isinstance(item, dict):
            continue

        symbol = str(item["symbol"]).upper()

        price = item.get("regularMarketPrice")
        timestamp = time.strftime(dt_format, time.localtime(item.get("regularMarketTime")))

        #logging.debug(symbol + ", " + timestamp)

        try:
            price = float(price)
        except (TypeError, ValueError):
            continue

        if price < 0:
            continue

        prices[symbol] = {
            "price": price,
            "timestamp": timestamp
        }

        del os.environ["TZ"]
        time.tzset()

    return prices


def calculate_valuation(holdings, prices):
    """
    Add current market valuation information to holdings.

    Holdings are accounting data.
    Prices are external market data.

    No market data is persisted in SQLite.
    """

    total_cost_basis = 0.0
    total_market_value = 0.0
    has_unavailable_prices = False

    for holding in holdings:

        symbol = holding["symbol"]

        cost_basis = float(
            holding["cost_basis"]
        )

        quantity = float(
            holding["quantity"]
        )

        total_cost_basis += cost_basis

        quote = prices.get(symbol)

        if not quote:
            holding["last_close"] = None
            holding["last_close_timestamp"] = None
            holding["market_value"] = None
            holding["unrealized_pl"] = None
            holding["unrealized_pl_percent"] = None
            holding["price_status"] = "unavailable"

            has_unavailable_prices = True

            continue

        last_close = float(
            quote["price"]
        )

        market_value = (
            quantity *
            last_close
        )

        unrealized_pl = (
            market_value -
            cost_basis
        )

        if abs(cost_basis) > EPSILON:
            unrealized_pl_percent = (
                unrealized_pl /
                cost_basis *
                100.0
            )
        else:
            unrealized_pl_percent = None

        holding["last_close"] = last_close
        holding["last_close_timestamp"] = (
            quote.get("timestamp")
        )
        holding["market_value"] = market_value
        holding["unrealized_pl"] = unrealized_pl
        holding["unrealized_pl_percent"] = (
            unrealized_pl_percent
        )
        holding["price_status"] = "available"

        total_market_value += market_value

    # Only calculate portfolio-level market value/P&L when all
    # current holdings have a price.
    #
    # Otherwise a partial total could be misleading.
    if has_unavailable_prices:
        market_value = None
        unrealized_pl = None
        unrealized_pl_percent = None
    else:
        market_value = total_market_value

        unrealized_pl = (
            market_value -
            total_cost_basis
        )

        if abs(total_cost_basis) > EPSILON:
            unrealized_pl_percent = (
                unrealized_pl /
                total_cost_basis *
                100.0
            )
        else:
            unrealized_pl_percent = None

    return {
        "cost_basis": total_cost_basis,
        "market_value": market_value,
        "unrealized_pl": unrealized_pl,
        "unrealized_pl_percent": (
            unrealized_pl_percent
        ),
        "prices_complete": not has_unavailable_prices
    }


# ------------------------------------------------------------
# Equity / NAV curve data
# ------------------------------------------------------------

def get_equity_curve_data(db, portfolio_id):
    """
    Return historical realized equity/NAV and a temporary
    mark-to-market valuation.

    The hypothetical valuation is never persisted.

    Historical performance:
        Initial capital
        + Net contributions
        + Realized trading P&L
        + Dividends and interest

    Hypothetical performance:
        Realized equity
        + Current unrealized P&L

    Hypothetical NAV:
        Hypothetical equity / outstanding NAV units
    """

    portfolio = get_portfolio(
        db,
        portfolio_id
    )

    # --------------------------------------------------------
    # Initial capital
    # --------------------------------------------------------

    if portfolio["initial_capital"] is None:

        return {
            "enabled": False,
            "has_data": False,
            "reason": "initial_capital_not_set",
            "history": []
        }

    initial_capital = float(
        portfolio["initial_capital"]
    )

    # --------------------------------------------------------
    # Historical realized equity and NAV
    # --------------------------------------------------------

    history_rows = db.execute("""
        SELECT
            recorded_date,
            equity,
            nav,
            units

        FROM portfolio_equity_history

        WHERE portfolio_id = ?

        ORDER BY recorded_date, id
    """, (
        portfolio_id,
    )).fetchall()

    history = []

    prev_equity = None
    prev_nav = None
    prev_units = None
    for row in history_rows:

        #if row["equity"] == prev_equity and row["nav"] == prev_nav and row["units"] == prev_units:
        #    continue

        history.append({

            "date": row["recorded_date"],

            "equity": float(row["equity"]),

            "nav": (
                float(row["nav"])
                if row["nav"] is not None
                else None
            ),

            "units": (
                float(row["units"])
                if row["units"] is not None
                else None
            )

        })

        prev_equity = row["equity"]
        prev_nav = row["nav"]
        prev_units = row["units"]

    # --------------------------------------------------------
    # Realized trading P&L
    # --------------------------------------------------------

    realized_pl = calculate_portfolio_realized_pl(
        db,
        portfolio_id
    )

    # --------------------------------------------------------
    # Portfolio income
    # --------------------------------------------------------

    income_row = db.execute("""
        SELECT
            COALESCE(SUM(amount), 0) AS total_income

        FROM portfolio_income

        WHERE portfolio_id = ?

    """, (
        portfolio_id,
    )).fetchone()

    total_income = float(
        income_row["total_income"]
    )

    # --------------------------------------------------------
    # Net capital contributions
    # --------------------------------------------------------

    capital_row = db.execute("""
        SELECT
            COALESCE(
                SUM(
                    CASE
                        WHEN type = 'DEPOSIT'
                            THEN amount

                        WHEN type = 'WITHDRAWAL'
                            THEN -amount

                        ELSE 0
                    END
                ),
                0
            ) AS net_contributions

        FROM capital_transactions

        WHERE portfolio_id = ?

    """, (
        portfolio_id,
    )).fetchone()

    net_contributions = float(
        capital_row["net_contributions"]
    )

    # --------------------------------------------------------
    # Current realized performance equity
    # --------------------------------------------------------

    current_equity = (
        initial_capital
        + net_contributions
        + realized_pl
        + total_income
    )

    portfolio_realized_profit = (
        realized_pl + total_income
    )

    # --------------------------------------------------------
    # Outstanding NAV units
    # --------------------------------------------------------

    state = db.execute("""
        SELECT units

        FROM portfolio_nav_state

        WHERE portfolio_id = ?

    """, (
        portfolio_id,
    )).fetchone()

    units = (
        float(state["units"])
        if state and state["units"] is not None
        else None
    )

    # Fallback for older records where NAV state is absent.
    if units is None and history:

        latest_units = history[-1]["units"]

        if latest_units is not None:
            units = latest_units

    current_nav = (
        current_equity / units
        if units is not None and units > 0
        else None
    )

    # --------------------------------------------------------
    # Check whether realized performance activity exists.
    #
    # A BUY alone does not qualify.
    # A completed/partial SELL or income transaction does.
    # --------------------------------------------------------

    activity_row = db.execute("""
        SELECT

            (
                SELECT COUNT(DISTINCT sell.id)

                FROM trades sell

                JOIN sale_allocations sa
                    ON sa.sell_trade_id = sell.id

                WHERE sell.portfolio_id = ?
                  AND sell.type = 'SELL'
            )

            +

            (
                SELECT COUNT(*)

                FROM portfolio_income

                WHERE portfolio_id = ?
            )

            AS activity_count

    """, (
        portfolio_id,
        portfolio_id
    )).fetchone()

    has_realized_activity = (
        int(activity_row["activity_count"] or 0) > 0
    )

    has_data = (
        has_realized_activity
        and len(history) > 0
    )

    current = {

        "date": date.today().isoformat(),

        "equity": current_equity,

        "nav": current_nav,

        "units": units,

        "realized_pl": realized_pl,

        "total_income": total_income,

        "total_realized_profit": portfolio_realized_profit

    }

    # --------------------------------------------------------
    # No realized performance history yet.
    # --------------------------------------------------------

    if not has_data:

        return {

            "enabled": True,

            "has_data": False,

            "reason": (
                "no_realized_performance"
                if not has_realized_activity
                else "no_historical_data"
            ),

            "history": history,

            "current": current,

            "units": units

        }

    # --------------------------------------------------------
    # Current holdings and market valuation.
    #
    # Use the existing FIFO holdings and market-price logic.
    # --------------------------------------------------------

    holdings = get_holdings(
        db,
        portfolio_id
    )

    symbols = [
        holding["symbol"]
        for holding in holdings
    ]

    prices = get_market_prices(symbols)

    valuation = calculate_valuation(
        holdings,
        prices
    )

    missing_symbols = [
        holding["symbol"]
        for holding in holdings
        if holding["price_status"] == "unavailable"
    ]

    # --------------------------------------------------------
    # Market valuation unavailable for one or more holdings.
    #
    # Do not produce a misleading partial hypothetical value.
    # --------------------------------------------------------

    if not valuation["prices_complete"]:

        return {

            "enabled": True,

            "has_data": True,

            "prices_complete": False,

            "missing_symbols": missing_symbols,

            "history": history,

            "current": current,

            "unrealized_pl": None,

            "hypothetical_equity": None,

            "hypothetical_nav": None,

            "units": units

        }

    # --------------------------------------------------------
    # Temporary mark-to-market calculation.
    # --------------------------------------------------------

    unrealized_pl = float(
        valuation["unrealized_pl"] or 0
    )

    hypothetical_equity = (
        current_equity + unrealized_pl
    )

    hypothetical_nav = (
        hypothetical_equity / units
        if units is not None and units > 0
        else None
    )

    # --------------------------------------------------------
    # Return chart data.
    # No hypothetical values are stored in SQLite.
    # --------------------------------------------------------

    return {

        "enabled": True,

        "has_data": True,

        "prices_complete": True,

        "history": history,

        "current": current,

        "unrealized_pl": unrealized_pl,

        "hypothetical_equity": hypothetical_equity,

        "hypothetical_nav": hypothetical_nav,

        "units": units,

        "total_realized_profit": portfolio_realized_profit,

        "realized_pl": realized_pl,

        "total_income": total_income,

        "valuation": {

            "cost_basis": valuation["cost_basis"],

            "market_value": valuation["market_value"]

        }

    }

# ------------------------------------------------------------
# Application settings
# ------------------------------------------------------------

VALID_THEMES = {"light", "dark"}
VALID_VIEWS = {"flat", "group"}


def get_setting(db, key, default=None):
    row = db.execute("""
        SELECT value
        FROM app_settings
        WHERE key = ?
    """, (key,)).fetchone()

    if not row:
        return default

    return row["value"]


def set_setting(db, key, value):
    db.execute("""
        INSERT INTO app_settings(key, value)
        VALUES (?, ?)
        ON CONFLICT(key)
        DO UPDATE SET value = excluded.value
    """, (key, str(value)))

    db.commit()


def get_settings(db):
    selected_portfolio_id = get_setting(
        db,
        "selected_portfolio_id"
    )

    theme = get_setting(
        db,
        "theme",
        "light"
    )

    # Validate stored values rather than blindly returning them.
    if theme not in VALID_THEMES:
        theme = "light"

    if selected_portfolio_id is not None:
        try:
            selected_portfolio_id = int(
                selected_portfolio_id
            )
        except (TypeError, ValueError):
            selected_portfolio_id = None

    return {
        "selected_portfolio_id": selected_portfolio_id,
        "theme": theme
    }


def update_settings(db, data):
    if "selected_portfolio_id" in data:
        value = data.get(
            "selected_portfolio_id"
        )

        if value in (None, "", 0, "0"):
            db.execute("""
                DELETE FROM app_settings
                WHERE key = 'selected_portfolio_id'
            """)
        else:
            portfolio_id = as_positive_int(
                value,
                "selected_portfolio_id"
            )

            # Don't allow a preference to reference
            # a non-existent portfolio.
            get_portfolio(
                db,
                portfolio_id
            )

            db.execute("""
                INSERT INTO app_settings(key, value)
                VALUES ('selected_portfolio_id', ?)
                ON CONFLICT(key)
                DO UPDATE SET value = excluded.value
            """, (str(portfolio_id),))

    if "theme" in data:
        theme = str(
            data.get("theme") or ""
        ).lower().strip()

        if theme not in VALID_THEMES:
            error(
                "theme must be light or dark."
            )

        db.execute("""
            INSERT INTO app_settings(key, value)
            VALUES ('theme', ?)
            ON CONFLICT(key)
            DO UPDATE SET value = excluded.value
        """, (theme,))

    db.commit()

    return {
        "settings": get_settings(db)
    }


# ------------------------------------------------------------
# Portfolio view preference
# ------------------------------------------------------------

def get_portfolio_view(db, portfolio_id):
    get_portfolio(
        db,
        portfolio_id
    )

    value = get_setting(
        db,
        f"portfolio_view_{portfolio_id}",
        "flat"
    )

    if value not in VALID_VIEWS:
        value = "flat"

    return value


def set_portfolio_view(db, data):
    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(
        db,
        portfolio_id
    )

    view = str(
        required(data, "view")
    ).lower().strip()

    if view not in VALID_VIEWS:
        error(
            "view must be flat or group."
        )

    set_setting(
        db,
        f"portfolio_view_{portfolio_id}",
        view
    )

    return {
        "portfolio_id": portfolio_id,
        "view": view
    }


# ------------------------------------------------------------
# Portfolio group configuration
# ------------------------------------------------------------

def empty_group_config():
    return {
        "version": 1,
        "groups": [],
        "ungrouped": []
    }


def get_group_config(db, portfolio_id):
    get_portfolio(
        db,
        portfolio_id
    )

    row = db.execute("""
        SELECT version, config_json
        FROM portfolio_group_configs
        WHERE portfolio_id = ?
    """, (portfolio_id,)).fetchone()

    if not row:
        config = empty_group_config()

        db.execute("""
            INSERT INTO portfolio_group_configs(
                portfolio_id,
                version,
                config_json
            )
            VALUES (?, ?, ?)
        """, (
            portfolio_id,
            config["version"],
            json.dumps(config)
        ))

        db.commit()

        return config

    try:
        config = json.loads(
            row["config_json"]
        )
    except (TypeError, ValueError):
        config = empty_group_config()

    if not isinstance(config, dict):
        config = empty_group_config()

    if not isinstance(
        config.get("groups"),
        list
    ):
        config["groups"] = []

    if not isinstance(
        config.get("ungrouped"),
        list
    ):
        config["ungrouped"] = []

    config["version"] = 1

    return config


def save_group_config(db, data):
    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(
        db,
        portfolio_id
    )

    config = data.get("config")

    if not isinstance(config, dict):
        error(
            "config must be an object."
        )

    groups = config.get("groups")

    ungrouped = config.get("ungrouped")

    if not isinstance(groups, list):
        error(
            "config.groups must be an array."
        )

    if not isinstance(ungrouped, list):
        error(
            "config.ungrouped must be an array."
        )

    # Basic server-side validation of the structure.
    cleaned_groups = []

    for group in groups:
        if not isinstance(group, dict):
            error(
                "Invalid group configuration."
            )

        group_id = str(
            group.get("id") or ""
        ).strip()

        name = str(
            group.get("name") or ""
        ).strip()

        tickers = group.get("tickers")

        if not group_id:
            error(
                "Every group must have an id."
            )

        if not name:
            error(
                "Every group must have a name."
            )

        if not isinstance(tickers, list):
            error(
                "Every group's tickers must be an array."
            )

        cleaned_tickers = []

        for ticker in tickers:
            cleaned_tickers.append(
                validate_symbol(ticker)
            )

        cleaned_groups.append({
            "id": group_id,
            "name": name,
            "tickers": cleaned_tickers
        })

    cleaned_ungrouped = []

    for ticker in ungrouped:
        cleaned_ungrouped.append(
            validate_symbol(ticker)
        )

    cleaned_config = {
        "version": 1,
        "groups": cleaned_groups,
        "ungrouped": cleaned_ungrouped
    }

    db.execute("""
        INSERT INTO portfolio_group_configs(
            portfolio_id,
            version,
            config_json,
            updated_at
        )
        VALUES (?, ?, ?, CURRENT_TIMESTAMP)

        ON CONFLICT(portfolio_id)
        DO UPDATE SET
            version = excluded.version,
            config_json = excluded.config_json,
            updated_at = CURRENT_TIMESTAMP
    """, (
        portfolio_id,
        1,
        json.dumps(cleaned_config)
    ))

    db.commit()

    return {
        "portfolio_id": portfolio_id,
        "config": cleaned_config
    }


# ------------------------------------------------------------
# Individual trade-lot R configuration API
# ------------------------------------------------------------


def get_trade_lots_api(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    symbol = data.get("symbol")
    if symbol:
        symbol = validate_symbol(symbol)

    # Rebuild authoritative FIFO allocations.
    rebuild_fifo(db, portfolio_id)

    result = trade_r.get_trade_lot_performance(
        db,
        portfolio_id,
        symbol
    )

    db.commit()

    return {
        "portfolio_id": portfolio_id,
        "trade_lots": result
    }


def save_trade_lot_r_config(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    buy_trade_id = as_positive_int(
        required(data, "buy_trade_id"),
        "buy_trade_id"
    )

    get_portfolio(db, portfolio_id)

    trade = db.execute("""
        SELECT id, portfolio_id, symbol, type
        FROM trades
        WHERE id = ?
    """, (buy_trade_id,)).fetchone()

    if (
        not trade
        or trade["portfolio_id"] != portfolio_id
        or trade["type"] != "BUY"
    ):
        error("Invalid BUY transaction.", 404)

    initial_stop = as_positive_float(
        required(data, "initial_stop"),
        "initial_stop"
    )

    current_stop = data.get("current_stop")

    if current_stop is not None:
        current_stop = as_positive_float(
            current_stop,
            "current_stop"
        )

    try:
        db.execute("BEGIN IMMEDIATE")

        config = trade_r.save_trade_lot_config(
            db,
            buy_trade_id,
            initial_stop,
            current_stop
        )

        db.commit()

    except (ValueError, sqlite3.Error) as exc:
        db.rollback()
        error(str(exc), 409)

    return {
        "portfolio_id": portfolio_id,
        "buy_trade_id": buy_trade_id,
        "symbol": trade["symbol"],
        "config": config
    }


def update_trade_lot_stop_api(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    buy_trade_id = as_positive_int(
        required(data, "buy_trade_id"),
        "buy_trade_id"
    )

    get_portfolio(db, portfolio_id)

    trade = db.execute("""
        SELECT id, portfolio_id, type
        FROM trades
        WHERE id = ?
    """, (buy_trade_id,)).fetchone()

    if (
        not trade
        or trade["portfolio_id"] != portfolio_id
        or trade["type"] != "BUY"
    ):
        error("Invalid BUY transaction.", 404)

    current_stop = as_positive_float(
        required(data, "current_stop"),
        "current_stop"
    )

    lots = trade_r.build_trade_lots(
        db,
        portfolio_id
    )

    lot = next(
        (
            item for item in lots
            if item["buy_trade_id"] == buy_trade_id
        ),
        None
    )

    if not lot or lot["remaining_quantity"] <= EPSILON:
        error("This trade lot is no longer open.", 409)

    try:
        db.execute("BEGIN IMMEDIATE")

        config = trade_r.update_trade_lot_current_stop(
            db,
            buy_trade_id,
            current_stop
        )

        db.commit()

    except (ValueError, sqlite3.Error) as exc:
        db.rollback()
        error(str(exc), 409)

    return {
        "portfolio_id": portfolio_id,
        "buy_trade_id": buy_trade_id,
        "current_stop": config["current_stop"],
        "config": config
    }


def get_trade_lot_performance_metrics_api(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    try:
        rebuild_fifo(db, portfolio_id)

        metrics = trade_r.get_trade_lot_performance_metrics(
            db,
            portfolio_id
        )

        db.commit()

    except (ValueError, sqlite3.Error) as exc:
        db.rollback()
        error(str(exc), 409)

    return {
        "portfolio_id": portfolio_id,
        "performance_metrics": metrics
    }


# ------------------------------------------------------------
# R Multiple configuration
# ------------------------------------------------------------

def get_r_tracker(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    # Rebuild authoritative FIFO allocations.
    rebuild_fifo(db, portfolio_id)

    # Reuse the existing individual BUY-lot reconstruction.
    all_lots = trade_r.get_trade_lot_performance(
        db,
        portfolio_id
    )

    # Only currently open lots belong in the active tracker.
    trade_lots = [
        lot for lot in all_lots
        if (
            lot["status"] == "OPEN"
            and lot["remaining_quantity"] > EPSILON
        )
    ]

    rows = db.execute("""
        SELECT buy_trade_id, r_level
        FROM trade_lot_r_level_progress
        WHERE portfolio_id = ?
          AND reached = 1
        ORDER BY buy_trade_id, r_level
    """, (portfolio_id,)).fetchall()

    reached = {}

    for row in rows:
        buy_id = str(row["buy_trade_id"])

        reached.setdefault(
            buy_id,
            []
        ).append(row["r_level"])

    db.commit()

    return {
        "portfolio_id": portfolio_id,
        "trade_lots": trade_lots,
        "reached": reached
    }


def toggle_r_reached(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    buy_trade_id = as_positive_int(
        required(data, "buy_trade_id"),
        "buy_trade_id"
    )

    r_level = as_positive_int(
        required(data, "r_level"),
        "r_level"
    )

    reached = data.get("reached")

    if not isinstance(reached, bool):
        error("reached must be true or false.")

    get_portfolio(db, portfolio_id)

    # Verify that this BUY belongs to this portfolio.
    trade = db.execute("""
        SELECT id, type
        FROM trades
        WHERE id = ?
          AND portfolio_id = ?
    """, (
        buy_trade_id,
        portfolio_id
    )).fetchone()

    if not trade or trade["type"] != "BUY":
        error("Invalid BUY transaction.", 404)

    # Verify that the BUY lot is still open.
    lots = trade_r.build_trade_lots(
        db,
        portfolio_id
    )

    lot = next(
        (
            item for item in lots
            if item["buy_trade_id"] == buy_trade_id
        ),
        None
    )

    if (
        not lot
        or lot["remaining_quantity"] <= EPSILON
    ):
        error("This BUY lot is no longer open.", 409)

    if reached:

        db.execute("""
            INSERT INTO trade_lot_r_level_progress (
                portfolio_id,
                buy_trade_id,
                r_level,
                reached
            )
            VALUES (?, ?, ?, 1)

            ON CONFLICT(
                portfolio_id,
                buy_trade_id,
                r_level
            )
            DO UPDATE SET
                reached = 1,
                updated_at = CURRENT_TIMESTAMP
        """, (
            portfolio_id,
            buy_trade_id,
            r_level
        ))

    else:

        db.execute("""
            DELETE FROM trade_lot_r_level_progress
            WHERE portfolio_id = ?
              AND buy_trade_id = ?
              AND r_level = ?
        """, (
            portfolio_id,
            buy_trade_id,
            r_level
        ))

    db.commit()

    return {
        "portfolio_id": portfolio_id,
        "buy_trade_id": buy_trade_id,
        "r_level": r_level,
        "reached": reached
    }

def get_trade_r_history_api(db, data):
    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    return {
        "portfolio_id": portfolio_id,
        "history": trade_r.get_trade_r_history(
            db,
            portfolio_id
        )
    }


def get_performance_metrics(db, portfolio_id):
    get_portfolio(db, portfolio_id)

    normalized_r_configs = get_normalized_trade_r_configs(
        db,
        portfolio_id
    )

    # --------------------------------------------------------
    # Fetch every SELL transaction and its FIFO allocations.
    #
    # Each SELL is one completed trade for performance metrics,
    # regardless of whether its parent episode is still open.
    #
    # LEFT JOIN the R configuration so that a missing
    # configuration on even one allocated BUY lot is detected.
    # --------------------------------------------------------

    rows = db.execute("""
        SELECT
            s.id AS sell_trade_id,
            s.symbol,
            s.price AS sell_price,
            s.fees AS sell_fees,

            sa.buy_trade_id,
            sa.quantity AS allocated_quantity,
            sa.cost_basis,

            cfg.initial_risk_per_share

        FROM trades s

        LEFT JOIN sale_allocations sa
            ON sa.sell_trade_id = s.id

        LEFT JOIN trade_r_lot_configs cfg
            ON cfg.buy_trade_id = sa.buy_trade_id

        WHERE s.portfolio_id = ?
          AND s.type = 'SELL'

        ORDER BY s.trade_date, s.id, sa.id
    """, (portfolio_id,)).fetchall()

    # One result per SELL transaction.
    results_by_sell = {}

    for row in rows:

        sell_id = row["sell_trade_id"]

        if sell_id not in results_by_sell:
            results_by_sell[sell_id] = {
                "sell_trade_id": sell_id,
                "symbol": row["symbol"],
                "proceeds": 0.0,
                "cost_basis": 0.0,
                "sell_fees": float(row["sell_fees"] or 0),
                "initial_risk": 0.0,
                "has_valid_risk": True,
                "buy_fees": 0.0,
            }

        result = results_by_sell[sell_id]

        # Every SELL must have at least one FIFO allocation.
        if row["buy_trade_id"] is None:
            raise ValueError(
                f"SELL transaction #{sell_id} "
                "has no FIFO allocations."
            )

        quantity = float(row["allocated_quantity"])
        sell_price = float(row["sell_price"])
        cost_basis = float(row["cost_basis"])

        # Accumulate proceeds and allocated acquisition cost.
        result["proceeds"] += quantity * sell_price
        result["cost_basis"] += cost_basis

        result["buy_fees"] += get_allocated_buy_fee(
            db,
            row["buy_trade_id"],
            sell_id,
            quantity
        )

        # Initial risk is allocated proportionally to the
        # quantity of each BUY lot consumed by this SELL.
        config = normalized_r_configs.get(
            row["buy_trade_id"]
        )

        risk_per_share = (
            config["initial_risk_per_share"]
            if (
                config
                and config.get(
                    "risk_configuration_valid",
                    False
                )
            )
            else None
        )

        if (
            risk_per_share is None
            or float(risk_per_share) <= EPSILON
        ):
            result["has_valid_risk"] = False

        else:
            result["initial_risk"] += (
                quantity * float(risk_per_share)
            )

    results = []

    for result in results_by_sell.values():

        realized_pl = (
            result["proceeds"]
            - result["cost_basis"]
            - result["buy_fees"]
            - result["sell_fees"]
        )

        # Percentage return is calculated against the cost
        # basis allocated to this particular SELL.
        return_percent = (
            realized_pl / result["cost_basis"] * 100.0
            if result["cost_basis"] > EPSILON
            else None
        )

        risk_amount = (
            result["initial_risk"]
            if (
                result["has_valid_risk"]
                and result["initial_risk"] > EPSILON
            )
            else None
        )

        realized_r = (
            realized_pl / risk_amount
            if risk_amount is not None
            else None
        )

        results.append({
            "sell_trade_id": result["sell_trade_id"],
            "symbol": result["symbol"],
            "realized_pl": realized_pl,
            "return_percent": return_percent,
            "initial_risk": risk_amount,
            "realized_r": realized_r
        })

    # --------------------------------------------------------
    # No completed SELL transactions.
    # --------------------------------------------------------

    total_trades = len(results)

    if total_trades == 0:
        return {
            "mode": "none",
            "total_trades": 0,
            "win_rate": None,
            "message": "No completed trades yet."
        }

    # --------------------------------------------------------
    # Winning, losing and breakeven SELL transactions.
    # --------------------------------------------------------

    wins = [
        item for item in results
        if item["realized_pl"] > EPSILON
    ]

    losses = [
        item for item in results
        if item["realized_pl"] < -EPSILON
    ]

    breakeven = (
        total_trades - len(wins) - len(losses)
    )

    win_rate = (
        len(wins) / total_trades * 100.0
    )

    # --------------------------------------------------------
    # Profit factor.
    # --------------------------------------------------------

    gross_profit = sum(
        item["realized_pl"]
        for item in wins
    )

    gross_loss = abs(sum(
        item["realized_pl"]
        for item in losses
    ))

    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > EPSILON
        else None
    )

    # --------------------------------------------------------
    # Average percentage returns.
    #
    # Use the same calculation in both R and percentage mode.
    # If any SELL has no meaningful cost basis, percentages
    # cannot be reported reliably.
    # --------------------------------------------------------

    if any(
        item["return_percent"] is None
        for item in results
    ):
        average_win_percent = None
        average_loss_percent = None

    else:

        winning_returns = [
            item["return_percent"]
            for item in wins
        ]

        losing_returns = [
            item["return_percent"]
            for item in losses
        ]

        average_win_percent = (
            sum(winning_returns) / len(winning_returns)
            if winning_returns else None
        )

        average_loss_percent = (
            sum(losing_returns) / len(losing_returns)
            if losing_returns else None
        )

    # --------------------------------------------------------
    # R mode is enabled only when every SELL transaction
    # has a valid initial-risk baseline for all its allocations.
    # --------------------------------------------------------

    r_mode = all(
        item["realized_r"] is not None
        for item in results
    )

    if r_mode:

        all_r = [
            item["realized_r"]
            for item in results
        ]

        winning_r = [
            item["realized_r"]
            for item in results
            if item["realized_pl"] > EPSILON
        ]

        losing_r = [
            item["realized_r"]
            for item in results
            if item["realized_pl"] < -EPSILON
        ]

        average_r = (
            sum(all_r) / total_trades
        )

        average_win_r = (
            sum(winning_r) / len(winning_r)
            if winning_r else None
        )

        average_loss_r = (
            sum(losing_r) / len(losing_r)
            if losing_r else None
        )

        return {
            "mode": "r",
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "breakeven_trades": breakeven,
            "win_rate": win_rate,
            "average_r": average_r,
            "average_win_r": average_win_r,
            "average_loss_r": average_loss_r,
            "profit_factor": profit_factor,
            "average_win_percent": average_win_percent,
            "average_loss_percent": average_loss_percent
        }

    # --------------------------------------------------------
    # Percentage mode.
    #
    # Used if even one SELL transaction has an invalid
    # initial-risk baseline.
    # --------------------------------------------------------

    return {
        "mode": "percentage",
        "total_trades": total_trades,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "breakeven_trades": breakeven,
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "average_win_percent": average_win_percent,
        "average_loss_percent": average_loss_percent
    }

def get_capital_transactions(db, portfolio_id):
    get_portfolio(db, portfolio_id)

    rows = db.execute("""
        SELECT *
        FROM capital_transactions
        WHERE portfolio_id = ?
        ORDER BY transaction_date DESC, id DESC
    """, (portfolio_id,)).fetchall()

    return [dict(row) for row in rows]

def create_capital_transaction(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    portfolio = get_portfolio(
        db,
        portfolio_id
    )

    if portfolio["initial_capital"] is None:
        error(
            "Configure initial capital before "
            "recording capital transactions."
        )

    transaction_type = str(
        required(data, "type")
    ).upper().strip()

    if transaction_type not in {
        "DEPOSIT",
        "WITHDRAWAL"
    }:
        error(
            "Type must be DEPOSIT or WITHDRAWAL."
        )

    amount = as_positive_float(
        required(data, "amount"),
        "amount"
    )

    if not math.isfinite(amount):
        error("Amount must be finite.")

    transaction_date = (
        data.get("transaction_date")
        or date.today().isoformat()
    )

    validate_date(transaction_date)

    notes = str(
        data.get("notes") or ""
    ).strip()

    try:
        db.execute("BEGIN IMMEDIATE")

        cursor = db.execute("""
            INSERT INTO capital_transactions(
                portfolio_id,
                transaction_date,
                type,
                amount,
                units,
                nav,
                notes
            )
            VALUES (?, ?, ?, ?, 0, 0, ?)
        """, (
            portfolio_id,
            transaction_date,
            transaction_type,
            amount,
            notes
        ))

        transaction_id = cursor.lastrowid

        # Recalculate from the capital transaction date.
        #
        # This validates historical cash availability
        # and recalculates NAV/units for all subsequent
        # capital transactions.
        rebuild_portfolio_performance(
            db,
            portfolio_id,
            transaction_date
        )

        db.commit()

    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    except sqlite3.Error as exc:
        db.rollback()
        error(
            f"Database error: {exc}",
            500
        )

    except Exception:
        db.rollback()
        raise

    row = db.execute("""
        SELECT *
        FROM capital_transactions
        WHERE id = ?
          AND portfolio_id = ?
    """, (
        transaction_id,
        portfolio_id
    )).fetchone()

    return {
        "success": True,
        "transaction": dict(row)
    }

def delete_capital_transaction(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    transaction_id = as_positive_int(
        required(data, "transaction_id"),
        "transaction_id"
    )

    portfolio = get_portfolio(
        db,
        portfolio_id
    )

    if portfolio["initial_capital"] is None:
        error("Initial capital is not configured.")

    try:
        db.execute("BEGIN IMMEDIATE")

        existing = db.execute("""
            SELECT transaction_date
            FROM capital_transactions
            WHERE id = ?
              AND portfolio_id = ?
        """, (
            transaction_id,
            portfolio_id
        )).fetchone()

        if existing is None:
            db.rollback()
            error("Capital transaction not found.", 404)

        rebuild_from_date = existing["transaction_date"]

        cursor = db.execute("""
            DELETE FROM capital_transactions
            WHERE id = ?
              AND portfolio_id = ?
        """, (
            transaction_id,
            portfolio_id
        ))

        if cursor.rowcount == 0:
            raise ValueError(
                "Capital transaction not found."
            )

        rebuild_portfolio_performance(
            db,
            portfolio_id,
            rebuild_from_date
        )

        db.commit()

    except ValueError as exc:
        db.rollback()
        error(str(exc), 409)

    except sqlite3.Error as exc:
        db.rollback()
        error(
            f"Database error: {exc}",
            500
        )

    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "deleted_transaction_id": transaction_id,
        "portfolio_id": portfolio_id
    }

# ------------------------------------------------------------
# Portfolio income
# ------------------------------------------------------------

def validate_income_date(value):
    try:
        parsed = date.fromisoformat(str(value))
    except (TypeError, ValueError):
        error("transaction_date must be YYYY-MM-DD.")

    if parsed.isoformat() != str(value):
        error("transaction_date must be YYYY-MM-DD.")

    return parsed.isoformat()


def get_income_date_filters(data):
    from_date = data.get("from_date")
    to_date = data.get("to_date")

    if from_date:
        from_date = validate_income_date(from_date)

    if to_date:
        to_date = validate_income_date(to_date)

    if from_date and to_date and from_date > to_date:
        error("from_date cannot be later than to_date.")

    return from_date, to_date


def create_income_transaction(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    income_type = str(
        required(data, "type")
    ).upper().strip()

    if income_type not in {"DIVIDEND", "INTEREST"}:
        error("Type must be DIVIDEND or INTEREST.")

    amount = as_positive_float(
        required(data, "amount"),
        "amount"
    )

    import math
    if not math.isfinite(amount):
        error("amount must be a finite number.")

    transaction_date = validate_income_date(
        data.get("transaction_date")
        or date.today().isoformat()
    )

    symbol = data.get("symbol")

    if income_type == "INTEREST":
        if symbol not in (None, ""):
            error("Interest transactions cannot have a stock symbol.")
        symbol = None

    elif symbol not in (None, ""):
        symbol = validate_symbol(symbol)
    else:
        symbol = None

    notes = str(data.get("notes") or "").strip()

    try:
        db.execute("BEGIN IMMEDIATE")

        cursor = db.execute("""
            INSERT INTO portfolio_income (
                portfolio_id,
                transaction_date,
                type,
                symbol,
                amount,
                notes
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            portfolio_id,
            transaction_date,
            income_type,
            symbol,
            amount,
            notes
        ))

        income_id = cursor.lastrowid

        rebuild_portfolio_performance_if_enabled(
            db,
            portfolio_id,
            transaction_date
        )

        db.commit()
    except Exception:
        db.rollback()
        raise

    row = db.execute("""
        SELECT *
        FROM portfolio_income
        WHERE id = ?
    """, (income_id,)).fetchone()

    return {
        "success": True,
        "transaction": dict(row)
    }


def get_income_transactions(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    from_date, to_date = get_income_date_filters(data)

    query = """
        SELECT *
        FROM portfolio_income
        WHERE portfolio_id = ?
    """

    params = [portfolio_id]

    if from_date:
        query += " AND transaction_date >= ?"
        params.append(from_date)

    if to_date:
        query += " AND transaction_date <= ?"
        params.append(to_date)

    query += """
        ORDER BY transaction_date DESC, id DESC
    """

    rows = db.execute(query, params).fetchall()

    return {
        "portfolio_id": portfolio_id,
        "transactions": [dict(row) for row in rows],
        "count": len(rows)
    }


def get_income_summary(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    get_portfolio(db, portfolio_id)

    from_date, to_date = get_income_date_filters(data)

    conditions = ["portfolio_id = ?"]
    params = [portfolio_id]

    if from_date:
        conditions.append("transaction_date >= ?")
        params.append(from_date)

    if to_date:
        conditions.append("transaction_date <= ?")
        params.append(to_date)

    where_clause = " AND ".join(conditions)

    totals = db.execute(f"""
        SELECT
            COALESCE(SUM(amount), 0) AS total_income,

            COALESCE(SUM(
                CASE
                    WHEN type = 'DIVIDEND'
                    THEN amount
                    ELSE 0
                END
            ), 0) AS total_dividends,

            COALESCE(SUM(
                CASE
                    WHEN type = 'INTEREST'
                    THEN amount
                    ELSE 0
                END
            ), 0) AS total_interest

        FROM portfolio_income
        WHERE {where_clause}
    """, params).fetchone()

    dividend_rows = db.execute(f"""
        SELECT
            symbol,
            SUM(amount) AS total_amount,
            COUNT(*) AS transaction_count

        FROM portfolio_income

        WHERE {where_clause}
          AND type = 'DIVIDEND'
          AND symbol IS NOT NULL

        GROUP BY symbol
        ORDER BY total_amount DESC, symbol
    """, params).fetchall()

    return {
        "portfolio_id": portfolio_id,
        "from_date": from_date,
        "to_date": to_date,
        "total_income": float(totals["total_income"]),
        "total_dividends": float(totals["total_dividends"]),
        "total_interest": float(totals["total_interest"]),
        "dividends_by_symbol": [
            dict(row) for row in dividend_rows
        ]
    }


def delete_income_transaction(db, data):

    portfolio_id = as_positive_int(
        required(data, "portfolio_id"),
        "portfolio_id"
    )

    income_id = as_positive_int(
        required(data, "income_id"),
        "income_id"
    )

    get_portfolio(db, portfolio_id)

    try:
        db.execute("BEGIN IMMEDIATE")

        existing = db.execute("""
            SELECT transaction_date
            FROM portfolio_income
            WHERE id = ?
              AND portfolio_id = ?
        """, (
            income_id,
            portfolio_id
        )).fetchone()

        if existing is None:
            db.rollback()
            error("Income transaction not found.", 404)

        rebuild_from_date = existing["transaction_date"]

        cursor = db.execute("""
            DELETE FROM portfolio_income
            WHERE id = ?
              AND portfolio_id = ?
        """, (
            income_id,
            portfolio_id
        ))

        if cursor.rowcount == 0:
            db.rollback()
            error("Income transaction not found.", 404)

        rebuild_portfolio_performance_if_enabled(
            db,
            portfolio_id,
            rebuild_from_date
        )

        db.commit()

    except SystemExit:
        raise

    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "deleted_income_id": income_id,
        "portfolio_id": portfolio_id
    }

# ------------------------------------------------------------
# Main API dispatcher
# ------------------------------------------------------------

def main():
    request = read_request()
    action = request.get("action")

    if not os.path.ismount(MOUNT):
        send_json({
            "error": "data mount not found"
        }, 500)
        sys.exit(1)

    db = get_db()

    try:
        init_db(db)

        if action == "portfolios":
            result = list_portfolios(db)

        elif action == "create_portfolio":
            result = create_portfolio(db, request)

        elif action == "delete_portfolio":
            result = delete_portfolio(db, request)

        elif action == "portfolio":
            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            portfolio = get_portfolio(
                db,
                portfolio_id
            )

            holdings = get_holdings(
                db,
                portfolio_id
            )

            # Fetch all current holding prices in ONE request.
            symbols = [
                holding["symbol"]
                for holding in holdings
            ]

            prices = get_market_prices(symbols)

            valuation = calculate_valuation(
                holdings,
                prices
            )

            metrics = get_portfolio_metrics(
                db,
                portfolio_id,
                valuation
            )

            trades = get_trades(
                db,
                portfolio_id
            )

            result = {
                "portfolio": portfolio,
                "holdings": holdings,
                "valuation": valuation,
                "trades": trades,
                "metrics": metrics
            }

        elif action == "holding_trades":
            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            symbol = required(
                request,
                "symbol"
            )

            result = {
                "portfolio_id": portfolio_id,
                "symbol": validate_symbol(symbol),
                "trades": get_holding_trades(
                    db,
                    portfolio_id,
                    symbol
                )
            }

        elif action == "create_trade":
            result = create_trade(db, request)

        elif action == "update_trade":
            result = update_trade(db, request)

        elif action == "save_portfolio_fees":
            result = save_portfolio_fees(db, request)

        elif action == "delete_trade":
            result = delete_trade(db, request)

        elif action == "allocations":
            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            result = {
                "allocations": get_allocations(
                    db,
                    portfolio_id
                )
            }

        elif action == "settings":
            result = {
                "settings": get_settings(db)
            }

        elif action == "update_settings":
            result = update_settings(
                db,
                request
            )

        elif action == "portfolio_view":
            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            result = {
                "portfolio_id": portfolio_id,
                "view": get_portfolio_view(
                    db,
                    portfolio_id
                )
            }

        elif action == "set_portfolio_view":
            result = set_portfolio_view(
                db,
                request
            )

        elif action == "performance_metrics":

            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            result = {
                "performance_metrics": get_performance_metrics(
                    db,
                    portfolio_id
                )
            }

        elif action == "equity_curve_data":

            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            result = get_equity_curve_data(
                db,
                portfolio_id
            )

        elif action == "groups":
            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            result = {
                "portfolio_id": portfolio_id,
                "config": get_group_config(
                    db,
                    portfolio_id
                )
            }

        elif action == "save_groups":
            result = save_group_config(
                db,
                request
            )

        elif action == "trade_lots":

            result = get_trade_lots_api(
                db,
                request
            )

        elif action == "trade_lot_performance_metrics":

            result = get_trade_lot_performance_metrics_api(
                db,
                request
            )

        elif action == "save_trade_lot_r_config":

            result = save_trade_lot_r_config(
                db,
                request
            )

        elif action == "update_trade_lot_stop":

            result = update_trade_lot_stop_api(
                db,
                request
            )

        elif action == "r_tracker":

            result = get_r_tracker(
                db,
                request
            )

        elif action == "toggle_r_reached":

            result = toggle_r_reached(
                db,
                request
            )

        elif action == "trade_r_history":

            result = get_trade_r_history_api(
                db,
                request
            )

        elif action == "set_initial_capital":
            result = set_initial_capital(
                db,
                request
            )

        elif action == "capital_transactions":
            portfolio_id = as_positive_int(
                required(request, "portfolio_id"),
                "portfolio_id"
            )

            result = {
                "transactions": get_capital_transactions(
                    db,
                    portfolio_id
                )
            }

        elif action == "add_capital_transaction":
            result = create_capital_transaction(
                db,
                request
            )

        elif action == "delete_capital_transaction":
            result = delete_capital_transaction(
                db,
                request
            )

        elif action == "add_income_transaction":
            result = create_income_transaction(
                db,
                request
            )

        elif action == "income_transactions":
            result = get_income_transactions(
                db,
                request
            )

        elif action == "income_summary":
            result = get_income_summary(
                db,
                request
            )

        elif action == "delete_income_transaction":
            result = delete_income_transaction(
                db,
                request
            )

        else:
            error("Unknown action.", 404)

        send_json(result)

    except SystemExit:
        raise

    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass

        send_json({
            "error": str(exc)
        }, 500)

    finally:
        db.close()


if __name__ == "__main__":
    main()

