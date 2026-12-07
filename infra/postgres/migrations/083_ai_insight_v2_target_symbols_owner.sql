\set ON_ERROR_STOP on
BEGIN;
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';

-- 修正 082 函式擁有者：private.watchlist / private.current_positions 屬 janus_private_api，
-- 因此 SECURITY DEFINER 函式必須由 janus_private_api 擁有，janus_mart_publication 才能呼叫。
DROP FUNCTION IF EXISTS control.ai_insight_v2_target_symbols();
GRANT CREATE ON SCHEMA control TO janus_private_api;

-- PHASE: private-api
SET ROLE janus_private_api;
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

-- PHASE: control-finalize
REVOKE CREATE ON SCHEMA control FROM janus_private_api;

-- PHASE: acceptance
SELECT has_function_privilege('janus_mart_publication', 'control.ai_insight_v2_target_symbols()', 'EXECUTE'),
       NOT has_table_privilege('janus_mart_publication', 'private.watchlist', 'SELECT'),
       NOT has_table_privilege('janus_mart_publication', 'private.current_positions', 'SELECT'),
       NOT has_function_privilege('janus_public_api', 'control.ai_insight_v2_target_symbols()', 'EXECUTE'),
       (SELECT pg_get_userbyid(proowner) = 'janus_private_api'
        FROM pg_proc WHERE oid = 'control.ai_insight_v2_target_symbols()'::regprocedure);

INSERT INTO control.schema_migrations(version)
VALUES ('083_ai_insight_v2_target_symbols_owner') ON CONFLICT DO NOTHING;
RESET ROLE;
COMMIT;
