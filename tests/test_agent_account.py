"""Native account flows use isolated SQLite and never send real email."""
import pytest
from models import User, Organization, ContactGroup, TaskType, TransactionType, ClientBrowseRateLimit, db
from services import agent_account
from services.agent_auth import issue_agent_jwt, load_user_from_jwt

BASE = '/api/agent/v1'

@pytest.fixture(autouse=True)
def isolate_limits(app, monkeypatch):
    with app.app_context():
        ClientBrowseRateLimit.query.delete()
        db.session.commit()
    monkeypatch.setattr('services.inbox_provisioning.provision_inbox_address', lambda user: None)
    monkeypatch.setattr('services.sendgrid_outbound.send_account_welcome', lambda user: True)
    yield
    with app.app_context():
        ClientBrowseRateLimit.query.delete()
        db.session.commit()


def registration(email='native-new@example.com'):
    return dict(email=email, first_name='Native', last_name='Agent', company_name='Native Realty',
                password='a-new-password', confirm_password='a-new-password', accepted_terms='true')


def test_login_cooldown_shared_by_web_mobile_aliases_and_ips(app, seed, client, monkeypatch):
    from services import login_throttle
    now = 1900000000
    monkeypatch.setattr(login_throttle.time, 'time', lambda: now)
    for index in range(10):
        # Alternate the email and username, web and mobile, and source addresses.
        with app.test_client() as browser:
            if index % 2:
                response = browser.post('/login', data={'username': 'owner_a', 'password': 'wrong'},
                                        environ_overrides={'REMOTE_ADDR': f'192.0.2.{index + 1}'})
                assert response.status_code == 200
            else:
                response = browser.post(BASE + '/session', json={'email': ' OWNER_A@test.com ', 'password': 'wrong'},
                                        environ_overrides={'REMOTE_ADDR': f'192.0.2.{index + 1}'})
                assert response.status_code == 401
    blocked = client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'password123'})
    assert blocked.status_code == 429
    assert blocked.headers['Retry-After'] == '300'
    assert 'token' not in blocked.json
    web = client.post('/login', data={'username': 'owner_a@test.com', 'password': 'password123'})
    assert web.status_code == 429
    assert b'Too many sign-in attempts' in web.data
    with client.session_transaction() as session:
        assert '_user_id' not in session
    # Another account is usable, and blocked retries do not extend the cooldown.
    assert client.post(BASE + '/session', json={'email': 'owner_b@test.com', 'password': 'password123'}).status_code == 200
    now += 299
    assert client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'wrong'}).headers['Retry-After'] == '1'
    now += 1
    recovered = client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'password123'})
    assert recovered.status_code == 200 and recovered.json['token']


def test_login_ip_limit_stops_password_spraying_and_ignores_forged_headers(app, client, monkeypatch):
    monkeypatch.delenv('RAILWAY_ENVIRONMENT_ID', raising=False)
    for index in range(60):
        response = client.post(BASE + '/session', json={'email': f'unknown-{index}@example.com', 'password': 'wrong'},
                               headers={'X-Forwarded-For': f'192.0.2.{index + 1}', 'X-Real-IP': f'192.0.2.{index + 1}'})
        assert response.status_code == 401
    blocked = client.post(BASE + '/session', json={'email': 'another@example.com', 'password': 'wrong'})
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers['Retry-After']) <= 300
    assert client.post(BASE + '/session', json={'email': 'another@example.com', 'password': 'wrong'},
                       environ_overrides={'REMOTE_ADDR': '198.51.100.1'}).status_code == 401


def test_successful_logins_do_not_use_or_clear_failure_allowance(app, seed, client):
    for _ in range(9):
        assert client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'wrong'}).status_code == 401
    for _ in range(12):
        assert client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'password123'}).status_code == 200
    assert client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'wrong'}).status_code == 401
    assert client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'password123'}).status_code == 429


def test_concurrent_login_attempts_cannot_bypass_account_limit(app):
    from concurrent.futures import ThreadPoolExecutor
    from services.login_throttle import LoginAttempt, LoginThrottleError

    def reserve(_):
        with app.test_request_context('/'):
            attempt = LoginAttempt()
            try:
                attempt.check_account('parallel@example.com', None)
                return 200
            except LoginThrottleError as exc:
                return exc.status

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(reserve, range(20)))
    assert statuses.count(200) == 10
    assert statuses.count(429) == 10


