"""
Integration tests for organization routes.

Covers: settings, members, invites, deletion, upgrade, and usage.
"""
import re
from io import BytesIO

import pytest
from PIL import Image, PngImagePlugin
from models import Organization, OrganizationInvite, User, db


class TestOrgSettings:
    """Organization settings."""

    @pytest.mark.parametrize('tier', ['free', 'pro', 'enterprise'])
    def test_settings_and_web_navigation_hide_messages(self, owner_a_client, seed, app, tier):
        with app.app_context():
            org = db.session.get(Organization, seed['org_a'])
            original_tier = org.subscription_tier
            org.subscription_tier = tier
            db.session.commit()
        try:
            resp = owner_a_client.get('/org/settings')
            assert resp.status_code == 200
            html = resp.get_data(as_text=True)
            assert 'Organization information' in html
            assert 'href="/contacts"' in html
            assert 'href="/messages"' not in html
            if tier != 'free':
                assert 'Brokerage app link' in html
        finally:
            with app.app_context():
                db.session.get(Organization, seed['org_a']).subscription_tier = original_tier
                db.session.commit()

    def test_settings_page_loads_admin(self, admin_a_client, seed):
        resp = admin_a_client.get('/org/settings')
        assert resp.status_code == 200

    def test_settings_agent_denied(self, agent_a_client, seed):
        resp = agent_a_client.get('/org/settings')
        assert resp.status_code in (302, 403)

    @pytest.mark.parametrize('actor, allowed', [('owner_a', True), ('admin_a', False), ('agent_a', False)])
    def test_only_owner_can_save_settings(self, request, app, seed, actor, allowed):
        client = request.getfixturevalue(f'{actor}_client')
        with app.app_context():
            org = db.session.get(Organization, seed['org_a'])
            original_name, original_accent = org.name, org.brand_accent
        try:
            response = client.post('/org/settings/update', data={'name': 'Revised Realty'})
            assert response.status_code == (302 if allowed else 403)
            if allowed:
                assert response.location.endswith('/org/settings')
            with app.app_context():
                assert db.session.get(Organization, seed['org_a']).name == ('Revised Realty' if allowed else original_name)
        finally:
            with app.app_context():
                org = db.session.get(Organization, seed['org_a'])
                org.name, org.brand_accent = original_name, original_accent
                db.session.commit()


    def test_logo_shared_by_web_and_native_only_inside_its_brokerage(
        self, app, seed, client, admin_a_client, owner_a_client, agent_a_client, owner_b_client, tmp_path, monkeypatch,
    ):
        monkeypatch.setenv('MARKETING_ASSETS_DIR', str(tmp_path))
        path = '/api/agent/v1/organization/logo'

        def session(username):
            data = client.post('/api/agent/v1/session', json={
                'username': username, 'password': 'password123',
            }).json
            return {'Authorization': f"Bearer {data['token']}"}, data

        member, member_session = session('agent_a')
        admin, admin_session = session('admin_a')
        other, _ = session('owner_b')
        assert member_session['user']['can_manage_branding'] is False
        assert admin_session['user']['can_manage_branding'] is True
        assert admin_a_client.post(path).status_code == 401
        assert client.post(path, headers=member).status_code == 403
        assert client.delete(path, headers=member).status_code == 403

        png = BytesIO()
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text('Description', 'Fixture metadata')
        Image.new('RGBA', (1200, 400), (0, 0, 0, 0)).save(png, format='PNG', pnginfo=metadata)
        free_dashboard = owner_b_client.get('/dashboard').get_data(as_text=True)
        assert 'Add brokerage logo' in free_dashboard and '/org/settings#brokerage-logo' in free_dashboard
        form = admin_a_client.get('/org/settings').get_data(as_text=True)
        assert 'type="file"' in form
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', form).group(1)
        other_logo = client.get('/api/agent/v1/me', headers=other).json['org']['logo_url']
        try:
            response = admin_a_client.post('/org/settings/logo', data={
                'action': 'upload', 'csrf_token': csrf, 'organization_id': str(seed['org_b']),
                'file': (BytesIO(png.getvalue()), 'brokerage.png'),
            }, follow_redirects=True)
            assert 'Brokerage logo updated.' in response.get_data(as_text=True)
            logo = client.get('/api/agent/v1/me', headers=member).json['org']['logo_url']
            assert logo in response.get_data(as_text=True)
            assert f"/org/{seed['org_a']}/" in logo
            stored = next(tmp_path.rglob('*.png'))
            with Image.open(stored) as image:
                assert image.size == (1024, 341)
                assert image.getpixel((0, 0))[-1] == 0
                assert 'Description' not in image.info
            member_dashboard = agent_a_client.get('/dashboard').get_data(as_text=True)
            assert member_dashboard.count(f'class="crm-workspace-brand__logo" src="{logo}"') == 2
            assert '/org/settings#brokerage-logo' not in member_dashboard
            assert logo not in owner_b_client.get('/dashboard').get_data(as_text=True)
            assert logo not in client.get('/login').get_data(as_text=True)
            assert logo not in owner_b_client.get('/org/settings').get_data(as_text=True)
            assert client.get('/api/agent/v1/me', headers=other).json['org']['logo_url'] == other_logo

            assert admin_a_client.post('/org/settings/logo', data={'action': 'remove'}).status_code == 400
            invalid = client.post(path, headers=admin, data={'file': (BytesIO(b'unreadable'), 'logo.png')})
            assert invalid.status_code == 400
            assert client.get('/api/agent/v1/me', headers=member).json['org']['logo_url'] == logo

            saved = client.post(path, headers=admin, data={'file': (BytesIO(png.getvalue()), 'new.png')})
            assert saved.status_code == 200
            replaced = saved.json['logo_url']
            assert replaced != logo and replaced in admin_a_client.get('/org/settings').get_data(as_text=True)
            # Saving general settings from an earlier page must preserve the newer logo.
            owner_a_client.post('/org/settings/update', data={'name': 'Test Realty A'})
            assert client.get('/api/agent/v1/me', headers=member).json['org']['logo_url'] == replaced
            assert client.delete(path, headers=admin).json == {'logo_url': None}
            assert client.get('/api/agent/v1/me', headers=member).json['org']['logo_url'] is None
        finally:
            with app.app_context():
                db.session.get(Organization, seed['org_a']).logo_url = admin_session['org']['logo_url']
                db.session.commit()


