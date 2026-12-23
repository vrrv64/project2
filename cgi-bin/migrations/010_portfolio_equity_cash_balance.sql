-- ============================================================
-- Portfolio equity history: cash balance
-- Migration: 010
--
-- Adds historical cash balance to the existing performance
-- history table.
-- ============================================================

BEGIN IMMEDIATE;

ALTER TABLE portfolio_equity_history
ADD COLUMN cash_balance REAL NOT NULL DEFAULT 0;

COMMIT;