@pytest.mark.parametrize('scope', ['account', 'ip'])
def test_rejected_retry_does_not_use_allowance_during_successful_login(app, seed, client, monkeypatch, scope):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from services import login_throttle

    if scope == 'ip':
        monkeypatch.setattr(login_throttle, 'IP_LIMIT', 10)
        monkeypatch.setattr(login_throttle, 'ACCOUNT_LIMIT', 60)
    for _ in range(9):
        assert client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'wrong'}).status_code == 401
    verifying, resume = Event(), Event()
    original_check = User.check_password

    def paused_check(user, password):
        verifying.set()
        assert resume.wait(10)
        return original_check(user, password)

    monkeypatch.setattr(User, 'check_password', paused_check)

    def successful_login():
        with app.test_client() as browser:
            return browser.post(BASE + '/session', json={'username': 'owner_a', 'password': 'password123'})

    with ThreadPoolExecutor(max_workers=1) as pool:
        in_flight = pool.submit(successful_login)
        try:
            assert verifying.wait(10)
            rejected = client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'wrong'})
            assert rejected.status_code == 429
        finally:
            resume.set()
        assert in_flight.result(timeout=10).status_code == 200
    assert successful_login().status_code == 200


def test_login_storage_failure_does_not_issue_a_session(app, seed, client, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def unavailable():
        raise OperationalError('unavailable', {}, None)

    with app.app_context():
        monkeypatch.setattr(db.engine, 'begin', unavailable)
    response = client.post(BASE + '/session', json={'username': 'owner_a', 'password': 'password123'})
    assert response.status_code == 503
    assert 'token' not in response.json
    assert response.headers['Retry-After'] == '60'
    web = client.post('/login', data={'username': 'owner_a', 'password': 'password123'})
    assert web.status_code == 503
    with client.session_transaction() as session:
        assert '_user_id' not in session


def test_native_registration_creates_usable_crm_workspace(app, client):
    response = client.post(BASE + '/accounts', json=registration())
    assert response.status_code == 201, response.json
    assert 'Location' not in response.headers
    token = response.json['token']
    with app.app_context():
        user = agent_account.find_email('native-new@example.com')
        assert user.org_role == 'owner' and not user.is_super_admin
        assert user.organization.status == 'active'
        assert user.organization.subscription_tier == 'free'
        assert user.organization.max_contacts == 10000
        assert ContactGroup.query.filter_by(user_id=user.id).count() > 0
        assert TaskType.query.filter_by(organization_id=user.organization_id).count() > 0
        assert TransactionType.query.filter_by(organization_id=user.organization_id).count() == 5
    assert client.get(BASE + '/me', headers={'Authorization': 'Bearer ' + token}).status_code == 200
    assert client.post(BASE + '/session', json={'email': 'NATIVE-NEW@example.com', 'password': 'a-new-password'}).status_code == 200
    assert client.post(BASE + '/accounts', json=registration('NATIVE-NEW@example.com')).status_code == 409


def test_registration_validation_and_atomic_rollback(app, client, monkeypatch):
    data = registration('rollback@example.com')
    data['accepted_terms'] = 'false'
    assert client.post(BASE + '/accounts', json=data).status_code == 400
    data['accepted_terms'] = 'true'
    def fail(*args, **kwargs):
        raise RuntimeError('seed failed')
    monkeypatch.setattr(agent_account, 'create_default_transaction_types_for_org', fail)
    with app.app_context():
        before = Organization.query.count()
    assert client.post(BASE + '/accounts', json=data).status_code == 503
    with app.app_context():
        assert agent_account.find_email(data['email']) is None
        assert Organization.query.count() == before


def test_reset_code_changes_password_once_and_revokes_session(app, seed, client, monkeypatch):
    codes = []
    monkeypatch.setattr('services.email_service.EmailService.send_password_reset_code', lambda self, user, code: codes.append(code) or True)
    with app.app_context():
        user = User.query.filter_by(email='owner_b@test.com').one()
        old_token = issue_agent_jwt(user)
    response = client.post(BASE + '/password-reset', json={'email': 'OWNER_B@test.com'})
    assert response.status_code == 200 and len(codes) == 1
    payload = dict(challenge=response.json['challenge'], code=codes[0], password='new-secure-password', confirm_password='new-secure-password')
    wrong = dict(payload, code='bad-code')
    assert client.post(BASE + '/password-reset/complete', json=wrong).status_code == 400
    assert client.post(BASE + '/password-reset/complete', json=payload).status_code == 200
    assert client.post(BASE + '/password-reset/complete', json=payload).status_code == 400
    with app.app_context():
        user = User.query.filter_by(email='owner_b@test.com').one()
        assert user.check_password('new-secure-password')
        assert load_user_from_jwt(old_token)[0] is None
        user.set_password('password123')
        db.session.commit()


def test_unknown_email_and_delivery_failure_have_same_response(app, seed, client, monkeypatch):
    monkeypatch.setattr('services.email_service.EmailService.send_password_reset_code', lambda *args: False)
    known = client.post(BASE + '/password-reset', json={'email': 'owner_a@test.com'})
    unknown = client.post(BASE + '/password-reset', json={'email': 'unknown@example.com'})
    assert known.status_code == unknown.status_code == 200
    assert known.json.keys() == unknown.json.keys()
    assert len(known.json['challenge']) == len(unknown.json['challenge'])
    assert 'code' not in known.json
    payload = dict(challenge=unknown.json['challenge'], code='00000000', password='new-password', confirm_password='new-password')
    for _ in range(5):
        assert client.post(BASE + '/password-reset/complete', json=payload).status_code == 400
    assert client.post(BASE + '/password-reset/complete', json=payload).status_code == 429


def test_expired_and_tampered_challenges(app, seed, monkeypatch):
    with app.app_context():
        user = User.query.filter_by(email='owner_a@test.com').one()
        challenge, code = agent_account.make_reset_challenge(user)
        assert not agent_account.complete_reset(challenge + 'x', code, 'new-password')
        import time
        now = time.time()
        monkeypatch.setattr(time, 'time', lambda: now + 901)
        assert not agent_account.complete_reset(challenge, code, 'new-password')


@pytest.mark.parametrize('path', ['/accounts', '/password-reset', '/password-reset/complete'])
def test_malformed_json_is_rejected(client, path):
    assert client.post(BASE + path, json=['bad']).status_code == 400
    assert client.post(BASE + path, json={'email': {'nested': True}}).status_code == 400


def test_deletion_request_is_authenticated_confirmed_durable_and_idempotent(app, client, monkeypatch):
    from models import AccountDeletionRequest
    notices = []
    monkeypatch.setattr('services.email_service.EmailService.send_contact_form', lambda self, **kw: notices.append(kw) or False)
    registered = client.post(BASE + '/accounts', json=registration('delete-native@example.com'))
    headers = {'Authorization': 'Bearer ' + registered.json['token']}
    url = BASE + '/account/deletion-request'
    assert client.post(url, json={'password': 'a-new-password'}).status_code == 401
    assert client.post(url, headers=headers, json={'password': 'wrong'}).status_code == 403
    with app.app_context():
        assert AccountDeletionRequest.query.count() == 0
    first = client.post(url, headers=headers, json={'password': 'a-new-password'})
    assert first.status_code == 202
    assert client.get(url, headers=headers).json == first.json
    assert client.post(url, headers=headers, json={'password': 'a-new-password'}).json == first.json
    with app.app_context():
        row = AccountDeletionRequest.query.one()
        assert row.completed_at is None and row.notified_at is None
        assert 29 <= (row.due_at - row.requested_at).days <= 30
        user = db.session.get(User, row.user_id)
        assert user and user.email == 'delete-native@example.com'
        assert ContactGroup.query.filter_by(user_id=user.id).count() > 0
    other = client.post(BASE + '/accounts', json=registration('other-native@example.com'))
    assert client.get(url, headers={'Authorization': 'Bearer ' + other.json['token']}).json == {'message': None}
    assert notices and notices[0]['internal_recipient'] == 'chrisnichols17@gmail.com'


@pytest.mark.parametrize('reuse_other_org', [False, True])
def test_deletion_receipt_does_not_follow_reused_user_id(app, seed, client, monkeypatch, reuse_other_org):
    from models import AccountDeletionRequest
    monkeypatch.setattr('services.email_service.EmailService.send_contact_form', lambda *args, **kw: True)
    password = 'p' * 200
    with app.app_context():
        org_a = db.session.get(User, seed['owner_a']).organization_id
        org_b = db.session.get(User, seed['owner_b']).organization_id
        original = User(username='deletion-reuse', email='deletion-reuse@example.com', first_name='Test', last_name='Deletion', organization_id=org_a)
        original.set_password(password)
        db.session.add(original)
        db.session.commit()
        uid, identity = original.id, original.deletion_identity
        token = issue_agent_jwt(original)
    url = BASE + '/account/deletion-request'
    first = client.post(url, headers={'Authorization': 'Bearer ' + token}, json={'password': password})
    assert first.status_code == 202
    with app.app_context():
        db.session.delete(db.session.get(User, uid))
        db.session.commit()
        replacement = User(id=uid, username='deletion-reuse', email='deletion-reuse@example.com', first_name='New', last_name='Account', organization_id=org_b if reuse_other_org else org_a)
        replacement.set_password(password)
        db.session.add(replacement)
        db.session.commit()
        assert replacement.deletion_identity != identity
        token = issue_agent_jwt(replacement)
    headers = {'Authorization': 'Bearer ' + token}
    assert client.get(url, headers=headers).json == {'message': None}
    second = client.post(url, headers=headers, json={'password': password})
    assert second.status_code == 202 and second.json != first.json
    with app.app_context():
        assert AccountDeletionRequest.query.filter_by(user_id=uid).count() == 2
        AccountDeletionRequest.query.filter_by(user_id=uid).delete()
        db.session.delete(db.session.get(User, uid))
        db.session.commit()
