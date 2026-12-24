\set ON_ERROR_STOP on
BEGIN;
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';

-- Pre-aggregated daily portfolio value-history cache derived from Owner
-- workspace_snapshots. Avoids scanning/parsing full Iceberg history on every
-- chart load. Strict owner isolation by user_id; no cross-owner FK coupling.
CREATE TABLE IF NOT EXISTS private.portfolio_value_history_daily (
    user_id uuid NOT NULL,
    valuation_date date NOT NULL,
    ledger_version bigint NOT NULL DEFAULT 0 CHECK (ledger_version >= 0),
    change_version bigint NOT NULL DEFAULT 0 CHECK (change_version >= 0),
    snapshot_id text NOT NULL DEFAULT '',
    currency char(3) NOT NULL DEFAULT 'TWD' CHECK (currency = 'TWD'),
    market_value numeric(24,4),
    cost_basis numeric(24,4) NOT NULL,
    cash_balance numeric(24,4),
    cash_status text NOT NULL DEFAULT 'unavailable'
        CHECK (cash_status IN ('available', 'not_configured', 'unavailable')),
    status text NOT NULL CHECK (status IN ('available', 'partial')),
    other_currency_excluded boolean NOT NULL DEFAULT false,
    positions_json jsonb NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(positions_json) = 'array'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, valuation_date)
);

CREATE TABLE IF NOT EXISTS private.portfolio_value_history_state (
    user_id uuid PRIMARY KEY,
    synced_from date,
    synced_through date,
    synced_ledger_version bigint NOT NULL DEFAULT 0 CHECK (synced_ledger_version >= 0),
    synced_change_version bigint NOT NULL DEFAULT 0 CHECK (synced_change_version >= 0),
    truncated boolean NOT NULL DEFAULT false,
    last_checked_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON private.portfolio_value_history_daily, private.portfolio_value_history_state FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON private.portfolio_value_history_daily, private.portfolio_value_history_state TO janus_private_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON private.portfolio_value_history_daily, private.portfolio_value_history_state TO janus_private_pipeline;

-- PHASE: acceptance
SELECT
    to_regclass('private.portfolio_value_history_daily') IS NOT NULL,
    to_regclass('private.portfolio_value_history_state') IS NOT NULL,
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_daily', 'SELECT'),
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_daily', 'INSERT'),
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_daily', 'UPDATE'),
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_daily', 'DELETE'),
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_state', 'SELECT'),
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_state', 'INSERT'),
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_state', 'UPDATE'),
    has_table_privilege('janus_private_api', 'private.portfolio_value_history_state', 'DELETE'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_daily', 'SELECT'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_daily', 'INSERT'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_daily', 'UPDATE'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_daily', 'DELETE'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_state', 'SELECT'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_state', 'INSERT'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_state', 'UPDATE'),
    has_table_privilege('janus_private_pipeline', 'private.portfolio_value_history_state', 'DELETE'),
    NOT has_table_privilege('janus_public_api', 'private.portfolio_value_history_daily', 'SELECT'),
    NOT has_table_privilege('janus_public_api', 'private.portfolio_value_history_state', 'SELECT');

INSERT INTO control.schema_migrations(version)
VALUES ('085_portfolio_value_history_daily') ON CONFLICT DO NOTHING;
RESET ROLE;
COMMIT;
