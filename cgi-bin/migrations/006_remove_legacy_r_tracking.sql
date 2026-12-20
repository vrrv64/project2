
-- ============================================================
-- Remove legacy and intermediate R-tracking tables
-- Migration: 006
--
-- The current design stores R configuration and progress
-- independently for each BUY transaction.
--
-- No data migration is required.
-- Existing lot configurations and progress are preserved.
-- ============================================================

BEGIN IMMEDIATE;

DROP TABLE IF EXISTS r_level_progress;

DROP TABLE IF EXISTS holding_r_levels;

DROP TABLE IF EXISTS trade_r_configs;

COMMIT;

