"""OAuth2 provider definitions and refresh calls for Token Guard.

One small, data-driven adapter per platform. Every adapter:
  * reads credentials from environment variables (GitHub Secrets in Actions),
  * exchanges the refresh token for a fresh access token,
  * returns the secret names that must be rewritten after a successful refresh.

Design rules (same as the rest of this repo): stdlib + requests only, no token
value is ever printed, returned to the dashboard, or written to the state file.
"""
from __future__ import annotations

import base64
import datetime as dt
import os
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlencode

import requests

TIMEOUT = 30
META_GRAPH_VERSION = os.environ.get("META_GRAPH_VERSION", "v27.0")


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    kind: str                       # "meta" or "oauth2"
    client_id_env: str
    client_secret_env: str
    access_secret: str              # GitHub secret rewritten on refresh
    refresh_secret: Optional[str] = None   # set when the provider rotates refresh tokens
    token_url: str = ""
    auth_style: str = "body"        # "body" | "basic"
    extra_body: dict = field(default_factory=dict)
    default_lifetime: int = 3600
    auth_url: str = ""
    auth_scope: str = ""
    auth_extra: dict = field(default_factory=dict)
    docs: str = ""

    def credentials(self) -> dict:
        """Return configured credentials; empty values mean 'not configured'."""
        return {
            "client_id": os.environ.get(self.client_id_env, "").strip(),
            "client_secret": os.environ.get(self.client_secret_env, "").strip(),
            "refresh_token": os.environ.get(self.refresh_secret, "").strip() if self.refresh_secret else "",
            "access_token": os.environ.get(self.access_secret, "").strip(),
            "redirect_uri": os.environ.get(f"{self.key.upper()}_REDIRECT_URI", "").strip(),
        }

    def is_configured(self, creds: dict) -> bool:
        needed = [creds["client_id"], creds["client_secret"]]
        needed.append(creds["refresh_token"] if self.refresh_secret else creds["access_token"])
        return all(needed)

    def auth_link(self, creds: dict) -> str:
        """A one-click re-authorisation link for the alert email."""
        if not self.auth_url or not creds["client_id"]:
            return ""
        params = {
            "client_id": creds["client_id"],
            "response_type": "code",
            "redirect_uri": creds["redirect_uri"] or "http://localhost:8080/callback",
            "state": f"token-guard-{self.key}",
        }
        if self.auth_scope:
            params["scope"] = self.auth_scope
        params.update(self.auth_extra)
        return f"{self.auth_url}?{urlencode(params)}"


def _p(**kw) -> Provider:
    return Provider(**kw)


PROVIDERS: dict[str, Provider] = {
    "meta": _p(
        key="meta", label="Facebook + Instagram", kind="meta",
        client_id_env="META_APP_ID", client_secret_env="META_APP_SECRET",
        access_secret="META_ACCESS_TOKEN",
        default_lifetime=5183944,  # ~60 days (long-lived user token)
        auth_url=f"https://www.facebook.com/{META_GRAPH_VERSION}/dialog/oauth",
        auth_scope="pages_manage_posts,pages_read_engagement,instagram_basic,instagram_content_publish",
        docs="https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived/",
    ),
    "youtube": _p(
        key="youtube", label="YouTube / Google", kind="oauth2",
        client_id_env="GOOGLE_CLIENT_ID", client_secret_env="GOOGLE_CLIENT_SECRET",
        access_secret="YOUTUBE_ACCESS_TOKEN", refresh_secret="GOOGLE_REFRESH_TOKEN",
        token_url="https://oauth2.googleapis.com/token", auth_style="body",
        default_lifetime=3600,
        auth_url="https://accounts.google.com/o/oauth2/v2/auth",
        auth_scope="https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/youtube.upload",
        auth_extra={"access_type": "offline", "prompt": "consent"},
        docs="https://developers.google.com/identity/protocols/oauth2",
    ),
    "pinterest": _p(
        key="pinterest", label="Pinterest", kind="oauth2",
        client_id_env="PINTEREST_APP_ID", client_secret_env="PINTEREST_APP_SECRET",
        access_secret="PINTEREST_ACCESS_TOKEN", refresh_secret="PINTEREST_REFRESH_TOKEN",
        token_url="https://api.pinterest.com/v5/oauth/token", auth_style="basic",
        default_lifetime=2592000,  # 30 days
        auth_url="https://www.pinterest.com/oauth/",
        auth_scope="boards:read,pins:read,pins:write,user_accounts:read",
        docs="https://developers.pinterest.com/docs/getting-started/set-up-authentication-and-authorization/",
    ),
    "linkedin": _p(
        key="linkedin", label="LinkedIn", kind="oauth2",
        client_id_env="LINKEDIN_CLIENT_ID", client_secret_env="LINKEDIN_CLIENT_SECRET",
        access_secret="LINKEDIN_ACCESS_TOKEN", refresh_secret="LINKEDIN_REFRESH_TOKEN",
        token_url="https://www.linkedin.com/oauth/v2/accessToken", auth_style="body",
        default_lifetime=5184000,
        auth_url="https://www.linkedin.com/oauth/v2/authorization",
        auth_scope="openid profile w_member_social",
        docs="https://www.linkedin.com/developers/tools/oauth",
    ),
    "x": _p(
        key="x", label="X / Twitter", kind="oauth2",
        client_id_env="X_CLIENT_ID", client_secret_env="X_CLIENT_SECRET",
        access_secret="X_ACCESS_TOKEN", refresh_secret="X_REFRESH_TOKEN",
        token_url="https://api.twitter.com/2/oauth2/token", auth_style="basic",
        default_lifetime=7200,
        auth_url="https://twitter.com/i/oauth2/authorize",
        auth_scope="tweet.read tweet.write users.read offline.access",
        auth_extra={"code_challenge_method": "S256"},  # PKCE challenge added in authorize.py
        docs="https://developer.x.com/en/docs/authentication/oauth-2-0",
    ),
    "tiktok": _p(
        key="tiktok", label="TikTok", kind="oauth2",
        client_id_env="TIKTOK_CLIENT_KEY", client_secret_env="TIKTOK_CLIENT_SECRET",
        access_secret="TIKTOK_ACCESS_TOKEN", refresh_secret="TIKTOK_REFRESH_TOKEN",
        token_url="https://open.tiktokapis.com/v2/oauth/token/", auth_style="body",
        extra_body={"client_key": os.environ.get("TIKTOK_CLIENT_KEY", "")},
        default_lifetime=86400,
        auth_url="https://www.tiktok.com/v2/auth/authorize/",
        auth_scope="video.publish,video.list,user.info.basic",
        docs="https://developers.tiktok.com/doc/oauth-user-access-token-management/",
    ),
}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
_TOKEN_PATTERNS = (
    re.compile(r"\b(?:EAAC|EAA)[A-Za-z0-9]{20,}"),   # Meta
    re.compile(r"\bya29\.[A-Za-z0-9._-]{10,}"),      # Google
    re.compile(r"\bATSRT[A-Za-z0-9._-]{10,}"),      # Pinterest
)


