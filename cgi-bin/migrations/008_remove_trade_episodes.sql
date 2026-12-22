
-- ============================================================
-- Remove active trade episode architecture
-- Migration: 008
--
-- Every BUY transaction is an independent lot.
--
-- Changes:
--   1. Remove episode_id from trade_r_lot_configs.
--   2. Preserve all existing BUY-lot configurations.
--   3. Preserve legacy BUY-to-episode mapping for historical
--      trade_r_history compatibility.
--   4. Remove the active trade_r_episodes table.
--   5. Preserve trade_r_history without modification.
--
-- FIFO allocations and BUY-lot R-level progress/history
-- are not modified.
-- ============================================================

BEGIN IMMEDIATE;


-- ------------------------------------------------------------
-- 1. Rebuild trade_r_lot_configs without episode_id.
-- ------------------------------------------------------------

CREATE TABLE trade_r_lot_configs_new (
    buy_trade_id INTEGER PRIMARY KEY,

    entry_price REAL NOT NULL,
    initial_stop REAL NOT NULL,
    current_stop REAL,

    initial_risk_per_share REAL NOT NULL,

    opening_risk_amount REAL NOT NULL,
    total_initial_risk_amount REAL NOT NULL,

    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(buy_trade_id)
        REFERENCES trades(id)
        ON DELETE RESTRICT
);


-- Preserve every existing individual BUY-lot configuration.

INSERT INTO trade_r_lot_configs_new (
    buy_trade_id,
    entry_price,
    initial_stop,
    current_stop,
    initial_risk_per_share,
    opening_risk_amount,
    total_initial_risk_amount,
    updated_at
)
SELECT
    buy_trade_id,
    entry_price,
    initial_stop,
    current_stop,
    initial_risk_per_share,
    opening_risk_amount,
    total_initial_risk_amount,
    updated_at
FROM trade_r_lot_configs;


DROP TABLE trade_r_lot_configs;

ALTER TABLE trade_r_lot_configs_new
RENAME TO trade_r_lot_configs;


-- ------------------------------------------------------------
-- 2. Preserve legacy BUY-to-episode mapping without an
--    active episode foreign-key dependency.
--
--    This mapping is retained exclusively for the existing
--    read-only get_trade_r_history() compatibility function.
-- ------------------------------------------------------------

CREATE TABLE trade_r_episode_buys_legacy (
    buy_trade_id INTEGER PRIMARY KEY,
    episode_id INTEGER NOT NULL,

    FOREIGN KEY(buy_trade_id)
        REFERENCES trades(id)
        ON DELETE CASCADE
);


INSERT INTO trade_r_episode_buys_legacy (
    buy_trade_id,
    episode_id
)
SELECT
    buy_trade_id,
    episode_id
FROM trade_r_episode_buys;


DROP TABLE trade_r_episode_buys;

ALTER TABLE trade_r_episode_buys_legacy
RENAME TO trade_r_episode_buys;


CREATE INDEX idx_trade_r_episode_buys_episode
ON trade_r_episode_buys(episode_id);


-- ------------------------------------------------------------
-- 3. Remove active episode records.
--
--    The historical mapping and archived history records
--    have already been preserved independently.
-- ------------------------------------------------------------

DROP TABLE trade_r_episodes;


-- ------------------------------------------------------------
-- 4. Commit.
--
--    Intentionally retained:
--      trade_r_history
--      trade_r_episode_buys (legacy mapping only)
--      trade_lot_r_level_progress
--      trade_lot_r_level_history
--      trade_r_lot_configs
-- ------------------------------------------------------------

COMMIT;

