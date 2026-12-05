from dotenv import load_dotenv
load_dotenv()  # Load .env file before any other imports

import os

import warnings
import html
import time
import logging
import re
import sys
import pytz
from datetime import datetime
from urllib.parse import urlparse
from sqlalchemy.exc import SAWarning
warnings.filterwarnings('ignore', category=SAWarning, message='.*relationship .* will copy column .*')

# Timezone for display (Central Time)
CENTRAL_TZ = pytz.timezone('America/Chicago')

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is installed in production
    psutil = None

from flask import Flask, render_template, session, redirect, url_for, flash, request, g, send_from_directory, abort, Response
from flask.globals import request_ctx
from flask.logging import default_handler
from flask_login import LoginManager, current_user, logout_user
from flask_mail import Mail
from flask_migrate import Migrate
from flask_compress import Compress
from sqlalchemy import text
from werkzeug.exceptions import MethodNotAllowed, NotFound
from werkzeug.routing import RequestRedirect
from models import db, User
from config import DEFAULT_APP_BASE_URL, LEGACY_PUBLIC_HOSTS
from routes.main import main_bp
from routes.auth import auth_bp
from routes.tasks import tasks_bp
from routes.contacts import contacts_bp
from routes.ai_chat import ai_chat
from routes.daily_todo import daily_todo
from routes.user_todo import bp as user_todo_bp
from routes.admin import admin_bp
from routes.resources import resources_bp
from routes.marketing import marketing, marketing_public
from routes.action_plan import action_plan_bp
from routes.company_updates import company_updates_bp
from routes.transactions import transactions_bp
from routes.organization import org_bp
from routes.platform_admin import platform_bp
from routes.contact_us import contact_bp
from routes.gmail_integration import gmail_bp
from routes.reports import reports_bp
from routes.tax_protest import tax_protest_bp
from routes.market_insights import market_insights_bp
from routes.notifications import notifications_bp
from routes.inbound_email import inbound_bp
from routes.partner_directory import partner_directory_bp
from routes.portal import portal_bp
from routes.client_api import client_api_bp
from routes.client_discovery import client_discovery_bp
from routes.client_messages import client_messages_bp
from routes.agent_api import agent_api_bp
from routes.groups import groups_bp
from routes.analytics_webhooks import analytics_webhooks_bp
from routes.bob_telegram import bob_telegram_bp
from routes.mcp import mcp_bp
from routes.mcp_oauth import mcp_oauth_bp

SLOW_REQUEST_WARNING_MS = 2000

# Utility URLs that stay out of the index. robots.txt already Disallows these;
# GSC still followed /reset_password without a robots meta or X-Robots-Tag.
NOINDEX_UTILITY_PATHS = frozenset((
    '/reset_password',
    '/health',
    '/health/ui',
    '/registration-status',
))
X_ROBOTS_TAG_NOINDEX = 'noindex, nofollow'
NOINDEX_FOLLOW_PATHS = frozenset((
    '/login',
    '/register',
))
X_ROBOTS_TAG_NOINDEX_FOLLOW = 'noindex,follow'


class _MaxLevelFilter(logging.Filter):
    def __init__(self, exclusive_upper_bound):
        super().__init__()
        self.exclusive_upper_bound = exclusive_upper_bound

    def filter(self, record):
        return record.levelno < self.exclusive_upper_bound


class _PrivateCalendarFormatter(logging.Formatter):
    def __init__(self, original):
        super().__init__()
        self.original = original

    def format(self, record):
        return re.sub(
            r'(/api/client/v1/calendar/)[^/\s?\#"\']+',
            r'\1[redacted]',
            self.original.format(record),
        )


def configure_application_logging():
    """Send non-error app logs to stdout so Railway reserves red for real errors."""
    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.setLevel(logging.INFO)

    formatter = _PrivateCalendarFormatter(
        logging.Formatter('%(levelname)s:%(name)s:%(message)s')
    )

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setLevel(logging.INFO)
    stdout_handler.addFilter(_MaxLevelFilter(logging.ERROR))
    stdout_handler.setFormatter(formatter)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.ERROR)
    stderr_handler.setFormatter(formatter)

    root_logger.addHandler(stdout_handler)
    root_logger.addHandler(stderr_handler)
    for name in ('gunicorn.access', 'gunicorn.error'):
        for handler in logging.getLogger(name).handlers:
            if not isinstance(handler.formatter, _PrivateCalendarFormatter):
                handler.setFormatter(_PrivateCalendarFormatter(
                    handler.formatter or logging.Formatter('%(message)s')
                ))
    logging.captureWarnings(True)


