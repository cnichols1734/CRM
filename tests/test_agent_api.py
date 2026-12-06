"""Agent iPhone API: password JWT, CRM resources, portal messages."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from models import (
    ClientPortalAccess,
    DeviceToken,
    PortalMessage,
    SellerAcceptedContract,
    Task,
    Transaction,
    TransactionDocument,
    TransactionParticipant,
    db,
)


def _auth(token):
    return {'Authorization': f'Bearer {token}'}


def _assert_json_not_redirect(resp):
    assert resp.status_code not in (301, 302, 303, 307, 308)
    assert 'Location' not in resp.headers
    assert resp.content_type.startswith('application/json')


def _agent_session(client, *, email=None, username=None, password='password123'):
    body = {'password': password}
    if email is not None:
        body['email'] = email
    if username is not None:
        body['username'] = username
    return client.post(
        '/api/agent/v1/session',
        json=body,
        content_type='application/json',
    )


def _owner_token(client):
    resp = _agent_session(client, email='owner_a@test.com')
    assert resp.status_code == 200
    return resp.get_json()['token']


def _seller_thread(seed, address='400 Agent Api Ln'):
    tx = Transaction(
        organization_id=seed['org_a'],
        created_by_id=seed['owner_a'],
        transaction_type_id=seed['tx_type_a'],
        street_address=address,
        city='Austin',
        state='TX',
        status='active',
    )
    db.session.add(tx)
    db.session.flush()
    seller = TransactionParticipant(
        organization_id=seed['org_a'],
        transaction_id=tx.id,
        contact_id=seed['contact_a'],
        role='seller',
        is_primary=True,
    )
    db.session.add(seller)
    db.session.flush()
    access = ClientPortalAccess(
        organization_id=seed['org_a'],
        transaction_id=tx.id,
        participant_id=seller.id,
        token=ClientPortalAccess.generate_token(),
        invite_code=ClientPortalAccess.generate_invite_code(),
        session_version=1,
        is_active=True,
    )
    db.session.add(access)
    db.session.flush()
    return tx, seller, access


def test_session_email_and_username(app, seed, client):
    by_email = _agent_session(client, email='owner_a@test.com')
    assert by_email.status_code == 200
    body = by_email.get_json()
    assert body['token']
    assert body['token_type'] == 'Bearer'
    assert body['expires_in'] == 30 * 24 * 60 * 60
    assert body['user']['email'] == 'owner_a@test.com'

    by_username = _agent_session(client, username='owner_a')
    assert by_username.status_code == 200
    assert by_username.get_json()['token']


def test_session_bad_creds_401(app, seed, client):
    resp = _agent_session(client, email='owner_a@test.com', password='nope')
    assert resp.status_code == 401
    assert 'token' not in (resp.get_json() or {})


def test_cookie_is_not_enough(app, seed, owner_a_client):
    resp = owner_a_client.get('/api/agent/v1/me')
    assert resp.status_code == 401
    assert resp.content_type.startswith('application/json')


def test_rejects_client_portal_jwt(app, seed, client):
    from services.client_portal_auth import issue_client_jwt

    with app.app_context():
        tx, seller, access = _seller_thread(seed, '401 Client Jwt Ln')
        db.session.commit()
        client_token = issue_client_jwt(access)

    resp = client.get('/api/agent/v1/me', headers=_auth(client_token))
    assert resp.status_code == 401


def test_me_and_dashboard_shape(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    me = client.get('/api/agent/v1/me', headers=headers)
    assert me.status_code == 200
    payload = me.get_json()
    assert set(payload.keys()) == {'user', 'org', 'features'}
    assert payload['user']['username'] == 'owner_a'
    assert payload['org']['name'] == 'Test Realty A'
    assert 'TRANSACTIONS' in payload['features']

    dash = client.get('/api/agent/v1/dashboard', headers=headers)
    assert dash.status_code == 200
    body = dash.get_json()
    assert set(body.keys()) == {
        'user', 'kpis', 'today_tasks', 'pipeline_by_status',
        'group_stats', 'features',
    }
    assert 'total_contacts' in body['kpis']
    assert isinstance(body['today_tasks'], list)
    assert isinstance(body['pipeline_by_status'], list)
    assert isinstance(body['group_stats'], list)


def test_session_revoke_bumps_sv(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)
    assert client.get('/api/agent/v1/me', headers=headers).status_code == 200
    left = client.delete('/api/agent/v1/session', headers=headers)
    assert left.status_code == 200
    assert client.get('/api/agent/v1/me', headers=headers).status_code == 401
    again = _owner_token(client)
    assert client.get('/api/agent/v1/me', headers=_auth(again)).status_code == 200


def test_contacts_crud_and_force_delete(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    missing = client.post(
        '/api/agent/v1/contacts',
        headers=headers,
        json={'first_name': 'Only'},
    )
    assert missing.status_code == 400

    created = client.post(
        '/api/agent/v1/contacts',
        headers=headers,
        json={
            'first_name': 'Pat',
            'last_name': 'Nguyen',
            'email': 'pat-agent-api@test.com',
            'group_ids': [seed['group_a1']],
        },
    )
    assert created.status_code == 201
    contact_id = created.get_json()['contact']['id']

    listed = client.get(
        '/api/agent/v1/contacts?q=Nguyen',
        headers=headers,
    )
    assert listed.status_code == 200
    names = [c['last_name'] for c in listed.get_json()['contacts']]
    assert 'Nguyen' in names

    patched = client.patch(
        f'/api/agent/v1/contacts/{contact_id}',
        headers=headers,
        json={'phone': '5550001111'},
    )
    assert patched.status_code == 200
    assert patched.get_json()['contact']['phone'] == '5550001111'

    with app.app_context():
        db.session.add(Task(
            organization_id=seed['org_a'],
            contact_id=contact_id,
            assigned_to_id=seed['owner_a'],
            created_by_id=seed['owner_a'],
            type_id=seed['task_type_a'],
            subtype_id=seed['subtype_a'],
            subject='Keep this contact',
            priority='low',
            status='pending',
            due_date=datetime.utcnow() + timedelta(days=2),
        ))
        db.session.commit()

    blocked = client.delete(
        f'/api/agent/v1/contacts/{contact_id}',
        headers=headers,
    )
    assert blocked.status_code == 400
    assert blocked.get_json()['has_associated_data'] is True

    forced = client.delete(
        f'/api/agent/v1/contacts/{contact_id}?force=true',
        headers=headers,
    )
    assert forced.status_code == 200
    gone = client.get(f'/api/agent/v1/contacts/{contact_id}', headers=headers)
    assert gone.status_code == 404


def test_transactions_flag_403_json(app, seed, client):
    token = _agent_session(client, email='owner_b@test.com').get_json()['token']
    resp = client.get('/api/agent/v1/transactions', headers=_auth(token))
    assert resp.status_code == 403
    assert resp.content_type.startswith('application/json')
    assert resp.get_json()['code'] == 'transactions_required'
    assert resp.get_json().get('error')


def test_contact_groups_catalog(app, seed, client):
    token = _owner_token(client)
    resp = client.get('/api/agent/v1/contact-groups', headers=_auth(token))
    assert resp.status_code == 200
    names = [row['name'] for row in resp.get_json()['groups']]
    assert names


def test_dates_without_contract_write_portal_fields(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    with app.app_context():
        tx, _seller, _access = _seller_thread(seed, '408 No Contract Dates Ln')
        db.session.commit()
        tx_id = tx.id

    updated = client.patch(
        f'/api/agent/v1/transactions/{tx_id}/dates',
        headers=headers,
        json={
            'go_live_date': '2026-03-15',
            'expected_close_date': '2026-06-01',
            'effective_date': '2026-04-02',
            'closing_date': '2026-05-20',
        },
    )
    assert updated.status_code == 200
    dates = updated.get_json()['dates']
    assert dates['go_live_date'] == '2026-03-15'
    assert dates['expected_close_date'] == '2026-06-01'
    assert dates['effective_date'] == '2026-04-02'
    assert dates['closing_date'] == '2026-05-20'

    from tests.test_client_portal_api import _auth_headers, _open_session

    with app.app_context():
        access = ClientPortalAccess.query.filter_by(transaction_id=tx_id).first()
        invite = access.invite_code

    client_token = _open_session(client, invite).get_json()['token']
    deal = client.get(
        '/api/client/v1/deal',
        headers=_auth_headers(client_token),
    )
    assert deal.status_code == 200
    stages = {row['key']: row for row in deal.get_json()['stages']}
    assert stages['active']['date']
    assert stages['under_contract']['date']
    assert stages['closing']['date']


def test_dates_allowlist(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    with app.app_context():
        tx, seller, _access = _seller_thread(seed, '402 Dates Ln')
        contract = SellerAcceptedContract(
            organization_id=seed['org_a'],
            transaction_id=tx.id,
            created_by_id=seed['owner_a'],
            position='primary',
            status='active',
            accepted_price=350000,
            effective_date=date(2026, 4, 1),
            closing_date=date(2026, 5, 15),
        )
        db.session.add(contract)
        db.session.commit()
        tx_id = tx.id

    rejected = client.patch(
        f'/api/agent/v1/transactions/{tx_id}/dates',
        headers=headers,
        json={'option_period_days': 10, 'expected_close_date': '2026-06-01'},
    )
    assert rejected.status_code == 400

    updated = client.patch(
        f'/api/agent/v1/transactions/{tx_id}/dates',
        headers=headers,
        json={
            'expected_close_date': '2026-06-01',
            'actual_close_date': '2026-06-02',
            'go_live_date': '2026-03-15',
            'effective_date': '2026-04-02',
            'closing_date': '2026-05-20',
        },
    )
    assert updated.status_code == 200
    dates = updated.get_json()['dates']
    assert dates['expected_close_date'] == '2026-06-01'
    assert dates['go_live_date'] == '2026-03-15'
    assert dates['effective_date'] == '2026-04-02'
    assert dates['closing_date'] == '2026-05-20'
    assert dates['actual_close_date'] == '2026-06-02'


def test_conversations_only_include_active_threads(app, seed, client):
    token = _owner_token(client)
    with app.app_context():
        tx, seller, _access = _seller_thread(seed, '403 Empty Thread Ln')
        db.session.commit()
        participant_id = seller.id
        transaction_id = tx.id
        assert PortalMessage.query.filter_by(participant_id=participant_id).count() == 0

    listed = client.get('/api/agent/v1/conversations', headers=_auth(token))
    assert listed.status_code == 200
    rows = listed.get_json()['conversations']
    ids = [row['participant_id'] for row in rows]
    assert participant_id not in ids
    with app.app_context():
        db.session.add(PortalMessage(organization_id=seed['org_a'], transaction_id=transaction_id,
            participant_id=participant_id, sender='client', kind='message', body='Hello'))
        db.session.commit()
    active = client.get('/api/agent/v1/conversations', headers=_auth(token)).json['conversations']
    assert next(row for row in active if row['participant_id'] == participant_id)['last_preview'] == 'Hello'


def test_agent_message_visible_on_client_list(app, seed, client):
    from tests.test_client_portal_api import _auth_headers, _open_session

    with app.app_context():
        tx, seller, access = _seller_thread(seed, '404 Cross Talk Ln')
        db.session.commit()
        participant_id = seller.id
        invite = access.invite_code

    agent_token = _owner_token(client)
    posted = client.post(
        f'/api/agent/v1/conversations/{participant_id}/messages',
        headers=_auth(agent_token),
        json={'body': 'Inspection is booked for Thursday.'},
    )
    assert posted.status_code == 201
    assert posted.get_json()['message']['sender'] == 'agent'
    assert posted.get_json()['message']['kind'] == 'message'

    client_token = _open_session(client, invite).get_json()['token']
    listed = client.get(
        '/api/client/v1/messages',
        headers=_auth_headers(client_token),
    )
    assert listed.status_code == 200
    bodies = [m['body'] for m in listed.get_json()['messages']]
    assert 'Inspection is booked for Thursday.' in bodies
    kinds = [m['kind'] for m in listed.get_json()['messages']]
    assert 'message' in kinds


def test_devices_register(app, seed, client):
    token = _owner_token(client)
    resp = client.post(
        '/api/agent/v1/devices',
        headers=_auth(token),
        json={'token': 'apns-agent-token-1', 'platform': 'ios'},
    )
    assert resp.status_code == 201
    assert resp.get_json()['ok'] is True
    with app.app_context():
        row = DeviceToken.query.filter_by(token='apns-agent-token-1').first()
        assert row is not None
        assert row.audience == DeviceToken.AUDIENCE_AGENT
        assert row.user_id == seed['owner_a']


def test_apns_noop_when_env_missing(app, seed, client, monkeypatch):
    from jobs.apns_push import apns_configured, send_portal_push
    from services.device_push import enqueue_portal_push

    for key in ('APNS_KEY_ID', 'APNS_TEAM_ID', 'APNS_KEY', 'APNS_BUNDLE_ID'):
        monkeypatch.delenv(key, raising=False)

    assert apns_configured() is False
    result = send_portal_push(message_id=1, org_id=seed['org_a'])
    assert result['reason'] == 'apns_unconfigured'

    token = _owner_token(client)
    with app.app_context():
        tx, seller, _access = _seller_thread(seed, '405 Push Ln')
        db.session.commit()
        participant_id = seller.id

    posted = client.post(
        f'/api/agent/v1/conversations/{participant_id}/messages',
        headers=_auth(token),
        json={'body': 'See you at the house.'},
    )
    assert posted.status_code == 201
    with app.app_context():
        msg = PortalMessage.query.filter_by(
            participant_id=participant_id, sender='agent',
        ).order_by(PortalMessage.id.desc()).first()
        skipped = enqueue_portal_push(msg)
        assert skipped['reason'] == 'apns_unconfigured'


def test_transaction_routes_round_trip(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    created = client.post(
        '/api/agent/v1/transactions',
        headers=headers,
        json={
            'transaction_type_id': seed['tx_type_a'],
            'street_address': '406 Round Trip Ln',
            'city': 'Austin',
            'state': 'TX',
            'contact_ids': [seed['contact_a']],
        },
    )
    assert created.status_code == 201
    tx_id = created.get_json()['transaction']['id']

    listed = client.get('/api/agent/v1/transactions', headers=headers)
    assert listed.status_code == 200
    listed_row = next(
        row for row in listed.get_json()['transactions'] if row['id'] == tx_id
    )
    assert listed_row['participants']
    assert listed_row['stages']
    assert listed_row['headline_statement']

    detail = client.get(f'/api/agent/v1/transactions/{tx_id}', headers=headers)
    assert detail.status_code == 200
    body = detail.get_json()['transaction']
    assert body['participants']
    assert body['stages']
    assert 'documents' in body
    assert 'milestones' in body

    patched = client.patch(
        f'/api/agent/v1/transactions/{tx_id}',
        headers=headers,
        json={'city': 'Dallas'},
    )
    assert patched.status_code == 200
    assert patched.get_json()['transaction']['city'] == 'Dallas'

    status = client.post(
        f'/api/agent/v1/transactions/{tx_id}/status',
        headers=headers,
        json={'status': 'under_contract'},
    )
    assert status.status_code == 200
    assert status.get_json()['status'] == 'under_contract'

    added = client.post(
        f'/api/agent/v1/transactions/{tx_id}/participants',
        headers=headers,
        json={'role': 'co_seller', 'name': 'Riley CoSeller'},
    )
    assert added.status_code == 201
    parts = client.get(
        f'/api/agent/v1/transactions/{tx_id}/participants',
        headers=headers,
    )
    names = [p['name'] for p in parts.get_json()['participants']]
    assert 'Riley CoSeller' in names

    with app.app_context():
        db.session.add(SellerAcceptedContract(
            organization_id=seed['org_a'],
            transaction_id=tx_id,
            created_by_id=seed['owner_a'],
            position='primary',
            status='active',
        ))
        db.session.commit()

    milestone = client.post(
        f'/api/agent/v1/transactions/{tx_id}/milestones',
        headers=headers,
        json={'title': 'Option period', 'status': 'not_started'},
    )
    assert milestone.status_code == 201
    mid = milestone.get_json()['milestone']['id']
    updated = client.patch(
        f'/api/agent/v1/transactions/{tx_id}/milestones/{mid}',
        headers=headers,
        json={'status': 'completed'},
    )
    assert updated.status_code == 200
    assert updated.get_json()['milestone']['status'] == 'completed'

    docs = client.get(
        f'/api/agent/v1/transactions/{tx_id}/documents',
        headers=headers,
    )
    assert docs.status_code == 200
    assert 'documents' in docs.get_json()

    deleted = client.delete(
        f'/api/agent/v1/transactions/{tx_id}',
        headers=headers,
    )
    assert deleted.status_code == 200
    missing = client.get(
        f'/api/agent/v1/transactions/{tx_id}',
        headers=headers,
    )
    assert missing.status_code == 404


def test_contacts_list_is_mine_for_owner(app, seed, client):
    token = _owner_token(client)
    listed = client.get('/api/agent/v1/contacts', headers=_auth(token))
    assert listed.status_code == 200
    emails = [c['email'] for c in listed.get_json()['contacts']]
    assert 'jane@test.com' in emails
    assert 'john@test.com' not in emails


def test_jwt_user_not_cookie_user(app, seed, owner_a_client):
    agent_token = _agent_session(owner_a_client, email='agent_a@test.com').get_json()['token']
    listed = owner_a_client.get(
        '/api/agent/v1/contacts',
        headers=_auth(agent_token),
    )
    assert listed.status_code == 200
    emails = [c['email'] for c in listed.get_json()['contacts']]
    assert 'john@test.com' in emails
    assert 'jane@test.com' not in emails


def _document_with_file(seed, tx, path='transactions/406/listing.pdf'):
    doc = TransactionDocument(
        organization_id=seed['org_a'],
        transaction_id=tx.id,
        template_slug='listing-agreement',
        template_name='Listing Agreement',
        status='signed',
        document_source='external',
        signed_file_path=path,
        signed_original_filename='listing.pdf',
    )
    db.session.add(doc)
    db.session.flush()
    return doc


def test_document_file_returns_json_signed_url(app, seed, client, monkeypatch):
    monkeypatch.setattr(
        'services.supabase_storage.get_transaction_document_url',
        lambda path, expires_in=3600: f'https://signed.example/{path}?exp={expires_in}',
    )
    token = _owner_token(client)
    headers = _auth(token)

    with app.app_context():
        tx, _seller, _access = _seller_thread(seed, '410 File Json Ln')
        doc = _document_with_file(seed, tx, 'transactions/410/listing.pdf')
        db.session.commit()
        tx_id = tx.id
        doc_id = doc.id

    listed = client.get(
        f'/api/agent/v1/transactions/{tx_id}/documents',
        headers=headers,
    )
    assert listed.status_code == 200
    row = next(item for item in listed.get_json()['documents'] if item['id'] == doc_id)
    assert row['has_file'] is True
    assert 'url' not in row

    cookie_only = client.get(
        f'/api/agent/v1/transactions/{tx_id}/documents/{doc_id}/file',
    )
    assert cookie_only.status_code == 401
    _assert_json_not_redirect(cookie_only)

    resp = client.get(
        f'/api/agent/v1/transactions/{tx_id}/documents/{doc_id}/file',
        headers={**headers, 'Accept': 'application/pdf'},
    )
    assert resp.status_code == 200
    _assert_json_not_redirect(resp)
    body = resp.get_json()
    assert set(body.keys()) == {'url'}
    assert body['url'].startswith('https://signed.example/transactions/410/listing.pdf')

    with app.app_context():
        tx = db.session.get(Transaction, tx_id)
        bare = _document_with_file(seed, tx, path=None)
        db.session.commit()
        bare_id = bare.id

    missing = client.get(
        f'/api/agent/v1/transactions/{tx_id}/documents/{bare_id}/file',
        headers=headers,
    )
    assert missing.status_code == 404
    _assert_json_not_redirect(missing)
    assert 'url' not in (missing.get_json() or {})


@pytest.mark.parametrize('status', ['sent', 'partially_signed', 'signed'])
def test_agent_file_uses_delivered_artifact_after_archiving_failure(app, seed, client, monkeypatch, status):
    from services.documents.docuseal_client import DocuSealClient
    from services.documents.exceptions import DocuSealAPIError

    token = _owner_token(client)
    with app.app_context():
        tx, _, _ = _seller_thread(seed, f'Synthetic archive {status}')
        doc = _document_with_file(seed, tx)
        doc.status = status
        doc.signed_file_path = None
        doc.source_file_path = 'synthetic/before-signing.pdf'
        doc.docuseal_submission_id = '1234'
        db.session.commit()
        base = f'/api/agent/v1/transactions/{tx.id}/documents'
        doc_id = doc.id
    path = f'{base}/{doc_id}/file'
    archived_calls = []
    monkeypatch.setattr('services.supabase_storage.get_transaction_document_url',
                        lambda *a, **k: archived_calls.append(a) or 'https://storage.example.test/original.pdf')

    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: False)

    def files(entries):
        monkeypatch.setattr(DocuSealClient, 'get_submission_documents', lambda submission_id: entries)

    unrelated = {'name': 'Other attachment', 'url': 'https://docuseal.example.test/other.pdf'}
    correct = {'name': 'listing.PDF', 'url': 'https://docuseal.example.test/issued-listing.pdf'}
    files({'documents': [unrelated, correct]})
    rows = client.get(base, headers=_auth(token)).json['documents']
    assert next(r for r in rows if r['id'] == doc_id)['has_file']
    assert client.get(path, headers=_auth(token)).json == {'url': correct['url']}

    for unavailable in ([], [unrelated, unrelated], [correct, correct], [{'name': 'listing', 'url': '/relative.pdf'}]):
        files(unavailable)
        response = client.get(path, headers=_auth(token))
        assert response.status_code == 404
        assert 'issued PDF' in response.json['error'] and 'url' not in response.json

    assert not archived_calls
    with app.app_context():
        record = db.session.get(TransactionDocument, doc_id)
        record.signed_file_path = 'synthetic/archived-final.pdf'
        db.session.commit()
    monkeypatch.setattr('services.supabase_storage.get_transaction_document_url',
                        lambda path, **kwargs: archived_calls.append(path))
    files([correct])
    assert client.get(path, headers=_auth(token)).json == {'url': correct['url']}
    assert archived_calls == ['synthetic/archived-final.pdf']

    def offline(submission):
        raise DocuSealAPIError('Provider offline', status_code=503)
    monkeypatch.setattr(DocuSealClient, 'get_submission_documents', offline)
    response = client.get(path, headers=_auth(token))
    assert response.status_code == 502
    assert 'issued PDF' in response.json['error'] and 'url' not in response.json
    assert all(c == 'synthetic/archived-final.pdf' for c in archived_calls)


def test_document_file_rejects_client_jwt_and_other_org(app, seed, client, monkeypatch):
    from services.client_portal_auth import issue_client_jwt

    monkeypatch.setattr(
        'services.supabase_storage.get_transaction_document_url',
        lambda path, expires_in=3600: f'https://signed.example/{path}',
    )

    with app.app_context():
        tx, _seller, access = _seller_thread(seed, '411 File Auth Ln')
        doc = _document_with_file(seed, tx, 'transactions/411/listing.pdf')
        db.session.commit()
        tx_id = tx.id
        doc_id = doc.id
        client_token = issue_client_jwt(access)

    file_url = f'/api/agent/v1/transactions/{tx_id}/documents/{doc_id}/file'
    rejected = client.get(file_url, headers=_auth(client_token))
    assert rejected.status_code == 401
    assert rejected.content_type.startswith('application/json')

    other = client.get(
        f'/api/agent/v1/transactions/{seed["tx_b"]}/documents/{doc_id}/file',
        headers=_auth(_owner_token(client)),
    )
    assert other.status_code == 404
    _assert_json_not_redirect(other)

    free = _agent_session(client, email='owner_b@test.com').get_json()['token']
    gated = client.get(file_url, headers=_auth(free))
    assert gated.status_code == 403
    assert gated.get_json() == {
        'code': 'transactions_required',
        'error': 'Transactions are not on this plan.',
    }


def test_status_persist_reload_and_guards(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    with app.app_context():
        tx, _seller, _access = _seller_thread(seed, '412 Status Persist Ln')
        db.session.commit()
        tx_id = tx.id

    posted = client.post(
        f'/api/agent/v1/transactions/{tx_id}/status',
        headers=headers,
        json={'status': 'under_contract'},
    )
    assert posted.status_code == 200
    assert posted.content_type.startswith('application/json')
    assert posted.get_json() == {'ok': True, 'status': 'under_contract'}

    reloaded = client.get(f'/api/agent/v1/transactions/{tx_id}', headers=headers)
    assert reloaded.status_code == 200
    assert reloaded.get_json()['transaction']['status'] == 'under_contract'

    with app.app_context():
        assert db.session.get(Transaction, tx_id).status == 'under_contract'

    refused = client.patch(
        f'/api/agent/v1/transactions/{tx_id}',
        headers=headers,
        json={
            'city': 'Dallas',
            'status': 'cancelled',
            'transaction_type': 'buyer',
        },
    )
    assert refused.status_code == 400
    assert refused.content_type.startswith('application/json')
    assert refused.get_json()['error']

    after_refuse = client.get(f'/api/agent/v1/transactions/{tx_id}', headers=headers)
    assert after_refuse.get_json()['transaction']['status'] == 'under_contract'
    assert after_refuse.get_json()['transaction']['transaction_type'] == 'seller'
    assert after_refuse.get_json()['transaction']['city'] == 'Austin'

    address_only = client.patch(
        f'/api/agent/v1/transactions/{tx_id}',
        headers=headers,
        json={'city': 'Dallas'},
    )
    assert address_only.status_code == 200
    assert address_only.get_json()['transaction']['city'] == 'Dallas'
    assert address_only.get_json()['transaction']['status'] == 'under_contract'

    bad = client.post(
        f'/api/agent/v1/transactions/{tx_id}/status',
        headers=headers,
        json={'status': 'not_a_real_status'},
    )
    assert bad.status_code == 400
    assert bad.content_type.startswith('application/json')
    assert bad.get_json()['error']
    assert client.get(
        f'/api/agent/v1/transactions/{tx_id}', headers=headers,
    ).get_json()['transaction']['status'] == 'under_contract'

    cookie_only = client.post(
        f'/api/agent/v1/transactions/{tx_id}/status',
        json={'status': 'active'},
    )
    assert cookie_only.status_code == 401
    assert cookie_only.content_type.startswith('application/json')

    free = _agent_session(client, email='owner_b@test.com').get_json()['token']
    gated = client.post(
        f'/api/agent/v1/transactions/{tx_id}/status',
        headers=_auth(free),
        json={'status': 'active'},
    )
    assert gated.status_code == 403
    assert gated.get_json() == {
        'code': 'transactions_required',
        'error': 'Transactions are not on this plan.',
    }


def test_transaction_types_list(app, seed, client):
    token = _owner_token(client)
    resp = client.get('/api/agent/v1/transaction-types', headers=_auth(token))
    assert resp.status_code == 200
    rows = resp.get_json()['transaction_types']
    by_name = {row['name']: row for row in rows}
    assert 'seller' in by_name
    assert 'buyer' in by_name
    assert by_name['seller']['id'] == seed['tx_type_a']
    assert by_name['buyer']['id'] == seed['tx_type_a2']
    assert by_name['seller']['display_name']
    assert by_name['buyer']['display_name']

    free = _agent_session(client, email='owner_b@test.com').get_json()['token']
    gated = client.get('/api/agent/v1/transaction-types', headers=_auth(free))
    assert gated.status_code == 403
    assert gated.get_json()['code'] == 'transactions_required'


def test_contact_serialize_includes_client_fields(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    created = client.post(
        '/api/agent/v1/contacts',
        headers=headers,
        json={
            'first_name': 'Dana',
            'last_name': 'ClientFields',
            'move_timeline': '30-60 days',
            'motivation': 'Job relocation',
            'financial_status': 'Pre-approved',
            'additional_notes': 'Prefers texts',
            'group_ids': [seed['group_a1']],
        },
    )
    assert created.status_code == 201
    contact = created.get_json()['contact']
    assert contact['move_timeline'] == '30-60 days'
    assert contact['motivation'] == 'Job relocation'
    assert contact['financial_status'] == 'Pre-approved'
    assert contact['additional_notes'] == 'Prefers texts'
    assert contact['last_email_date'] is None
    assert contact['last_text_date'] is None
    assert contact['last_phone_call_date'] is None
    assert contact['last_contact_date'] is None

    patched = client.patch(
        f'/api/agent/v1/contacts/{contact["id"]}',
        headers=headers,
        json={
            'move_timeline': 'This month',
            'motivation': 'School district',
            'financial_status': 'Cash',
            'additional_notes': 'Call after 6',
        },
    )
    assert patched.status_code == 200
    body = patched.get_json()['contact']
    assert body['move_timeline'] == 'This month'
    assert body['motivation'] == 'School district'
    assert body['financial_status'] == 'Cash'
    assert body['additional_notes'] == 'Call after 6'


def test_dates_recompute_does_not_500(app, seed, client):
    token = _owner_token(client)
    headers = _auth(token)

    with app.app_context():
        tx, _seller, _access = _seller_thread(seed, '420 Recompute Dates Ln')
        db.session.commit()
        tx_id = tx.id

    updated = client.patch(
        f'/api/agent/v1/transactions/{tx_id}/dates',
        headers=headers,
        json={'closing_date': '2026-07-15'},
    )
    assert updated.status_code == 200
    body = updated.get_json()
    assert body['ok'] is True
    assert body['dates']['closing_date'] == '2026-07-15'
    assert body['transaction']['id'] == tx_id
    assert 'milestones' in body['transaction']
    assert 'documents' in body['transaction']



def test_deal_message_retry_returns_original_without_duplicate_delivery(app, seed, client, monkeypatch):
    from uuid import uuid4
    from tests.test_client_portal_api import _open_session
    from routes import agent_api, portal
    from services import device_push
    deliveries = []
    monkeypatch.setattr(agent_api, 'enqueue_portal_push', lambda msg: deliveries.append(msg.id))
    monkeypatch.setattr(device_push, 'enqueue_portal_push', lambda msg: deliveries.append(msg.id))
    monkeypatch.setattr(portal, '_notify_agent_of_message', lambda *args: None)
    with app.app_context():
        tx, seller, access = _seller_thread(seed)
        db.session.commit()
        participant_id, code = seller.id, access.invite_code
    routes = [
        (f'/api/agent/v1/conversations/{participant_id}/messages', _auth(_owner_token(client))),
        ('/api/client/v1/messages', _auth(_open_session(client, code).json['token'])),
    ]
    for route, headers in routes:
        body = {'body': 'This message should appear once.', 'request_id': str(uuid4())}
        first = client.post(route, headers=headers, json=body)
        assert first.status_code == 201
        identifier = first.json['message']['id']
        assert first.json['message']['request_id'] == body['request_id']
        client.post(route, headers=headers, json={'body': 'A later message'})
        retry = client.post(route, headers=headers, json=body)
        assert retry.status_code == 200
        assert retry.json['message']['id'] == identifier
        assert deliveries.count(identifier) == 1
        assert client.post(route, headers=headers, json={**body, 'body': 'Different'}).status_code == 409
        with app.app_context():
            assert PortalMessage.query.filter_by(participant_id=participant_id, request_id=body['request_id']).count() == 1


def test_history_preview_preserves_unread_until_open(app, seed, client):
    token = _owner_token(client)
    with app.app_context():
        tx, seller, _access = _seller_thread(seed, '412 Preview Lane')
        db.session.flush()
        message = PortalMessage(organization_id=seed['org_a'], transaction_id=tx.id,
            participant_id=seller.id, sender='client', kind='message', body='Ready for the showing')
        db.session.add(message)
        for index in range(55):
            db.session.add(PortalMessage(organization_id=seed['org_a'], transaction_id=tx.id,
                participant_id=seller.id, sender='client', kind='message', body=f'History {index}'))
        db.session.commit()
        participant_id, message_id = seller.id, message.id
    route = f'/api/agent/v1/conversations/{participant_id}/messages'
    preview = client.get(route + '/preview', headers=_auth(token))
    assert preview.status_code == 200
    assert len(preview.json['messages']) == 56
    assert 'Ready for the showing' in [row['body'] for row in preview.json['messages']]
    assert preview.headers['Cache-Control'] == 'private, no-store'
    with app.app_context():
        assert db.session.get(PortalMessage, message_id).read_by_agent_at is None
    assert client.get(route + '/preview').status_code == 401
    other = _agent_session(client, email='owner_b@test.com')
    assert other.status_code == 200
    assert client.get(route + '/preview', headers=_auth(other.json['token'])).status_code == 403
    from models import Organization
    with app.app_context():
        original_tier = db.session.get(Organization, seed['org_b']).subscription_tier
    try:
        with app.app_context():
            db.session.get(Organization, seed['org_b']).subscription_tier = db.session.get(Organization, seed['org_a']).subscription_tier
            db.session.commit()
        assert client.get(route + '/preview', headers=_auth(other.json['token'])).status_code == 404
    finally:
        with app.app_context():
            db.session.rollback()
            db.session.get(Organization, seed['org_b']).subscription_tier = original_tier
            db.session.commit()
    opened = client.get(route + '?full_history=1', headers=_auth(token))
    assert opened.status_code == 200
    assert opened.json['messages'] == preview.json['messages']
    with app.app_context():
        assert db.session.get(PortalMessage, message_id).read_by_agent_at is not None
