\set ON_ERROR_STOP on

BEGIN;

-- PHASE: control-prepare
SET ROLE janus_control;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

-- Official TWSE 2027 (ROC 116) weekday non-trading closures (19 weekday closures; 242 trading days).
DO $migration$
DECLARE
    existing_value jsonb;
    previous_holidays jsonb;
    merged_holidays jsonb;
BEGIN
    IF EXISTS (
        SELECT 1 FROM control.schema_migrations
        WHERE version = '087_twse_2027_holiday_overrides'
    ) THEN
        RETURN;
    END IF;

    SELECT value_json
      INTO existing_value
      FROM control.admin_settings
     WHERE setting_key = 'schedule'
     FOR UPDATE;

    IF existing_value IS NULL THEN
        RAISE EXCEPTION 'schedule admin setting is required before applying TWSE 2027 holiday overrides';
    END IF;

    previous_holidays := COALESCE(existing_value->'holiday_overrides', '[]'::jsonb);

    SELECT jsonb_agg(day ORDER BY day)
      INTO merged_holidays
      FROM (
        SELECT DISTINCT day
          FROM (
            SELECT value AS day
              FROM jsonb_array_elements_text(previous_holidays) AS current(value)
            UNION ALL
            SELECT day
              FROM (VALUES
                ('2027-01-01'),
                ('2027-02-02'),
                ('2027-02-03'),
                ('2027-02-04'),
                ('2027-02-05'),
                ('2027-02-08'),
                ('2027-02-09'),
                ('2027-02-10'),
                ('2027-03-01'),
                ('2027-04-05'),
                ('2027-04-06'),
                ('2027-04-30'),
                ('2027-06-09'),
                ('2027-09-15'),
                ('2027-09-28'),
                ('2027-10-11'),
                ('2027-10-25'),
                ('2027-12-24'),
                ('2027-12-31')
              ) AS official(day)
          ) AS combined
      ) AS deduplicated;

    UPDATE control.admin_settings
       SET value_json = jsonb_set(existing_value, '{holiday_overrides}', merged_holidays, true),
           version = version + 1,
           updated_at = now(),
           updated_by = 'migration-087-twse-2027-calendar'
     WHERE setting_key = 'schedule';

    INSERT INTO control.admin_audit(
        action, resource, resource_key, actor, detail_json, created_at
    ) VALUES (
        'update',
        'setting',
        'schedule',
        'migration-087-twse-2027-calendar',
        jsonb_build_object(
            'reason', 'add official TWSE 2027 (ROC 116) weekday holiday overrides (19 closures, 242 trading days)',
            'holiday_override_count', jsonb_array_length(merged_holidays),
            'previous_holiday_overrides', previous_holidays,
            'preserved_existing_overrides', true
        ),
        now()
    );
END
$migration$;

RESET ROLE;

-- PHASE: acceptance
SELECT
    (SELECT count(DISTINCT d)
       FROM jsonb_array_elements_text(COALESCE(value_json->'holiday_overrides', '[]'::jsonb)) AS d
      WHERE d IN (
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
      )) = 19,
    jsonb_array_length(COALESCE(value_json->'holiday_overrides', '[]'::jsonb)) <= 100
FROM control.admin_settings
WHERE setting_key = 'schedule';

INSERT INTO control.schema_migrations(version)
VALUES ('087_twse_2027_holiday_overrides')
ON CONFLICT DO NOTHING;

COMMIT;
