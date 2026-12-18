
-- ============================================================
-- Trade-level R history
-- Migration: 001
--
-- episode_id is the opening BUY transaction ID.
-- Multiple BUY transactions can belong to one episode.
-- ============================================================

CREATE TABLE IF NOT EXISTS trade_r_episodes (
    episode_id INTEGER PRIMARY KEY,

    portfolio_id INTEGER NOT NULL,
    symbol TEXT NOT NULL,

    opened_date TEXT NOT NULL,
    closed_date TEXT,

    closing_sell_trade_id INTEGER,

    status TEXT NOT NULL DEFAULT 'OPEN'
        CHECK(status IN ('OPEN', 'CLOSED')),

    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(episode_id)
        REFERENCES trades(id)
        ON DELETE RESTRICT,

    FOREIGN KEY(portfolio_id)
        REFERENCES portfolios(id)
        ON DELETE CASCADE,

    FOREIGN KEY(closing_sell_trade_id)
        REFERENCES trades(id)
        ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_trade_r_episodes_portfolio
ON trade_r_episodes(portfolio_id, symbol, status);


-- Every BUY lot belongs to one episode.

CREATE TABLE IF NOT EXISTS trade_r_episode_buys (
    buy_trade_id INTEGER PRIMARY KEY,
    episode_id INTEGER NOT NULL,

    FOREIGN KEY(buy_trade_id)
        REFERENCES trades(id)
        ON DELETE CASCADE,

    FOREIGN KEY(episode_id)
        REFERENCES trade_r_episodes(episode_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_trade_r_episode_buys_episode
ON trade_r_episode_buys(episode_id);


-- Active R configuration.

CREATE TABLE IF NOT EXISTS trade_r_configs (
    episode_id INTEGER PRIMARY KEY,

    entry_price REAL NOT NULL,
    initial_stop REAL NOT NULL,
    current_stop REAL,

    initial_risk_per_share REAL NOT NULL,
    opening_risk_amount REAL NOT NULL,
    total_initial_risk_amount REAL NOT NULL,

    average_entry_price REAL,

    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(episode_id)
        REFERENCES trade_r_episodes(episode_id)
        ON DELETE CASCADE
);


-- Permanent historical snapshot.

CREATE TABLE IF NOT EXISTS trade_r_history (
    episode_id INTEGER PRIMARY KEY,

    portfolio_id INTEGER NOT NULL,
    symbol TEXT NOT NULL,

    opening_buy_trade_id INTEGER NOT NULL,
    closing_sell_trade_id INTEGER NOT NULL,

    opened_date TEXT NOT NULL,
    closed_date TEXT NOT NULL,

    entry_price REAL NOT NULL,
    average_entry_price REAL,

    initial_stop REAL NOT NULL,

    initial_risk_per_share REAL NOT NULL,
    opening_risk_amount REAL NOT NULL,
    total_initial_risk_amount REAL NOT NULL,

    quantity_at_closure REAL NOT NULL,

    archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(portfolio_id)
        REFERENCES portfolios(id)
        ON DELETE CASCADE,

    FOREIGN KEY(opening_buy_trade_id)
        REFERENCES trades(id)
        ON DELETE RESTRICT,

    FOREIGN KEY(closing_sell_trade_id)
        REFERENCES trades(id)
        ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_trade_r_history_portfolio
ON trade_r_history(portfolio_id, closed_date);

CREATE INDEX IF NOT EXISTS idx_trade_r_history_symbol
ON trade_r_history(portfolio_id, symbol);
