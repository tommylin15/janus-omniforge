\set ON_ERROR_STOP on
BEGIN;
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';

-- Reversible rollback for pre-aggregated portfolio value-history cache tables.
DROP TABLE IF EXISTS private.portfolio_value_history_daily;
DROP TABLE IF EXISTS private.portfolio_value_history_state;
DELETE FROM control.schema_migrations WHERE version = '085_portfolio_value_history_daily';

RESET ROLE;
COMMIT;
