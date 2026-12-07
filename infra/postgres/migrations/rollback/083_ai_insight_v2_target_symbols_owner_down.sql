\set ON_ERROR_STOP on
BEGIN;
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';

DROP FUNCTION IF EXISTS control.ai_insight_v2_target_symbols();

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
DELETE FROM control.schema_migrations WHERE version = '083_ai_insight_v2_target_symbols_owner';

RESET ROLE;
COMMIT;
