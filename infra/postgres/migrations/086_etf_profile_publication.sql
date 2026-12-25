\set ON_ERROR_STOP on

BEGIN;

-- PHASE: control-prepare
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '180s';

-- Extend stock_detail_publications.pub_kind to allow 'etf_profile_v1'
-- for official ETF strategy / holdings / rebalance announcements.
ALTER TABLE control.stock_detail_publications
    DROP CONSTRAINT IF EXISTS stock_detail_publications_pub_kind_check;

ALTER TABLE control.stock_detail_publications
    ADD CONSTRAINT stock_detail_publications_pub_kind_check
    CHECK (pub_kind IN (
        'attributes_v1',
        'peer_pe_v1',
        'bull_bear_v1',
        'tdcc_chips_v1',
        'investor_conferences_v1',
        'financial_ratios_v1',
        'etf_profile_v1'
    )) NOT VALID;

ALTER TABLE control.stock_detail_publications
    VALIDATE CONSTRAINT stock_detail_publications_pub_kind_check;

RESET ROLE;

-- PHASE: acceptance
SELECT EXISTS (
    SELECT 1 FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'control'
      AND t.relname = 'stock_detail_publications'
      AND c.conname = 'stock_detail_publications_pub_kind_check'
      AND pg_get_constraintdef(c.oid) LIKE '%etf_profile_v1%'
);

INSERT INTO control.schema_migrations(version)
VALUES ('086_etf_profile_publication')
ON CONFLICT DO NOTHING;

COMMIT;
