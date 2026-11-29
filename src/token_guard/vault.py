"""Write refreshed tokens back into GitHub Actions Secrets.

The built-in GITHUB_TOKEN has no 'secrets: write' permission, so this uses an
optional fine-grained PAT (secret `TOKEN_GUARD_PAT`). Values are encrypted with
the repository's libsodium public key before they go over the wire — GitHub
never receives a plaintext secret from this code.

When the PAT is missing the guard runs in read-only mode: it still checks every
provider and emails the report, but it will not attempt a refresh it cannot
persist (a refreshed token that is not saved would invalidate the old one).
"""
from __future__ import annotations

import base64
import os

import requests

API = "https://api.github.com"
TIMEOUT = 30


class Vault:
    def __init__(self, repo: str | None = None, token: str | None = None):
        self.repo = repo or os.environ.get("GITHUB_REPOSITORY", "")
        self.token = (token if token is not None else os.environ.get("TOKEN_GUARD_PAT", "")).strip()
        self._key = None

    @property
    def configured(self) -> bool:
        return bool(self.repo and self.token and "/" in self.repo)

    def _headers(self) -> dict:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2026-03-10",
        }

    def _public_key(self) -> tuple[str, str]:
        if self._key is None:
            owner, name = self.repo.split("/", 1)
            r = requests.get(
                f"{API}/repos/{owner}/{name}/actions/secrets/public-key",
                headers=self._headers(), timeout=TIMEOUT,
            )
            r.raise_for_status()
            payload = r.json()
            self._key = (payload["key_id"], payload["key"])
        return self._key

    @staticmethod
    def _encrypt(value: str, public_key: str) -> str:
        try:
            from nacl import encoding, public
        except ImportError as exc:  # pragma: no cover - dependency is in requirements.txt
            raise RuntimeError("PyNaCl is required to update secrets (pip install -r requirements.txt)") from exc
        key = public.PublicKey(public_key.encode("utf-8"), encoding.Base64Encoder())
        sealed = public.SealedBox(key)
        return base64.b64encode(sealed.encrypt(value.encode("utf-8"))).decode("ascii")

    def set_secret(self, name: str, value: str) -> str:
        """Create or update one secret. Returns 'created' / 'updated'."""
        key_id, public_key = self._public_key()
        owner, repo_name = self.repo.split("/", 1)
        r = requests.put(
            f"{API}/repos/{owner}/{repo_name}/actions/secrets/{name}",
            headers=self._headers(),
            json={"encrypted_value": self._encrypt(value, public_key), "key_id": key_id},
            timeout=TIMEOUT,
        )
        if r.status_code == 201:
            return "created"
        if r.status_code == 204:
            return "updated"
        raise RuntimeError(f"GitHub secret API HTTP {r.status_code}")

    def set_many(self, values: dict[str, str]) -> list[str]:
        """Update several secrets; returns human-readable change labels only."""
        out = []
        for name, value in values.items():
            if value:
                out.append(f"{name} {self.set_secret(name, value)}")
        return out
