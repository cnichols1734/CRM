# routes/organization.py
"""
Organization management routes.
Settings, member management, deletion/suspension.
"""

from flask import Blueprint, render_template, redirect, url_for, flash, request, abort, jsonify
from flask_login import login_required, current_user, logout_user
from flask_wtf.csrf import generate_csrf, validate_csrf
from wtforms.validators import ValidationError
from werkzeug.exceptions import RequestEntityTooLarge
from datetime import datetime, timedelta
from models import db, User, Organization, OrganizationInvite, ActionPlan
from services.tenant_service import (
    org_owner_required, org_admin_required, is_org_owner, is_org_admin,
    can_modify_user, validate_last_owner, can_assign_role, ROLE_HIERARCHY
)

org_bp = Blueprint('org', __name__, url_prefix='/org')


# =============================================================================
# ORGANIZATION SETTINGS
# =============================================================================

@org_bp.route('/settings')
@login_required
@org_admin_required
def settings():
    """View organization settings."""
    from feature_flags import org_has_feature
    org = current_user.organization
    return render_template(
        'organization/settings.html',
        org=org,
        logo_csrf=generate_csrf(),
        mcp_enabled=org_has_feature('MCP_CONNECTOR', org),
        client_app_branding=org_has_feature('TRANSACTIONS', org),
        app_agents=User.query.filter_by(organization_id=org.id).order_by(User.first_name).all(),
    )


def _validate_logo_csrf():
    try:
        validate_csrf(request.form.get('csrf_token'))
    except ValidationError:
        abort(400, 'Reload Organization Settings and try again.')


@org_bp.route('/settings/logo', methods=['POST'])
@login_required
@org_admin_required
def update_logo():
    from services.organization_logos import LogoError, hosted_logo_url, limit_logo_request, update_logo as save_logo
    limit_logo_request()
    try:
        _validate_logo_csrf()
        action = request.form.get('action')
        if action == 'upload':
            save_logo(current_user.organization, upload=True)
        elif action == 'link':
            save_logo(current_user.organization, url=hosted_logo_url(request.form.get('logo_url', '')))
        elif action == 'remove':
            save_logo(current_user.organization)
        else:
            abort(400)
        flash('Brokerage logo removed.' if action == 'remove' else 'Brokerage logo updated.', 'success')
    except RequestEntityTooLarge:
        flash('Choose a logo of 5 MB or less.', 'error')
    except LogoError as exc:
        flash(str(exc), 'error')
    return redirect(url_for('org.settings', _anchor='brokerage-logo'))


@org_bp.route('/settings/update', methods=['POST'])
@login_required
@org_owner_required
def update_settings():
    """Update organization settings (owner only)."""
    org = current_user.organization
    
    new_name = request.form.get('name', '').strip()
    if new_name and len(new_name) >= 2:
        org.name = new_name
    
    logo_url = request.form.get('logo_url', '').strip()
    # Accept explicit edits from the original URL-based settings form.
    if (logo_url and logo_url != org.logo_url) or request.form.get('remove_logo'):
        from services.organization_logos import LogoError, hosted_logo_url
        _validate_logo_csrf()
        try:
            org.logo_url = hosted_logo_url(logo_url) if logo_url else None
        except LogoError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('org.settings'))

    from feature_flags import org_has_feature
    from services.client_portal_auth import normalize_brand_accent
    if org_has_feature('TRANSACTIONS', org):
        accent = normalize_brand_accent(request.form.get('brand_accent'))
        if accent is False:
            flash('Accent color must be a 6-digit hex like #f97316.', 'error')
            return redirect(url_for('org.settings'))
        org.brand_accent = accent
        if 'client_app_present' in request.form:
            agent_id = request.form.get('client_app_agent', type=int)
            if agent_id and not User.query.filter_by(id=agent_id, organization_id=org.id).first():
                abort(400)
            org.client_app_settings = {
                'enabled': request.form.get('client_app_enabled') == '1',
                'agent_id': agent_id,
            }
    
    db.session.commit()
    flash('Organization settings updated.', 'success')
    return redirect(url_for('org.settings'))


