\set ON_ERROR_STOP on

BEGIN;

-- PHASE: control-prepare
SET ROLE janus_control;

-- Stock Detail v2 (L337-L347): company profiles & deterministic/official publications.
-- Owner-independent public stock research data; zero private holdings/cash fields.
CREATE TABLE IF NOT EXISTS control.stock_company_profiles (
    symbol varchar(20) PRIMARY KEY REFERENCES control.stock_master(symbol) ON DELETE CASCADE,
    market varchar(16) NOT NULL CHECK (market IN ('TWSE', 'TPEX')),
    company_name text,
    industry_code varchar(16),
    industry_name text,
    incorporation_date date,
    listing_date date,
    par_value_text text,
    paid_in_capital_twd numeric(24,2),
    issued_shares bigint,
    foreign_registration text,
    website text,
    business_summary text,
    source_id varchar(32) NOT NULL,
    as_of_date date NOT NULL,
    payload_json jsonb NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS stock_company_profiles_industry_idx
    ON control.stock_company_profiles(industry_code)
    WHERE industry_code IS NOT NULL;

CREATE TABLE IF NOT EXISTS control.stock_detail_publications (
    symbol varchar(20) NOT NULL REFERENCES control.stock_master(symbol) ON DELETE CASCADE,
    pub_kind varchar(40) NOT NULL CHECK (pub_kind IN (
        'attributes_v1',
        'peer_pe_v1',
        'bull_bear_v1',
        'tdcc_chips_v1',
        'investor_conferences_v1',
        'financial_ratios_v1'
    )),
    as_of_date date NOT NULL,
    source_ids jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(source_ids) = 'array'),
    calculation_version varchar(64) NOT NULL,
    payload_json jsonb NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, pub_kind)
);

CREATE INDEX IF NOT EXISTS stock_detail_publications_kind_date_idx
    ON control.stock_detail_publications(pub_kind, as_of_date DESC);

GRANT SELECT, INSERT, UPDATE ON control.stock_detail_publications TO janus_mart_publication;
GRANT SELECT ON control.stock_company_profiles, control.market_serving_recent TO janus_mart_publication;

RESET ROLE;

GRANT USAGE ON SCHEMA control TO janus_publication;
GRANT SELECT ON control.stock_company_profiles, control.stock_detail_publications TO janus_publication;

-- PHASE: publication
SET ROLE janus_publication;

CREATE OR REPLACE VIEW publication.stock_company_profiles
WITH (security_barrier = true) AS
SELECT
    p.symbol,
    p.market,
    p.company_name,
    p.industry_code,
    p.industry_name,
    p.incorporation_date,
    p.listing_date,
    p.par_value_text,
    p.paid_in_capital_twd,
    p.issued_shares,
    p.foreign_registration,
    p.website,
    p.business_summary,
    p.source_id,
    p.as_of_date,
    p.payload_json,
    p.updated_at
FROM control.stock_company_profiles AS p
JOIN control.stock_master AS m ON m.symbol = p.symbol
WHERE m.enabled = true;

CREATE OR REPLACE VIEW publication.stock_detail_publications
WITH (security_barrier = true) AS
SELECT
    p.symbol,
    p.pub_kind,
    p.as_of_date,
    p.source_ids,
    p.calculation_version,
    p.payload_json,
    p.updated_at
FROM control.stock_detail_publications AS p
JOIN control.stock_master AS m ON m.symbol = p.symbol
WHERE m.enabled = true;

RESET ROLE;

REVOKE ALL ON publication.stock_company_profiles, publication.stock_detail_publications FROM PUBLIC;
GRANT SELECT ON publication.stock_company_profiles, publication.stock_detail_publications TO janus_public_api;

-- PHASE: acceptance
SELECT
    to_regclass('publication.stock_company_profiles') IS NOT NULL,
    to_regclass('publication.stock_detail_publications') IS NOT NULL,
    has_table_privilege('janus_public_api', 'publication.stock_company_profiles', 'SELECT'),
    has_table_privilege('janus_public_api', 'publication.stock_detail_publications', 'SELECT'),
    NOT has_table_privilege('janus_public_api', 'control.stock_detail_publications', 'SELECT'),
    has_table_privilege('janus_mart_publication', 'control.stock_detail_publications', 'SELECT'),
    has_table_privilege('janus_mart_publication', 'control.stock_detail_publications', 'INSERT'),
    has_table_privilege('janus_mart_publication', 'control.stock_detail_publications', 'UPDATE'),
    has_table_privilege('janus_mart_publication', 'control.stock_company_profiles', 'SELECT'),
    has_table_privilege('janus_mart_publication', 'control.market_serving_recent', 'SELECT');

INSERT INTO control.schema_migrations(version)
VALUES ('084_stock_detail_v2_publications')
ON CONFLICT(version) DO NOTHING;

COMMIT;
