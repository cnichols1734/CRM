"""Shared web/agent password-attempt limits, persisted across workers."""
import hashlib
import hmac
import time

from flask import current_app
from sqlalchemy import case, update
from sqlalchemy.exc import SQLAlchemyError

from models import ClientBrowseRateLimit, db

WINDOW_SECONDS = 300
ACCOUNT_LIMIT = 10
IP_LIMIT = 60


class LoginThrottleError(Exception):
    def __init__(self, status, message, retry_after):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class LoginAttempt:
    def __init__(self):
        from routes.client_discovery import client_ip
        self.reservations = []
        self._reserve('ip', client_ip() or 'unknown', IP_LIMIT)

    def check_account(self, login_input, user):
        # Email and username aliases must share one account allowance.
        identity = f'user:{user.id}' if user else f'input:{login_input.strip().lower()}'
        try:
            self._reserve('account', identity, ACCOUNT_LIMIT)
        except LoginThrottleError:
            self.release()
            raise

    def _reserve(self, scope, identity, limit):
        now = int(time.time())
        key = hmac.new(str(current_app.config['SECRET_KEY']).encode(),
                       f'password-login:{scope}:{identity}'.encode(),
                       hashlib.sha256).hexdigest()
        table = ClientBrowseRateLimit.__table__
        try:
            if db.engine.dialect.name == 'postgresql':
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            expired = table.c.expires_at <= now
            stmt = insert(table).values(key=key, hits=1, expires_at=now + WINDOW_SECONDS)
            stmt = stmt.on_conflict_do_update(index_elements=['key'], set_={
                'hits': case((expired, 1), else_=table.c.hits + 1),
                'expires_at': case((expired, now + WINDOW_SECONDS), else_=table.c.expires_at),
            }).returning(table.c.hits, table.c.expires_at)
            # Reserve before password hashing; concurrent requests cannot all pass
            # an unchecked counter. Do not commit the caller's ORM transaction.
            with db.engine.begin() as connection:
                hits, expires_at = connection.execute(stmt).one()
                if hits > limit:
                    retry_after = max(1, expires_at - now)
                    # Roll back the rejected reservation, including its increment.
                    raise LoginThrottleError(429, f'Too many sign-in attempts. Try again in {retry_after} seconds.', retry_after)
        except SQLAlchemyError:
            current_app.logger.error('Login throttle storage unavailable')
            raise LoginThrottleError(503, 'Sign-in is temporarily unavailable. Try again in a minute.', 60) from None
        self.reservations.append((key, expires_at))

    def release(self):
        table = ClientBrowseRateLimit.__table__
        try:
            with db.engine.begin() as connection:
                for key, expires_at in self.reservations:
                    connection.execute(update(table).where(
                        table.c.key == key, table.c.expires_at == expires_at, table.c.hits > 0,
                    ).values(hits=table.c.hits - 1))
            self.reservations.clear()
        except SQLAlchemyError:
            # Keeping the reservation is conservative if storage becomes unavailable.
            current_app.logger.error('Could not release login throttle reservation')
