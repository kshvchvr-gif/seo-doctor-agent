"""One-time local OAuth helper — seed the very first tokens.

The weekly guard can only *refresh* tokens; the first consent has to happen in
a browser once. This script prints the consent URL, catches the redirect on
localhost (or accepts a pasted code), exchanges it for tokens and prints the
GitHub Secret names/values to paste (or writes them directly with --update-secrets).

Examples:
    python -m src.token_guard.authorize youtube
    python -m src.token_guard.authorize pinterest --update-secrets
    python -m src.token_guard.authorize meta --code <code-from-browser-url>
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import os
import secrets as _secrets
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from .providers import PROVIDERS, Provider, TIMEOUT, redact
from .vault import Vault

REDIRECT_URI = os.environ.get("TOKEN_REDIRECT_URI", "http://localhost:8080/callback")
PORT = int(os.environ.get("TOKEN_CALLBACK_PORT", "8080"))


def pkce() -> tuple[str, str]:
    verifier = _secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).decode().rstrip("=")
    return verifier, challenge


def consent_url(spec: Provider, client_id: str, challenge: str | None = None) -> str:
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "state": f"token-guard-{spec.key}",
    }
    if spec.auth_scope:
        params["scope"] = spec.auth_scope
    params.update(spec.auth_extra)
    if challenge:
        params["code_challenge"] = challenge
    return f"{spec.auth_url}?{urlencode(params)}"


def wait_for_code(timeout: int = 180) -> str:
    got: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            query = parse_qs(urlparse(self.path).query)
            got.update({k: v[0] for k, v in query.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                "<h2>✅ Code received. You can close this tab.</h2>".encode("utf-8")
            )

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", PORT), Handler)
    server.timeout = timeout
    try:
        server.handle_request()
    finally:
        server.server_close()
    if "error" in got:
        raise RuntimeError(f"provider returned error: {redact(got['error'])}")
    if not got.get("code"):
        raise RuntimeError("no code received — rerun with --code <paste-code>")
    return got["code"]


def exchange(spec: Provider, code: str, client_id: str, client_secret: str,
             verifier: str | None = None) -> dict:
    common = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }
    headers = {"Accept": "application/json"}

    if spec.kind == "meta":
        r = requests.get(
            f"https://graph.facebook.com/{os.environ.get('META_GRAPH_VERSION', 'v27.0')}/oauth/access_token",
            params={**common, "client_id": client_id, "client_secret": client_secret},
            timeout=TIMEOUT,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {redact(r.text)}")
        short = r.json().get("access_token")
        if not short:
            raise RuntimeError("no access_token in Meta response")
        r = requests.get(
            f"https://graph.facebook.com/{os.environ.get('META_GRAPH_VERSION', 'v27.0')}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token", "client_id": client_id,
                "client_secret": client_secret, "fb_exchange_token": short,
            },
            timeout=TIMEOUT,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {redact(r.text)}")
        return r.json()

    if verifier:
        common["code_verifier"] = verifier
    if spec.auth_style == "basic":
        raw = f"{client_id}:{client_secret}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    else:
        common.update({"client_id": client_id, "client_secret": client_secret})
    if spec.key == "tiktok":
        common["client_key"] = client_id

    r = requests.post(spec.token_url, data=common, headers=headers, timeout=TIMEOUT)
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {redact(r.text)}")
    return r.json()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("provider", choices=sorted(PROVIDERS))
    ap.add_argument("--code", help="paste the code from the browser URL instead of localhost")
    ap.add_argument("--update-secrets", action="store_true",
                    help="write directly to GitHub Secrets using TOKEN_GUARD_PAT")
    args = ap.parse_args()

    spec = PROVIDERS[args.provider]
    creds = spec.credentials()
    client_id = creds["client_id"] or input(f"{spec.client_id_env}: ").strip()
    client_secret = creds["client_secret"] or input(f"{spec.client_secret_env}: ").strip()

    verifier, challenge = pkce() if spec.key == "x" else (None, None)
    url = consent_url(spec, client_id, challenge)
    print("\n1) Open this URL in your browser and approve access:\n")
    print(url)
    print(f"\nRedirect URI registered in the app must be: {REDIRECT_URI}")

    code = args.code or wait_for_code()
    print("\n2) Exchanging code for tokens…")
    payload = exchange(spec, code, client_id, client_secret, verifier)

    values = {spec.access_secret: payload.get("access_token", "")}
    if spec.refresh_secret and payload.get("refresh_token"):
        values[spec.refresh_secret] = payload["refresh_token"]
    if not any(values.values()):
        raise RuntimeError("no tokens returned — check the code / redirect URI")

    if args.update_secrets:
        vault = Vault()
        if not vault.configured:
            raise RuntimeError("set TOKEN_GUARD_PAT and GITHUB_REPOSITORY first")
        for name, value in values.items():
            print(f"   {name}: {vault.set_secret(name, value)}")
    else:
        print("\n3) Add these as repository Secrets (Settings → Secrets → Actions):\n")
        for name, value in values.items():
            print(f"   {name}={value}")
        print("\n   Do not paste these anywhere else. This script never writes them to disk.")
    if payload.get("expires_in"):
        print(f"\nToken lifetime: {payload['expires_in']} seconds")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {redact(exc)}", file=sys.stderr)
        raise SystemExit(1)
