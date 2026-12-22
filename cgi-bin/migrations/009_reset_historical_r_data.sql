
-- ============================================================
-- Reset historical R tracking data
-- Migration: 009
--
-- Purpose:
-- Clear historical R progress and archived R records so
-- tracking can restart using fee-exclusive calculations.
--
-- Preserve:
--   trade_r_lot_configs
--   trades
--   sale_allocations
--   portfolio data
-- ============================================================

BEGIN IMMEDIATE;

-- Clear active individual BUY-lot R-level progress.
DELETE FROM trade_lot_r_level_progress;

-- Clear archived individual BUY-lot R-level history.
DELETE FROM trade_lot_r_level_history;

-- Clear legacy archived trade-level R history.
DELETE FROM trade_r_history;

COMMIT;

