\set ON_ERROR_STOP on

BEGIN;

SET ROLE janus_control;

DELETE FROM control.stock_detail_publications WHERE pub_kind = 'etf_profile_v1';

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
        'financial_ratios_v1'
    ));

DELETE FROM control.schema_migrations WHERE version = '086_etf_profile_publication';

RESET ROLE;

COMMIT;
