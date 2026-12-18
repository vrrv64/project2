
-- ============================================================
-- Portfolio income transactions
-- Migration: 005
--
-- Records dividend and interest income independently
-- of capital deposits, withdrawals and trade transactions.
--
-- DIVIDEND:
--   Optional stock symbol.
--   Not linked to any trade or lot.
--
-- INTEREST:
--   Portfolio-level income.
--   Symbol must be NULL.
-- ============================================================

BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS portfolio_income (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    portfolio_id INTEGER NOT NULL,

    transaction_date TEXT NOT NULL,

    type TEXT NOT NULL
        CHECK(type IN ('DIVIDEND', 'INTEREST')),

    symbol TEXT,

    amount REAL NOT NULL
        CHECK(amount > 0),

    notes TEXT,

    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(portfolio_id)
        REFERENCES portfolios(id)
        ON DELETE CASCADE,

    CHECK (
        (
            type = 'INTEREST'
            AND symbol IS NULL
        )
        OR
        (
            type = 'DIVIDEND'
        )
    ),

    CHECK (
        symbol IS NULL
        OR (
            length(trim(symbol)) BETWEEN 1 AND 20
            AND symbol = upper(trim(symbol))
        )
    )
);


-- Portfolio income history, ordered by date.

CREATE INDEX IF NOT EXISTS idx_portfolio_income_date
ON portfolio_income (
    portfolio_id,
    transaction_date,
    id
);


-- Dividend reporting by stock.

CREATE INDEX IF NOT EXISTS idx_portfolio_income_symbol
ON portfolio_income (
    portfolio_id,
    symbol,
    transaction_date
)
WHERE type = 'DIVIDEND';


COMMIT;

