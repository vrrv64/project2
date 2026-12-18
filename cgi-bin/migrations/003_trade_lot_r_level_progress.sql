
CREATE TABLE IF NOT EXISTS trade_lot_r_level_progress (
    portfolio_id INTEGER NOT NULL,
    buy_trade_id INTEGER NOT NULL,
    r_level INTEGER NOT NULL,
    reached INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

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
    idx_trade_lot_r_progress_portfolio
ON trade_lot_r_level_progress (
    portfolio_id,
    buy_trade_id
);
