\set ON_ERROR_STOP on

BEGIN;

SET ROLE janus_publication;
DROP VIEW IF EXISTS publication.stock_detail_publications;
DROP VIEW IF EXISTS publication.stock_company_profiles;
RESET ROLE;

SET ROLE janus_control;
DROP TABLE IF EXISTS control.stock_detail_publications;
DROP TABLE IF EXISTS control.stock_company_profiles;
DELETE FROM control.schema_migrations WHERE version = '084_stock_detail_v2_publications';
RESET ROLE;

COMMIT;
