
-- ============================================================
-- Closed BUY-lot R-level history
-- Migration: 007
--
-- Stores optional analytical history after a BUY lot closes.
-- Permanent financial configuration remains in
-- trade_r_lot_configs.
-- ============================================================

BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS trade_lot_r_level_history (
    portfolio_id INTEGER NOT NULL,
    buy_trade_id INTEGER NOT NULL,

    r_level INTEGER NOT NULL,
    reached INTEGER NOT NULL DEFAULT 1,

    -- Preserve the timestamp from active progress.
    progress_updated_at TEXT NOT NULL,

    -- Timestamp when the progress was archived.
    archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (
        portfolio_id,
        buy_trade_id,
        r_level
    ),

    FOREIGN KEY (portfolio_id)
        REFERENCES portfolios(id)
        ON DELETE CASCADE,

    FOREIGN KEY (buy_trade_id)
        REFERENCES trades(id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS
    idx_trade_lot_r_history_portfolio
ON trade_lot_r_level_history (
    portfolio_id,
    buy_trade_id
);

COMMIT;

