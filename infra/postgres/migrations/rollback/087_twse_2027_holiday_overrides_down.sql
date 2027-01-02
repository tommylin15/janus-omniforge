\set ON_ERROR_STOP on

BEGIN;

SET ROLE janus_control;

DO $rollback$
DECLARE
    existing_value jsonb;
    filtered_holidays jsonb;
BEGIN
    SELECT value_json
      INTO existing_value
      FROM control.admin_settings
     WHERE setting_key = 'schedule'
     FOR UPDATE;

    IF existing_value IS NOT NULL THEN
        SELECT COALESCE(jsonb_agg(day ORDER BY day), '[]'::jsonb)
          INTO filtered_holidays
          FROM jsonb_array_elements_text(COALESCE(existing_value->'holiday_overrides', '[]'::jsonb)) AS day
         WHERE day NOT IN (
             '2027-01-01',
             '2027-02-02', '2027-02-03', '2027-02-04', '2027-02-05',
             '2027-02-08', '2027-02-09', '2027-02-10',
             '2027-03-01',
             '2027-04-05', '2027-04-06',
             '2027-04-30',
             '2027-06-09',
             '2027-09-15',
             '2027-09-28',
             '2027-10-11',
             '2027-10-25',
             '2027-12-24',
             '2027-12-31'
         );

        UPDATE control.admin_settings
           SET value_json = jsonb_set(existing_value, '{holiday_overrides}', filtered_holidays, true),
               version = version + 1,
               updated_at = now(),
               updated_by = 'migration-087-twse-2027-calendar-rollback'
         WHERE setting_key = 'schedule';
    END IF;
END
$rollback$;

DELETE FROM control.schema_migrations WHERE version = '087_twse_2027_holiday_overrides';

RESET ROLE;

COMMIT;