def redact(text: str) -> str:
    """Keep provider error messages readable, but never leak a token."""
    s = str(text or "")[:400]
    for pattern in _TOKEN_PATTERNS:
        s = pattern.sub("<redacted>", s)
    s = re.sub(r"(?i)(access_token|refresh_token|client_secret)=([^\s&]+)",
               r"\1=<redacted>", s)
    return s


def _error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return redact(response.text)
    if isinstance(payload, dict):
        err = payload.get("error") or {}
        if isinstance(err, dict):
            msg = err.get("message") or err.get("error") or payload.get("message")
        else:
            msg = err
        code = payload.get("error_code") or err.get("code") if isinstance(err, dict) else payload.get("error_code")
        return redact(f"{msg or 'request rejected'}" + (f" (code {code})" if code else ""))
    return "request rejected"


def _post_token(spec: Provider, creds: dict) -> dict:
    body = dict(spec.extra_body)
    body.update({
        "grant_type": "refresh_token",
        "refresh_token": creds["refresh_token"],
    })
    headers = {"Accept": "application/json"}
    if spec.auth_style == "basic":
        raw = f"{creds['client_id']}:{creds['client_secret']}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    else:
        body.update({
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
        })
    if spec.key == "tiktok":
        body["client_key"] = creds["client_id"]
    response = requests.post(spec.token_url, data=body, headers=headers, timeout=TIMEOUT)
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {_error_message(response)}")
    payload = response.json()
    if not payload.get("access_token"):
        raise RuntimeError("no access_token in provider response")
    return payload


def _refresh_meta(creds: dict) -> dict:
    """Meta has no refresh_token: exchanging a still-valid long-lived token
    again returns a new one with a fresh ~60 day lifetime."""
    response = requests.get(
        f"https://graph.facebook.com/{META_GRAPH_VERSION}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "fb_exchange_token": creds["access_token"],
        },
        timeout=TIMEOUT,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {_error_message(response)}")
    payload = response.json()
    if not payload.get("access_token"):
        raise RuntimeError("no access_token in provider response")
    return payload


def refresh(spec: Provider, creds: dict) -> dict:
    """Return {'access_token', 'refresh_token'?, 'expires_at', 'lifetime'}."""
    payload = _refresh_meta(creds) if spec.kind == "meta" else _post_token(spec, creds)
    lifetime = int(payload.get("expires_in") or spec.default_lifetime)
    expires_at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=lifetime)).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")
    result = {
        "access_token": payload["access_token"],
        "expires_at": expires_at,
        "lifetime": lifetime,
    }
    if spec.refresh_secret and payload.get("refresh_token"):
        result["refresh_token"] = payload["refresh_token"]
    return result


def probe_meta_expiry(spec: Provider, creds: dict) -> Optional[int]:
    """Return the real Unix expiry from Graph's debug_token, if available.

    This catches a token that was revoked early (password change, permission
    removal) even when our local expiry timestamp is still in the future.

    Returns -1 for an invalid token, 0 for a token that never expires,
    otherwise the Unix expiry timestamp.
    """
    if spec.kind != "meta":
        return None
    try:
        response = requests.get(
            f"https://graph.facebook.com/{META_GRAPH_VERSION}/debug_token",
            params={
                "input_token": creds["access_token"],
                "access_token": f"{creds['client_id']}|{creds['client_secret']}",
            },
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return None
        data = (response.json() or {}).get("data") or {}
        if not data.get("is_valid", True):
            return -1
        # Graph returns expires_at=0 for tokens that never expire (e.g. some
        # Page/system-user tokens) — that is healthy, not invalid.
        return data.get("expires_at", 0) or 0
    except Exception:  # noqa: BLE001 — probing is best-effort, never fatal
        return None