@org_bp.route('/settings/mcp', methods=['POST'])
@login_required
@org_owner_required
def update_mcp_settings():
    """Owner kill switch and optional admin-only MCP mode."""
    from feature_flags import describe_org_features, set_org_feature_overrides

    org = current_user.organization
    desired = {row['name']: row['enabled'] for row in describe_org_features(org)}
    desired['MCP_CONNECTOR'] = request.form.get('mcp_enabled') == '1'
    set_org_feature_overrides(org, desired)
    org.mcp_admin_only = request.form.get('mcp_admin_only') == '1'
    db.session.commit()
    flash('MCP settings updated.', 'success')
    return redirect(url_for('org.settings'))


# =============================================================================
# MEMBER MANAGEMENT
# =============================================================================

@org_bp.route('/members')
@login_required
@org_admin_required
def members():
    """View organization members."""
    org = current_user.organization
    members = org.users.order_by(User.org_role.desc(), User.first_name).all()
    
    # Check if org can invite more users
    can_invite = org.can_invite_users and not org.is_at_user_limit
    
    # Get pending invites
    pending_invites = org.invites.filter(
        OrganizationInvite.used_at.is_(None),
        OrganizationInvite.expires_at > datetime.utcnow()
    ).all()
    
    # Get action plan status for all members in one query (avoid N+1)
    member_ids = [m.id for m in members]
    plans_with_content = ActionPlan.query.filter(
        ActionPlan.user_id.in_(member_ids),
        ActionPlan.ai_generated_plan.isnot(None)
    ).with_entities(ActionPlan.user_id).all()
    action_plan_status = {user_id: True for (user_id,) in plans_with_content}
    
    return render_template('organization/members.html',
                          org=org,
                          members=members,
                          can_invite=can_invite,
                          pending_invites=pending_invites,
                          action_plan_status=action_plan_status,
                          role_hierarchy=ROLE_HIERARCHY)


@org_bp.route('/members/<int:user_id>/update-role', methods=['POST'])
@login_required
@org_admin_required
def update_member_role(user_id):
    """Update a member's role."""
    org = current_user.organization
    target_user = User.query.filter_by(
        id=user_id,
        organization_id=org.id
    ).first_or_404()
    
    # Check permission
    if not can_modify_user(current_user, target_user):
        return jsonify({'success': False, 'error': 'You cannot modify this user.'}), 403
    
    new_role = request.form.get('role')
    if new_role not in ROLE_HIERARCHY:
        return jsonify({'success': False, 'error': 'Invalid role.'}), 400
    
    # Can't assign a role higher than or equal to your own
    if not can_assign_role(current_user.org_role, new_role):
        return jsonify({'success': False, 'error': 'You cannot assign this role.'}), 403
    
    # Check if demoting last owner
    try:
        validate_last_owner(org, target_user, new_role=new_role)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    
    target_user.org_role = new_role
    db.session.commit()
    
    return jsonify({'success': True, 'new_role': new_role})


