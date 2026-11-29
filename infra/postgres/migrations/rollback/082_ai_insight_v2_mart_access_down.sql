\set ON_ERROR_STOP on
BEGIN;
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';

DROP FUNCTION IF EXISTS control.ai_insight_v2_target_symbols();
REVOKE INSERT, UPDATE ON control.stock_insight_v2_snapshots FROM janus_mart_publication;
DELETE FROM control.schema_migrations WHERE version = '082_ai_insight_v2_mart_access';

RESET ROLE;
COMMIT;
