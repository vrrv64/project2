
-- ============================================================
-- Trade-level R configuration
-- Migration: 002
--
-- Each BUY transaction gets its own R configuration.
-- Episodes remain as grouping records.
--
-- Existing episode configurations are transferred to the
-- opening BUY of that episode.
--
-- Subsequent BUYs require their own configuration.
-- ============================================================

BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS trade_r_lot_configs (
    buy_trade_id INTEGER PRIMARY KEY,

    episode_id INTEGER NOT NULL,

    entry_price REAL NOT NULL,
    initial_stop REAL NOT NULL,
    current_stop REAL,

    initial_risk_per_share REAL NOT NULL,

    opening_risk_amount REAL NOT NULL,
    total_initial_risk_amount REAL NOT NULL,

    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(buy_trade_id)
        REFERENCES trades(id)
        ON DELETE RESTRICT,

    FOREIGN KEY(episode_id)
        REFERENCES trade_r_episodes(episode_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_trade_r_lot_configs_episode
ON trade_r_lot_configs(episode_id);

-- Migrate existing episode-level configurations.
-- episode_id is also the opening BUY transaction ID.

INSERT OR IGNORE INTO trade_r_lot_configs (
    buy_trade_id,
    episode_id,
    entry_price,
    initial_stop,
    current_stop,
    initial_risk_per_share,
    opening_risk_amount,
    total_initial_risk_amount,
    updated_at
)
SELECT
    c.episode_id,
    c.episode_id,
    c.entry_price,
    c.initial_stop,
    c.current_stop,
    c.initial_risk_per_share,
    c.opening_risk_amount,
    c.total_initial_risk_amount,
    c.updated_at
FROM trade_r_configs c
JOIN trades t
    ON t.id = c.episode_id
   AND t.type = 'BUY'
JOIN trade_r_episodes e
    ON e.episode_id = c.episode_id;

COMMIT;