configure_application_logging()


def _current_rss_mb():
    if psutil is None:
        return None
    try:
        process = psutil.Process(os.getpid())
        return round(process.memory_info().rss / 1024 / 1024, 1)
    except Exception:
        return None


def apply_noindex_utility_headers(response, path=None):
    """Attach X-Robots-Tag on utility and auth URLs. Leaves marketing pages alone."""
    check_path = request.path if path is None else path
    if check_path in NOINDEX_UTILITY_PATHS:
        response.headers['X-Robots-Tag'] = X_ROBOTS_TAG_NOINDEX
    elif check_path in NOINDEX_FOLLOW_PATHS:
        response.headers['X-Robots-Tag'] = X_ROBOTS_TAG_NOINDEX_FOLLOW
    return response


def _url_map_has_path(path):
    """True if the URL map already accepts this path for the request method."""
    adapter = getattr(request_ctx, 'url_adapter', None)
    if adapter is None:
        return False
    try:
        adapter.match(path, method=request.method)
    except RequestRedirect:
        return True
    except MethodNotAllowed:
        return True
    except NotFound:
        return False
    return True


def create_app():
    app = Flask(__name__)
    app.config.from_object('config.Config')

    if default_handler in app.logger.handlers:
        app.logger.removeHandler(default_handler)
    app.logger.propagate = True
    app.logger.setLevel(logging.INFO)

    # Response compression (gzip/deflate) for all text responses
    app.config.setdefault('COMPRESS_MIMETYPES', [
        'text/html', 'text/css', 'text/xml', 'text/plain',
        'application/json', 'application/javascript', 'application/xml',
        'image/svg+xml',
    ])
    app.config.setdefault('COMPRESS_MIN_SIZE', 256)
    Compress(app)

    # Initialize extensions
    db.init_app(app)
    migrate = Migrate(app, db)
    
    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Your session has expired. Please log in again to continue.'
    login_manager.login_message_category = 'info'

    # Add custom filters for templates
    app.jinja_env.filters['abs'] = abs
    app.jinja_env.filters['unescape'] = html.unescape
    
    def strip_html_smart(text):
        """Strip HTML tags while preserving word spacing."""
        import re
        if not text:
            return ''
        # Add space before/after block elements
        result = re.sub(r'<(p|div|br|li|h[1-6]|tr|td)[^>]*>', ' ', text, flags=re.IGNORECASE)
        result = re.sub(r'</(p|div|li|h[1-6]|tr|td|ul|ol)>', ' ', result, flags=re.IGNORECASE)
        result = re.sub(r'<br\s*/?>', ' ', result, flags=re.IGNORECASE)
        # Remove remaining tags
        result = re.sub(r'<[^>]+>', '', result)
        # Decode entities
        result = result.replace('&nbsp;', ' ').replace('&amp;', '&')
        # Collapse whitespace
        result = re.sub(r'\s+', ' ', result).strip()
        return result
    
    app.jinja_env.filters['strip_html'] = strip_html_smart
    
    def to_central_time(dt):
        """Convert UTC datetime to Central Time for display."""
        if dt is None:
            return None
        # Assume dt is naive UTC, make it aware
        utc_dt = pytz.utc.localize(dt)
        # Convert to Central Time
        return utc_dt.astimezone(CENTRAL_TZ)
    
    app.jinja_env.filters['to_central'] = to_central_time
    
    def timeago(dt):
        """Convert datetime to human-readable 'time ago' string."""
        if dt is None:
            return 'Never'
        now = datetime.utcnow()
        diff = now - dt
        
        seconds = diff.total_seconds()
        if seconds < 60:
            return 'Just now'
        elif seconds < 3600:
            mins = int(seconds / 60)
            return f'{mins} minute{"s" if mins != 1 else ""} ago'
        elif seconds < 86400:
            hours = int(seconds / 3600)
            return f'{hours} hour{"s" if hours != 1 else ""} ago'
        elif seconds < 604800:
            days = int(seconds / 86400)
            if days == 1:
                return 'Yesterday'
            return f'{days} days ago'
        else:
            return dt.strftime('%b %d, %Y')
    
    app.jinja_env.filters['timeago'] = timeago

    def us_date(value):
        """Render a date (or ISO YYYY-MM-DD string) as MM/DD/YYYY for display.

        Non-date values pass through unchanged so the filter is safe on
        mixed-type extracted field values.
        """
        import re as _re
        from datetime import date as _date, datetime as _datetime

        if value is None or value == '':
            return value
        if isinstance(value, (_datetime, _date)):
            return value.strftime('%m/%d/%Y')
        if isinstance(value, str):
            text = value.strip()
            match = _re.match(r'^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$', text)
            if match:
                year, month, day = match.groups()
                return f'{month}/{day}/{year}'
        return value

    app.jinja_env.filters['us_date'] = us_date

    # Context processor to make feature flags available in templates
    @app.context_processor
    def inject_feature_flags():
        from datetime import date as date_cls
        from feature_flags import org_has_feature, can_access_reports, can_access_reports_overview, can_access_transactions

        cutoff = app.config.get('CUSTOMIZE_GROUPS_NEW_UNTIL')
        show_customize_groups_new_badge = bool(
            cutoff and date_cls.today() <= cutoff
        )
        return dict(
            org_has_feature=org_has_feature,
            can_access_reports=can_access_reports,
            can_access_reports_overview=can_access_reports_overview,
            can_access_transactions=can_access_transactions,
            show_customize_groups_new_badge=show_customize_groups_new_badge,
            app_base_url=(app.config.get('APP_BASE_URL') or DEFAULT_APP_BASE_URL).rstrip('/'),
        )

    @app.context_processor
    def inject_ga4():
        from services.ga4 import measurement_id, should_load_gtag

        return dict(
            ga4_measurement_id=measurement_id(),
            ga4_load_gtag=should_load_gtag(),
        )

    # Initialize Flask-Mail
    mail = Mail()
    mail.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # Register blueprints
    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(tasks_bp)
    app.register_blueprint(contacts_bp)
    app.register_blueprint(daily_todo)
    app.register_blueprint(ai_chat)
    app.register_blueprint(user_todo_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(resources_bp)
    app.register_blueprint(marketing)
    app.register_blueprint(marketing_public)
    app.register_blueprint(action_plan_bp)
    app.register_blueprint(company_updates_bp)
    app.register_blueprint(transactions_bp)
    app.register_blueprint(org_bp)
    app.register_blueprint(platform_bp)
    app.register_blueprint(contact_bp)
    app.register_blueprint(gmail_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(tax_protest_bp)
    app.register_blueprint(market_insights_bp)
    app.register_blueprint(notifications_bp)
    app.register_blueprint(inbound_bp)
    app.register_blueprint(partner_directory_bp)
    app.register_blueprint(portal_bp)
    app.register_blueprint(client_api_bp)
    from services.client_calendar import register_date_change_listeners
    register_date_change_listeners()
    app.register_blueprint(client_discovery_bp)
    app.register_blueprint(client_messages_bp)
    app.register_blueprint(agent_api_bp)
    from routes.home_facts import home_facts_bp
    app.register_blueprint(home_facts_bp)
    app.register_blueprint(groups_bp)
    app.register_blueprint(analytics_webhooks_bp)
    app.register_blueprint(bob_telegram_bp)
    app.register_blueprint(mcp_oauth_bp)
    app.register_blueprint(mcp_bp)

    from services.acquisition import init_acquisition_tracking
    init_acquisition_tracking(app)

    @app.route('/robots.txt')
    def robots_txt():
        return send_from_directory(app.static_folder, 'robots.txt', mimetype='text/plain')

    @app.route('/sitemap.xml')
    def sitemap_xml():
        return send_from_directory(app.static_folder, 'sitemap.xml', mimetype='application/xml')

    @app.route('/llms.txt')
    def llms_txt():
        return send_from_directory(app.static_folder, 'llms.txt', mimetype='text/plain')

    from services.indexnow import IndexNowKeyConverter, configured_key
    app.url_map.converters['indexnow'] = IndexNowKeyConverter

    @app.route('/<indexnow:indexnow_key>.txt')
    def indexnow_key_file(indexnow_key):
        """IndexNow ownership file. 404 until INDEXNOW_KEY is set."""
        expected = configured_key()
        if not expected or indexnow_key != expected:
            abort(404)
        return Response(expected, mimetype='text/plain')

    @app.before_request
    def redirect_legacy_public_hosts():
        """Send www and apex GET traffic to the AgentFlow host.

        Leave POST requests alone so inbound webhooks still registered on the
        old hostname continue to land.
        """
        if request.method not in ('GET', 'HEAD'):
            return None
        if request.path.startswith('/webhooks/'):
            return None
        host = (request.host or '').split(':', 1)[0].lower()
        if host not in LEGACY_PUBLIC_HOSTS:
            return None
        base = (app.config.get('APP_BASE_URL') or DEFAULT_APP_BASE_URL).rstrip('/')
        target = f'{base}{request.path}'
        if request.query_string:
            target = f'{target}?{request.query_string.decode("latin-1")}'
        return redirect(target, code=301)

    @app.before_request
    def redirect_trailing_slash_to_canonical():
        """301 GET/HEAD trailing-slash URLs to the slashless canonical.

        Skip paths the URL map already accepts with a slash, including
        blueprint roots such as /transactions/. Leave POST alone.
        """
        if request.method not in ('GET', 'HEAD'):
            return None
        path = request.path
        if path == '/' or not path.endswith('/'):
            return None
        if _url_map_has_path(path):
            return None
        canonical = path.rstrip('/')
        if not canonical or not _url_map_has_path(canonical):
            return None
        base = (app.config.get('APP_BASE_URL') or DEFAULT_APP_BASE_URL).rstrip('/')
        target = f'{base}{canonical}'
        if request.query_string:
            target = f'{target}?{request.query_string.decode("latin-1")}'
        return redirect(target, code=301)

    # =========================================================================
    # MULTI-TENANT RLS CONTEXT
    # =========================================================================

    @app.teardown_request
    def clear_request_org_context(error=None):
        if request.environ.get('agentflow.internal_workflow'):
            # The outer request owns cleanup of the shared database session.
            return
        if 'mobile_org_id' in db.session.info:
            from services.mobile_org_context import clear_org_context
            clear_org_context()

    @app.before_request
    def start_request_timer():
        g._request_started_at = time.perf_counter()
    
    @app.before_request
    def set_tenant_context():
        """
        Set RLS context and validate org status with session caching.
        This runs before every request to:
        1. Check if the user's org is still active
        2. Check if the user's session has been invalidated
        3. Set the PostgreSQL app.current_org_id for RLS
        """
        if request.path.startswith(('/api/agent/v1', '/api/client/v1/discovery', '/home-facts/')):
            return
        if not current_user.is_authenticated:
            return
        
        org_id = current_user.organization_id
        
        # Skip if no organization (shouldn't happen after migration)
        if not org_id:
            return
        
        # Cache org status in Flask session to reduce DB hits
        cached_org_id = session.get('_org_id')
        cached_org_status = session.get('_org_status')
        cached_session_valid_at = session.get('_session_invalidated_at')
        
        # Refresh cache if org changed or cache is stale (every 5 minutes)
        cache_age = session.get('_org_cache_time', 0)
        now_ts = datetime.utcnow().timestamp()
        
        if cached_org_id != org_id or (now_ts - cache_age) > 300:
            org = current_user.organization
            if org:
                session['_org_id'] = org.id
                session['_org_status'] = org.status
                session['_session_invalidated_at'] = (
                    org.session_invalidated_at.timestamp() 
                    if org.session_invalidated_at else 0
                )
                session['_org_cache_time'] = now_ts
                cached_org_status = org.status
                cached_session_valid_at = session['_session_invalidated_at']
        
        # Check org is active
        if cached_org_status and cached_org_status != 'active':
            logout_user()
            session.clear()
            flash('Your organization account is no longer active.', 'error')
            return redirect(url_for('auth.login'))
        
        # Check session wasn't invalidated
        session_created = session.get('_session_created_at', 0)
        if cached_session_valid_at and session_created < cached_session_valid_at:
            logout_user()
            session.clear()
            flash('Your session has expired. Please log in again.', 'info')
            return redirect(url_for('auth.login'))
        
        # Set RLS context - SET LOCAL scopes to current transaction only
        try:
            db.session.execute(
                text("SET LOCAL app.current_org_id = :org_id"),
                {'org_id': org_id}
            )
        except Exception:
            # If setting fails (e.g., not PostgreSQL), continue anyway
            # RLS won't work but app-level filtering still protects data
            pass

        # Magic Inbox safety net: any user without an address gets one on
        # their first request. Covers backfill races, manually-created
        # accounts, and edge cases. Best-effort only; never fail the request.
        if not getattr(current_user, 'inbox_address', None):
            try:
                from services.inbox_provisioning import ensure_inbox_for
                ensure_inbox_for(current_user)
            except Exception:
                pass

        # Retention: count an authenticated session on any app surface, not
        # only /dashboard. Best-effort; never fail the request.
        try:
            endpoint = request.endpoint or ''
            if (
                request.method in {'GET', 'HEAD'}
                and not endpoint.startswith('static')
                and not request.path.startswith('/static')
                and not request.path.startswith('/api/notifications')
            ):
                from services.activation_service import record_daily_session
                surface = endpoint.split('.')[0] if endpoint else 'app'
                record_daily_session(current_user, surface=surface)
        except Exception:
            pass

    @app.after_request
    def noindex_utility_pages(response):
        return apply_noindex_utility_headers(response)

    @app.after_request
    def record_session_creation(response):
        """Record when session was created for invalidation checks."""
        try:
            if current_user.is_authenticated and '_session_created_at' not in session:
                session['_session_created_at'] = datetime.utcnow().timestamp()
        except Exception:
            pass

        started_at = getattr(g, '_request_started_at', None)
        if started_at is not None:
            duration_ms = round((time.perf_counter() - started_at) * 1000, 1)
            endpoint = request.endpoint or 'unknown'
            try:
                user_id = current_user.id if current_user.is_authenticated else None
                org_id = current_user.organization_id if current_user.is_authenticated else None
            except Exception:
                user_id = None
                org_id = None
            should_log = (
                endpoint.startswith('tax_protest.')
                or duration_ms >= SLOW_REQUEST_WARNING_MS
                or response.status_code >= 500
            )
            if should_log:
                log_fn = app.logger.warning if (
                    duration_ms >= SLOW_REQUEST_WARNING_MS or response.status_code >= 500
                ) else app.logger.info
                log_fn(
                    'request_summary method=%s path=%s endpoint=%s status=%s duration_ms=%s rss_mb=%s user_id=%s org_id=%s pid=%s',
                    request.method,
                    request.path,
                    endpoint,
                    response.status_code,
                    duration_ms,
                    _current_rss_mb(),
                    user_id,
                    org_id,
                    os.getpid(),
                )
        return response

    @app.teardown_appcontext
    def cleanup_db_session(exception=None):
        """
        Ensure database session is properly closed after each request.
        This prevents connection leaks even if errors occur during request processing.
        """
        try:
            if exception:
                db.session.rollback()
            db.session.remove()
        except Exception:
            # Ignore errors during cleanup - session may already be closed
            pass

    # Load and validate document definitions on startup
    # This ensures all YAML configs are valid before the app starts
    with app.app_context():
        from services.documents import DocumentLoader
        try:
            DocumentLoader.load_all()
            app.logger.info(f"Loaded {len(DocumentLoader.all())} document definitions")
        except Exception as e:
            app.logger.error(f"Failed to load document definitions: {e}")
            # Don't fail startup - old system still works as fallback
            # raise

    return app

app = create_app()

def _is_local_database_url(database_url):
    """Only local SQLite/localhost databases are safe for direct app.py runs."""
    if not database_url:
        return False

    parsed = urlparse(database_url)
    if parsed.scheme.startswith('sqlite'):
        return True

    return (parsed.hostname or '').lower() in {'localhost', '127.0.0.1', '::1'}


if __name__ == '__main__':
    database_url = app.config.get('SQLALCHEMY_DATABASE_URI')
    if not _is_local_database_url(database_url) and os.getenv('ALLOW_REMOTE_APP_RUN') != '1':
        raise RuntimeError(
            "Refusing to run app.py directly against a non-local DATABASE_URL. "
            "Set ALLOW_REMOTE_APP_RUN=1 only if you intentionally want that."
        )

    if database_url and database_url.startswith('sqlite'):
        with app.app_context():
            db.create_all()
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT') or 5011), debug=True)
