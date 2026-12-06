"""Brokerage logos shared by the mobile apps, the CRM and email."""
from io import BytesIO
from urllib.parse import urlsplit

from flask import current_app, request
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.exceptions import RequestEntityTooLarge

from models import Organization, db
from services.marketing import assets


class LogoError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def can_manage_logo(user):
    return user.org_role in ('owner', 'admin')


def limit_logo_request():
    request.max_content_length = assets.MAX_BYTES + 64 * 1024


def hosted_logo_url(value):
    url = value.strip()
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == 'https' and parsed.hostname and not parsed.username
                 and not parsed.password and len(url) <= 500 and '\\' not in url
                 and not any(c.isspace() or ord(c) < 32 for c in url))
    except ValueError:
        valid = False
    if not valid:
        raise LogoError('Enter an HTTPS link to your logo, up to 500 characters.')
    return url


def logo_image():
    try:
        upload = request.files.get('file')
        if not upload:
            raise LogoError('Choose a PNG or JPEG logo.')
        raw = upload.stream.read(assets.MAX_BYTES + 1)
    except RequestEntityTooLarge:
        raise LogoError('Choose a logo of 5 MB or less.', 413) from None
    if len(raw) > assets.MAX_BYTES:
        raise LogoError('Choose a logo of 5 MB or less.', 413)
    try:
        with Image.open(BytesIO(raw), formats=('PNG', 'JPEG')) as image:
            if image.width * image.height > 16_000_000:
                raise LogoError('Choose a logo of 16 megapixels or less.')
            if getattr(image, 'is_animated', False):
                raise LogoError('Choose a still PNG or JPEG logo.')
            fmt = image.format
            oriented = ImageOps.exif_transpose(image)
            oriented.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
            pixels = oriented.convert('RGBA' if fmt == 'PNG' else 'RGB')
            pixels.info.clear()
            data = BytesIO()
            pixels.save(data, format=fmt)
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise LogoError('This image could not be opened. Choose a PNG or JPEG logo.') from None
    return data.getvalue(), Image.MIME[fmt]


def update_logo(organization, *, upload=False, url=None):
    asset = None
    if upload:
        image, content_type = logo_image()
        try:
            asset = assets.upload(image, content_type=content_type, organization_id=organization.id)
        except assets.AssetError:
            current_app.logger.exception('Brokerage logo upload failed')
            raise LogoError('Your logo could not be uploaded. Try again.', 503) from None
        url = asset['url']
    try:
        Organization.query.filter_by(id=organization.id).update({'logo_url': url})
        db.session.commit()
    except Exception:
        db.session.rollback()
        if asset:
            try:
                assets.discard_unpublished(asset)
            except Exception:
                current_app.logger.exception('Could not discard an unpublished brokerage logo')
        current_app.logger.exception('Brokerage logo update failed')
        raise LogoError('Your logo could not be saved. Try again.', 503) from None
    return url
