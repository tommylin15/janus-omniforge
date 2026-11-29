\set ON_ERROR_STOP on
BEGIN;
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';

-- 授權 janus_mart_publication 寫入公共洞察 v2 快照，並透過去識別函式讀取自選／持股聯集母體。
GRANT SELECT, INSERT, UPDATE ON control.stock_insight_v2_snapshots TO janus_mart_publication;
GRANT SELECT ON control.stock_serving_recent, control.stock_master TO janus_mart_publication;

CREATE OR REPLACE FUNCTION control.ai_insight_v2_target_symbols()
RETURNS TABLE(symbol text, market text, stock_name text, instrument_kind text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = control, private, pg_catalog AS $$
    SELECT DISTINCT ON (s.symbol)
        s.symbol::text,
        COALESCE(s.market, 'TWSE')::text AS market,
        COALESCE(s.name, s.symbol)::text AS stock_name,
        COALESCE(ip.instrument_kind, 'EQUITY')::text AS instrument_kind
    FROM (
        SELECT symbol FROM private.watchlist WHERE active
        UNION
        SELECT symbol FROM private.current_positions WHERE shares > 0
    ) u
    JOIN control.stock_master s ON s.symbol = u.symbol
    LEFT JOIN control.official_instrument_identity_provenance ip ON ip.symbol = s.symbol
    WHERE s.enabled
    ORDER BY s.symbol;
$$;

REVOKE ALL ON FUNCTION control.ai_insight_v2_target_symbols() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION control.ai_insight_v2_target_symbols() TO janus_mart_publication;

-- PHASE: acceptance
SELECT has_table_privilege('janus_mart_publication', 'control.stock_insight_v2_snapshots', 'SELECT'),
       has_table_privilege('janus_mart_publication', 'control.stock_insight_v2_snapshots', 'INSERT'),
       has_table_privilege('janus_mart_publication', 'control.stock_insight_v2_snapshots', 'UPDATE'),
       has_function_privilege('janus_mart_publication', 'control.ai_insight_v2_target_symbols()', 'EXECUTE'),
       NOT has_table_privilege('janus_mart_publication', 'private.current_positions', 'SELECT'),
       NOT has_table_privilege('janus_public_api', 'control.stock_insight_v2_snapshots', 'SELECT');

INSERT INTO control.schema_migrations(version)
VALUES ('082_ai_insight_v2_mart_access') ON CONFLICT DO NOTHING;
RESET ROLE;
COMMIT;
