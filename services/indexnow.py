"""IndexNow key lookup and a manual sitemap ping. Not called from the app.

The public key file is served only when INDEXNOW_KEY is set. The ping
lives in scripts/indexnow_ping.py and runs only when someone invokes it.
Do not call post_indexnow from CI, deploy, or tests without a fake urlopen.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

from werkzeug.routing import BaseConverter

from config import DEFAULT_APP_BASE_URL

INDEXNOW_ENDPOINT = 'https://api.indexnow.org/indexnow'
INDEXNOW_KEY_ENV = 'INDEXNOW_KEY'
INDEXNOW_KEY_RE = re.compile(r'^[A-Za-z0-9\-]{8,128}$')
SITEMAP_PATH = Path(__file__).resolve().parents[1] / 'static' / 'sitemap.xml'
SITEMAP_NS = {'sm': 'http://www.sitemaps.org/schemas/sitemap/0.9'}
POST_TIMEOUT_SECONDS = 30


class IndexNowKeyConverter(BaseConverter):
    """Root /{key}.txt paths that match the IndexNow key charset and length."""

    regex = r'[A-Za-z0-9\-]{8,128}'


def configured_key(environ=None):
    """Return INDEXNOW_KEY when it is a valid IndexNow key, else None."""
    raw = ((environ or os.environ).get(INDEXNOW_KEY_ENV) or '').strip()
    if not INDEXNOW_KEY_RE.fullmatch(raw):
        return None
    return raw


def public_host(base_url=None):
    base = (base_url or DEFAULT_APP_BASE_URL).rstrip('/')
    return urlparse(base).netloc


def sitemap_urls(sitemap_path=None):
    path = Path(sitemap_path or SITEMAP_PATH)
    urls = []
    for loc in ET.parse(path).getroot().findall('sm:url/sm:loc', SITEMAP_NS):
        text = (loc.text or '').strip()
        if text:
            urls.append(text)
    return urls


def build_payload(key, *, host=None, sitemap_path=None, base_url=None):
    """JSON body for POST https://api.indexnow.org/indexnow."""
    resolved_host = host or public_host(base_url)
    urls = sitemap_urls(sitemap_path)
    return {
        'host': resolved_host,
        'key': key,
        'keyLocation': f'https://{resolved_host}/{key}.txt',
        'urlList': urls,
    }


def post_indexnow(payload, *, urlopen):
    """POST payload to IndexNow. Tests must pass a fake urlopen."""
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        INDEXNOW_ENDPOINT,
        data=body,
        headers={'Content-Type': 'application/json; charset=utf-8'},
        method='POST',
    )
    try:
        with urlopen(req, timeout=POST_TIMEOUT_SECONDS) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