@org_bp.route('/members/invite', methods=['POST'])
@login_required
@org_admin_required
def send_invite():
    """Send an invitation to a new member."""
    org = current_user.organization
    
    # Check if org can invite
    if not org.can_invite_users:
        flash('Your plan does not allow inviting users. Upgrade to Pro.', 'error')
        return redirect(url_for('org.members'))
    
    if org.is_at_user_limit:
        flash('User limit reached. Cannot send more invites.', 'error')
        return redirect(url_for('org.members'))
    
    email = request.form.get('email', '').strip().lower()
    role = request.form.get('role', 'agent')
    
    if not email:
        flash('Email is required.', 'error')
        return redirect(url_for('org.members'))
    
    # Check email not already a user
    if User.query.filter_by(email=email).first():
        flash('A user with this email already exists.', 'error')
        return redirect(url_for('org.members'))
    
    # Check not already invited
    existing_invite = org.invites.filter(
        OrganizationInvite.email == email,
        OrganizationInvite.used_at.is_(None),
        OrganizationInvite.expires_at > datetime.utcnow()
    ).first()
    
    if existing_invite:
        flash('An invitation has already been sent to this email.', 'error')
        return redirect(url_for('org.members'))
    
    # Validate role
    if role not in ('agent', 'admin'):
        role = 'agent'
    
    # Only owners can invite admins
    if role == 'admin' and current_user.org_role != 'owner':
        role = 'agent'
    
    # Create invite
    invite = OrganizationInvite(
        organization_id=org.id,
        email=email,
        invited_by_id=current_user.id,
        role=role,
        token=OrganizationInvite.generate_token(),
        expires_at=datetime.utcnow() + timedelta(hours=72)
    )
    db.session.add(invite)
    db.session.commit()
    
    # Send invite email
    from services.org_notifications import send_invite_email
    from flask import current_app
    
    current_app.logger.info(f"About to call send_invite_email for {email}")
    email_sent = send_invite_email(org, current_user, email, invite.token)
    current_app.logger.info(f"send_invite_email returned: {email_sent}")
    
    if email_sent:
        flash(f'Invitation sent to {email}.', 'success')
    else:
        # Provide manual invite link as fallback
        invite_url = url_for('auth.accept_invite', token=invite.token, _external=True)
        current_app.logger.warning(f"Email failed - providing manual link: {invite_url}")
        flash(f'Email failed to send. Share this link manually: {invite_url}', 'warning')
    return redirect(url_for('org.members'))


@org_bp.route('/members/<int:user_id>/remove', methods=['POST'])
@login_required
@org_admin_required
def remove_member(user_id):
    """Remove a member from the organization."""
    from models import Contact, DailyTodoList, UserTodo, ActionPlan, Task
    
    org = current_user.organization
    target_user = User.query.filter_by(
        id=user_id,
        organization_id=org.id
    ).first_or_404()
    
    # Cannot remove yourself
    if target_user.id == current_user.id:
        flash('You cannot remove yourself from the organization.', 'error')
        return redirect(url_for('org.members'))
    
    # Check permission
    if not can_modify_user(current_user, target_user):
        flash('You do not have permission to remove this user.', 'error')
        return redirect(url_for('org.members'))
    
    # Check if removing last owner
    try:
        validate_last_owner(org, target_user, removing=True)
    except ValueError as e:
        flash(str(e), 'error')
        return redirect(url_for('org.members'))
    
    # Delete the user and associated data
    try:
        # Delete all related records that don't have CASCADE on their foreign keys
        # or have NOT NULL constraints
        
        # Delete daily todo lists
        DailyTodoList.query.filter_by(user_id=target_user.id).delete()
        
        # Delete user todos (has CASCADE but delete explicitly for clarity)
        UserTodo.query.filter_by(user_id=target_user.id).delete()
        
        # Delete action plans (has CASCADE but delete explicitly for clarity)
        ActionPlan.query.filter_by(user_id=target_user.id).delete()
        
        # Delete tasks (assigned_to_id and created_by_id)
        Task.query.filter(
            (Task.assigned_to_id == target_user.id) | 
            (Task.created_by_id == target_user.id)
        ).delete(synchronize_session=False)
        
        # Delete all contacts associated with the user
        from services.contact_group_service import unlink_groups_for_user_contacts
        unlink_groups_for_user_contacts(target_user.id)
        Contact.query.filter_by(user_id=target_user.id).delete()
        
        # Note: Other relationships like CompanyUpdateReaction, CompanyUpdateComment, 
        # CompanyUpdateView, and TransactionDocument have CASCADE DELETE so they'll
        # be automatically deleted when the user is deleted
        
        # Delete the user
        username = target_user.username
        db.session.delete(target_user)
        db.session.commit()
        
        flash(f'User {username} has been deleted successfully.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error deleting user: {str(e)}', 'error')
    
    return redirect(url_for('org.members'))


# =============================================================================
# ORGANIZATION DELETION
# =============================================================================

