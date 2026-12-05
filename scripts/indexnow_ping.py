#!/usr/bin/env python3
"""Manually POST the public sitemap URLs to IndexNow.

This is dormant. Do not run it from CI, deploy, or tests.
Set INDEXNOW_KEY first, and only run it after Christopher approves the ping.

Usage:
    INDEXNOW_KEY=... python3 scripts/indexnow_ping.py
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from services.indexnow import build_payload, configured_key, post_indexnow


def main() -> int:
    key = configured_key()
    if not key:
        print(
            'INDEXNOW_KEY is unset or invalid. Refusing to ping.',
            file=sys.stderr,
        )
        return 1
    payload = build_payload(key)
    status = post_indexnow(payload, urlopen=urllib.request.urlopen)
    print(status)
    if status in (200, 202):
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