class TestOrgMembers:
    """Member management."""

    def test_members_page_loads(self, owner_a_client, seed):
        resp = owner_a_client.get('/org/members')
        assert resp.status_code == 200

    def test_members_agent_denied(self, agent_a_client, seed):
        resp = agent_a_client.get('/org/members')
        assert resp.status_code in (302, 403)

    def test_update_member_role(self, owner_a_client, seed, app):
        with app.app_context():
            original = db.session.get(User, seed['agent_a']).org_role
        try:
            response = owner_a_client.post(f'/org/members/{seed["agent_a"]}/update-role', data={'role': 'admin'})
            assert response.status_code == 200
            assert response.json == {'success': True, 'new_role': 'admin'}
            with app.app_context():
                assert db.session.get(User, seed['agent_a']).org_role == 'admin'
        finally:
            with app.app_context():
                db.session.get(User, seed['agent_a']).org_role = original
                db.session.commit()

    def test_update_member_role_agent_denied(self, agent_a_client, seed, app):
        response = agent_a_client.post(f'/org/members/{seed["owner_a"]}/update-role', data={'role': 'agent'})
        assert response.status_code == 403
        with app.app_context():
            assert db.session.get(User, seed['owner_a']).org_role == 'owner'


class TestOrgInvite:
    """Member invitations."""

    def test_send_invite(self, owner_a_client, seed, app, monkeypatch):
        delivered = []
        def send(org, inviter, email, token):
            delivered.append((org.id, inviter.id, email, token))
            return True
        monkeypatch.setattr('services.org_notifications.send_invite_email', send)
        email = 'newinvite@test.com'
        try:
            response = owner_a_client.post('/org/members/invite', data={'email': email, 'role': 'agent'})
            assert response.status_code == 302
            assert response.location.endswith('/org/members')
            with app.app_context():
                invite = OrganizationInvite.query.filter_by(email=email).one()
                assert (invite.organization_id, invite.invited_by_id, invite.role) == (seed['org_a'], seed['owner_a'], 'agent')
                assert delivered == [(seed['org_a'], seed['owner_a'], email, invite.token)]
        finally:
            with app.app_context():
                OrganizationInvite.query.filter_by(email=email).delete()
                db.session.commit()

    def test_send_invite_agent_denied(self, agent_a_client, seed):
        resp = agent_a_client.post('/org/members/invite', data={
            'email': 'agentinvite@test.com',
            'role': 'agent',
        })
        assert resp.status_code in (302, 403)


class TestOrgDeletion:
    """Organization deletion flow."""

    def test_deletion_page_loads(self, owner_a_client, seed):
        resp = owner_a_client.get('/org/delete')
        assert resp.status_code == 200

    def test_deletion_agent_denied(self, agent_a_client, seed):
        resp = agent_a_client.get('/org/delete')
        assert resp.status_code in (302, 403)


class TestOrgUpgrade:
    """Upgrade options."""

    def test_upgrade_page_loads(self, owner_a_client, seed):
        resp = owner_a_client.get('/org/upgrade')
        assert resp.status_code in (200, 302)

    def test_upgrade_agent_denied(self, agent_a_client, seed):
        resp = agent_a_client.get('/org/upgrade')
        assert resp.status_code in (302, 403)


class TestOrgUsage:
    """Usage and limits."""

    def test_usage_page_loads(self, owner_a_client, seed):
        resp = owner_a_client.get('/org/usage')
        assert resp.status_code == 200

    def test_usage_agent_can_view(self, agent_a_client, seed):
        resp = agent_a_client.get('/org/usage')
        assert resp.status_code == 200