@org_bp.route('/delete', methods=['GET', 'POST'])
@login_required
@org_owner_required
def request_deletion():
    """Org owner requests deletion - starts 30-day countdown."""
    org = current_user.organization
    
    if org.is_platform_admin:
        flash('Platform admin organization cannot be deleted.', 'error')
        return redirect(url_for('org.settings'))
    
    if request.method == 'GET':
        return render_template('organization/delete_confirm.html', org=org)
    
    # Verify confirmation
    confirm_text = request.form.get('confirm', '')
    if confirm_text.lower() != org.name.lower():
        flash('Please type the organization name exactly to confirm deletion.', 'error')
        return render_template('organization/delete_confirm.html', org=org)
    
    # Store owner email before invalidating sessions (for confirmation emails)
    owner_email = current_user.email
    
    # Set pending deletion status
    org.status = 'pending_deletion'
    org.deletion_scheduled_at = datetime.utcnow() + timedelta(days=30)
    
    # Invalidate ALL sessions for this org immediately
    org.session_invalidated_at = datetime.utcnow()
    
    db.session.commit()
    
    # TODO: Send confirmation email with cancel link
    # send_deletion_confirmation_email(org, owner_email)
    
    # Log out current user (their session is now invalid anyway)
    logout_user()
    
    flash('Deletion scheduled for 30 days from now. Check your email for details.', 'info')
    return redirect(url_for('auth.login'))


@org_bp.route('/cancel-deletion', methods=['POST'])
@login_required
@org_owner_required
def cancel_deletion():
    """Cancel pending deletion."""
    org = current_user.organization
    
    if org.status != 'pending_deletion':
        flash('Organization is not pending deletion.', 'error')
        return redirect(url_for('org.settings'))
    
    org.status = 'active'
    org.deletion_scheduled_at = None
    # Don't clear session_invalidated_at - sessions remain valid from when they were created
    
    db.session.commit()
    
    flash('Deletion cancelled. Your organization is active again.', 'success')
    return redirect(url_for('org.settings'))


# =============================================================================
# UPGRADE/BILLING (Placeholder)
# =============================================================================

@org_bp.route('/upgrade')
@login_required
@org_admin_required
def upgrade():
    """Show upgrade options."""
    org = current_user.organization
    
    if org.subscription_tier != 'free':
        flash('You are already on a paid plan.', 'info')
        return redirect(url_for('org.settings'))
    
    return render_template('organization/upgrade.html', org=org)


@org_bp.route('/usage')
@login_required
def usage():
    """View organization usage and limits."""
    org = current_user.organization
    
    return render_template('organization/usage.html', org=org)


@org_bp.route('/client-inquiries', methods=['GET', 'POST'])
@login_required
def client_inquiries():
    from models import ClientBrowseInquiry, ClientBrowseAccount
    from flask import session
    import hmac
    import uuid
    from routes.client_discovery import org_context
    from services.client_conversations import inbox_admin, append_reply
    org_context(current_user.organization_id)
    if request.method == 'POST':
        row = ClientBrowseInquiry.query.filter_by(organization_id=current_user.organization_id,
            id=request.form.get('inquiry_id', type=int)).first_or_404()
        ClientBrowseAccount.query.filter_by(id=row.account_id, organization_id=current_user.organization_id).with_for_update().populate_existing().one()
        row = ClientBrowseInquiry.query.filter_by(id=row.id, organization_id=current_user.organization_id).populate_existing().one()
        if not inbox_admin(current_user) and row.agent_id != current_user.id:
            abort(404)
        expected = session.get('client_inquiry_csrf', '')
        if not expected or not hmac.compare_digest(expected, request.form.get('csrf_token', '')):
            abort(400)
        if row.agent_id is None:
            abort(409, 'Accept the client in Messages before replying.')
        reply = request.form.get('reply', '').strip()
        if not reply or len(reply) > 4000:
            abort(400)
        append_reply(row, reply, current_user, str(uuid.uuid4()))
        db.session.commit()
        return redirect(url_for('client_messages.inbox', thread=f'inquiry-{row.id}'))
    return redirect(url_for('client_messages.inbox'))
