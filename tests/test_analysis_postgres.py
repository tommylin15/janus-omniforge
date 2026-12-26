"""Real PostgreSQL security/concurrency gate; CI uses an isolated service DB."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import psycopg
from psycopg.rows import dict_row
from fastapi import HTTPException

from packages.analysis_product import content_hash
from services.api.analysis import AnalysisService, CEOCapabilityIn, CEOProfileIn


def test_change_projection_replay_and_previous_state_are_persisted_atomically(database):
    from hashlib import sha256
    from tests.test_analysis_product import product_inputs
    from tests.test_change_analysis import fact
    from intelligence_mart.product_runtime import persist_products
    from intelligence_mart.specialists import digest
    manifest, artifacts = product_inputs()
    manifest['analysis_as_of'] = '2026-08-02'
    manifest['execution_id'] = str(uuid4())
    objects = {}
    for reference, artifact in zip(manifest['specialists'], artifacts):
        raw = json.dumps(artifact).encode()
        name = 'specialists/' + artifact['role'] + '.json'
        objects[name] = raw
        reference.update(artifact_uri='gs://mart/' + name, artifact_hash='sha256:' + sha256(raw).hexdigest())
    class Store:
        def read(self, name):
            return objects[name]
    def prepare():
        name = f'executions/{manifest["execution_id"]}/change-facts.json'
        objects[name] = json.dumps({'views': {session: {'cutoff_at': '2026-08-02T00:00:00Z',
            'symbols': {'2330': [fact()]}} for session in ('premarket', 'postmarket')}}).encode()
        manifest['change_facts'] = {'artifact_uri': 'gs://mart/' + name,
                                  'artifact_hash': 'sha256:' + sha256(objects[name]).hexdigest()}
        manifest['output_hash'] = digest({k: v for k, v in manifest.items() if k != 'output_hash'})
    prepare()
    with psycopg.connect(database) as connection:
        connection.execute('SET ROLE janus_mart_publication')
        persist_products(connection, manifest, Store(), 'mart')
        first = connection.execute('SELECT payload_json FROM private.specialist_product WHERE execution_id=%s',
                                    (manifest['execution_id'],)).fetchone()[0]
        persist_products(connection, manifest, Store(), 'mart')
        replay = connection.execute('SELECT payload_json FROM private.specialist_product WHERE execution_id=%s',
                                    (manifest['execution_id'],)).fetchone()[0]
        assert replay == first
        manifest['execution_id'] = str(uuid4())
        prepare()
        persist_products(connection, manifest, Store(), 'mart')
        second = connection.execute('SELECT payload_json FROM private.specialist_product WHERE execution_id=%s',
                                    (manifest['execution_id'],)).fetchone()[0]
        a = first['change_analysis']['premarket']['observations'][0]
        b = second['change_analysis']['premarket']['observations'][0]
        assert a['state'] == 'new' and b['state'] == 'ongoing'
        assert a['observation_id'] == b['observation_id']
        assert second['model_quality'] == 'NOT_VERIFIED'
        assert second['content_hash'] == content_hash({k: v for k, v in second.items() if k != 'content_hash'})


@pytest.fixture(scope='module')
def database():
    dsn = os.getenv('ANALYSIS_TEST_DSN')
    if not dsn:
        pytest.skip('isolated PostgreSQL service unavailable locally; mandatory release CI gate')
    # Never initialize a production database. This gate has a dedicated CI DB.
    with psycopg.connect(dsn, autocommit=True) as connection:
        info = connection.info
        assert info.dbname == 'janus_analysis_test' and info.host in {'localhost', '127.0.0.1', 'postgres'}
        for role in ('janus_control', 'janus_private_api', 'janus_mart_publication', 'janus_public_api'):
            if not connection.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (role,)).fetchone():
                connection.execute(f'CREATE ROLE {role} NOLOGIN')
        connection.execute('CREATE SCHEMA IF NOT EXISTS control AUTHORIZATION janus_control')
        connection.execute('CREATE SCHEMA IF NOT EXISTS private AUTHORIZATION janus_control')
        connection.execute('REVOKE ALL ON SCHEMA private,control FROM PUBLIC')
        connection.execute('GRANT USAGE ON SCHEMA private TO janus_private_api')
        connection.execute('SET ROLE janus_control')
        connection.execute('CREATE TABLE IF NOT EXISTS control.schema_migrations(version text PRIMARY KEY)')
        connection.execute('CREATE TABLE IF NOT EXISTS private.ledger_events(event_id uuid PRIMARY KEY)')
        connection.execute('CREATE TABLE IF NOT EXISTS private.current_positions(user_id uuid)')
        connection.execute('RESET ROLE')
        sql = (Path(__file__).parents[1] / 'infra/postgres/migrations/051_analysis_product.sql').read_text()
        connection.execute('\n'.join(line for line in sql.splitlines() if not line.startswith('\\')))
        quota_sql = (Path(__file__).parents[1] / 'infra/postgres/migrations/052_ceo_daily_quota_50.sql').read_text()
        connection.execute('\n'.join(line for line in quota_sql.splitlines() if not line.startswith('\\')))
    return dsn


class Repository:
    def __init__(self, dsn, owner):
        self.dsn, self.owner = dsn, owner

    @contextmanager
    def _connection(self):
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            connection.execute('SET ROLE janus_private_api')
            yield connection

    def user_id_for_email(self, _email):
        return self.owner


@pytest.fixture
def service(database):
    owner = uuid4()
    service = AnalysisService(Repository(database, owner))
    value = {'symbol': '2330', 'execution_id': str(uuid4()),
             'analysis_as_of': str(datetime.now(ZoneInfo('Asia/Taipei')).date()),
             'specialists': [{'role': 'quant', 'status': 'partial', 'baseline_status': 'available',
                             'output_hash': 'sha256:' + '1'*64}]}
    value['content_hash'] = content_hash(value)
    with psycopg.connect(database) as connection:
        connection.execute('SET ROLE janus_control')
        connection.execute('''INSERT INTO private.specialist_product
            (execution_id,symbol,analysis_as_of,content_hash,payload_json) VALUES (%s,%s,%s,%s,%s::jsonb)''',
            (value['execution_id'], '2330', value['analysis_as_of'], value['content_hash'], json.dumps(value)))
    service.save_capability(CEOCapabilityIn(email='test@example.com', enabled=True, daily_quota=3,
        cooldown_seconds=60, expected_version=0, reason='CI security gate'), 'admin@example.com')
    with psycopg.connect(database) as connection:
        version = connection.execute("SELECT max(version) FROM private.ceo_profile_revisions WHERE profile_id='default'").fetchone()[0]
    service.save_profile('default', CEOProfileIn(approved=True, expected_version=version, reason='CI fixture'), 'admin@example.com')
    return service, owner


def test_ceo_quota_50_is_db_enforced_without_changing_prior_revision(database, service):
    api, owner = service
    old = api.capability(owner)['capability']
    assert old['daily_quota'] == 3
    api.save_capability(CEOCapabilityIn(email='test@example.com', enabled=True,
        daily_quota=50, cooldown_seconds=300, expected_version=old['version'],
        reason='approved owner quota'), 'admin@example.com')
    fresh = api.capability(owner)['capability']
    assert fresh['daily_quota'] == 50 and fresh['cooldown_seconds'] == 300
    with psycopg.connect(database) as connection:
        assert connection.execute(
            "SELECT 1 FROM control.schema_migrations WHERE version='052_ceo_daily_quota_50'"
        ).fetchone()
        connection.execute('SET ROLE janus_private_api')
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute("""INSERT INTO private.ceo_capability_revisions
                (user_id,version,enabled,daily_quota,cooldown_seconds,actor,reason)
                VALUES (%s,%s,true,51,300,'test','reject')""", (owner, old['version'] + 2))



def test_concurrent_idempotency_and_active_quota_are_database_enforced(service):
    api, owner = service
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: api.enqueue(owner, '2330', 'default', 'same-key'), range(4)))
    assert len({r['request_id'] for r in results}) == 1
    assert sum(not r.get('already_requested', False) for r in results) == 1
    with pytest.raises(HTTPException) as error:
        api.enqueue(owner, '2330', 'default', 'new-key')
    assert error.value.status_code == 429
    request_id = results[0]['request_id']
    from services.api.repository import NotFoundError
    with pytest.raises(NotFoundError):
        api.request_status(uuid4(), request_id)
    assert api.cancel(owner, request_id)['status'] == 'CANCELLED'
    assert api.request_status(owner, request_id)['finished_at'] is not None


def test_terminal_report_and_worker_private_boundary(database, service):
    api, owner = service
    request_id = api.enqueue(owner, '2330', 'default', 'terminal-test')['request_id']
    with psycopg.connect(database) as connection:
        connection.execute('SET ROLE janus_mart_publication')
        connection.execute("UPDATE private.ceo_requests SET status='SUCCEEDED',report_json='{}',report_hash=%s WHERE request_id=%s",
                           (content_hash({}), request_id))
    with psycopg.connect(database) as connection:
        connection.execute('SET ROLE janus_mart_publication')
        with pytest.raises(psycopg.errors.RaiseException, match='immutable'):
            connection.execute("UPDATE private.ceo_requests SET status='FAILED' WHERE request_id=%s", (request_id,))
    for role, statement in (
        ('janus_mart_publication', 'SELECT * FROM private.ledger_events'),
        ('janus_mart_publication', 'SELECT * FROM private.current_positions'),
        ('janus_private_api', "UPDATE private.ceo_requests SET report_json='{}'"),
        ('janus_public_api', 'SELECT * FROM private.ceo_requests'),
    ):
        with psycopg.connect(database) as connection:
            connection.execute(f'SET ROLE {role}')
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)


def test_capability_version_revocation_and_profile_snapshot(service):
    api, owner = service
    request_id = api.enqueue(owner, '2330', 'default', 'frozen-profile')['request_id']
    before = api.request_status(owner, request_id)
    api.save_capability(CEOCapabilityIn(email='test@example.com', enabled=False, daily_quota=0,
        cooldown_seconds=60, expected_version=1, reason='revoke'), 'admin@example.com')
    assert api.capability(owner)['can_request'] is False
    assert api.request_status(owner, request_id)['profile_version'] == before['profile_version']
    assert api.enqueue(owner, '2330', 'default', 'frozen-profile')['already_requested'] is True
    from services.api.repository import ConflictError
    with pytest.raises(ConflictError):
        api.save_capability(CEOCapabilityIn(email='test@example.com', enabled=True, daily_quota=1,
            cooldown_seconds=60, expected_version=1, reason='stale editor'), 'admin@example.com')


def test_worker_recovery_requires_confirmed_cloud_terminal(database, service):
    api, owner = service
    request_id = api.enqueue(owner, '2330', 'default', 'crashed-worker')['request_id']
    with psycopg.connect(database) as connection:
        connection.execute('SET ROLE janus_mart_publication')
        connection.execute("UPDATE private.ceo_requests SET status='RUNNING',worker_execution='janus-ceo-analysis-test' WHERE request_id=%s", (request_id,))
    class Trigger:
        def terminal_execution(self, execution):
            assert execution == 'janus-ceo-analysis-test'
            return False
    api.trigger = Trigger()
    assert api.reconcile(owner, request_id)['status'] == 'RUNNING'
    api.trigger.terminal_execution = lambda _: True
    assert api.reconcile(owner, request_id)['status'] == 'FAILED'
    assert api.request_status(owner, request_id)['safe_reason'] == 'worker_terminal_without_report'


def test_personal_strategy_draft_roundtrip_is_owner_scoped_and_preserves_active_state(database):
    from services.api.personal_strategy import PersonalStrategyService
    from services.api.personal_strategy_contract import StrategyDraft
    with psycopg.connect(database, autocommit=True) as c:
        c.execute('SET ROLE janus_control')
        c.execute("""CREATE TABLE IF NOT EXISTS private.personal_strategy_state (
            user_id uuid PRIMARY KEY, active_version uuid, paused boolean NOT NULL DEFAULT false,
            updated_at timestamptz NOT NULL DEFAULT now())""")
        c.execute('RESET ROLE')
        migration = (Path(__file__).parents[1] / 'infra/postgres/migrations/072_personal_strategy_draft.sql').read_text()
        sql = '\n'.join(line for line in migration.splitlines() if not line.startswith('\\'))
        c.execute(sql)
        c.execute(sql)
        c.execute('GRANT SELECT,INSERT,UPDATE ON private.personal_strategy_state TO janus_private_api')
    owner, other, version = uuid4(), uuid4(), uuid4()
    service = PersonalStrategyService(Repository(database, owner))
    draft = StrategyDraft(template_id='stock', tolerance='moderate', horizon='medium', cash='35', loss='20')
    with service.repo._connection() as c:
        c.execute('INSERT INTO private.personal_strategy_state(user_id,active_version,paused) VALUES(%s,%s,true)', (owner,version))
    assert service.save_draft(owner, draft) == {'saved': True}
    with service.repo._connection() as c:
        assert service.draft(c, owner) == draft.model_dump()
        assert service.draft(c, other) is None
        row = c.execute('SELECT active_version,paused FROM private.personal_strategy_state WHERE user_id=%s', (owner,)).fetchone()
        assert row['active_version'] == version and row['paused'] is True
    service.save_draft(other, draft.model_copy(update={'cash': '10'}))
    with service.repo._connection() as c:
        assert service.draft(c, owner)['cash'] == '35'
        assert service.draft(c, other)['cash'] == '10'
