\set ON_ERROR_STOP on

BEGIN;

-- PHASE: control-prepare
SET ROLE janus_control;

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
    ));

RESET ROLE;

-- PHASE: acceptance
SELECT
    pg_get_constraintdef(oid) LIKE '%etf_profile_v1%' AS has_etf_profile_v1_kind
FROM pg_constraint
WHERE conname = 'stock_detail_publications_pub_kind_check'
  AND conrelid = 'control.stock_detail_publications'::regclass;

INSERT INTO control.schema_migrations(version)
VALUES ('086_etf_profile_publication')
ON CONFLICT(version) DO NOTHING;

COMMIT;
