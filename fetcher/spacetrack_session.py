"""Shared Space-Track handshake. Only a successful query proves access."""
import os
import sys

import requests

BASE_URL = "https://www.space-track.org"


def login(agent):
    user = os.environ.get("SPACETRACK_USER")
    pwd = os.environ.get("SPACETRACK_PASS")
    if not user or not pwd:
        print("[spacetrack] credentials unavailable", file=sys.stderr)
        return None
    session = requests.Session()
    session.headers["User-Agent"] = agent
    try:
        response = session.post(
            BASE_URL + "/ajaxauth/login", data={"identity": user, "password": pwd},
            timeout=60, allow_redirects=False,
        )
        # Some refusals are HTTP 200 with {"Login":"Failed"}. An HTML
        # interstitial or a missing session must not start a query loop.
        body = response.text.strip().lower()
        if (response.status_code == 200 and session.cookies
                and not body.startswith("<")
                and not any(word in body for word in ("error", "failed", "denied"))):
            return session
        print(f"[spacetrack] handshake rejected HTTP {response.status_code}", file=sys.stderr)
    except requests.RequestException as exc:
        print(f"[spacetrack] handshake {type(exc).__name__}", file=sys.stderr)
    session.close()
    return None


def logout(session):
    try:
        session.get(BASE_URL + "/ajaxauth/logout", timeout=30)
    except requests.RequestException:
        pass
    finally:
        session.close()
