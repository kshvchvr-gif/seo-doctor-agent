"""Seed Token Guard GitHub Secrets from a local autopublish2 .env file.

Never prints a value — only source key, target secret name, and status.

Safe preview (no writes):
    python -m src.token_guard.seed_from_env --dry-run

Actually write (needs a *new* fine-grained PAT with Secrets read+write):
    TOKEN_GUARD_PAT='...' python -m src.token_guard.seed_from_env --write
    # or put TOKEN_GUARD_PAT in the .env file and omit the environment variable

The PAT is also stored as the TOKEN_GUARD_PAT secret, so future weekly runs can
rotate tokens by themselves. The revoked GITHUB_TOKEN from autopublish2 is never
copied.
"""
from __future__ import annotations

import argparse
import os
import sys

from .providers import Provider, redact
from .vault import Vault

# Always target the SEO repo, never the GITHUB_REPO value from autopublish2.
TARGET_REPO = "kshvchvr-gif/seo-doctor-agent"
DEFAULT_ENV_PATH = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "autopublish2", ".env"
))

# local .env key -> GitHub Secret name used by the Token Guard workflow
SECRET_MAP = {
    "YT_CLIENT_ID": "GOOGLE_CLIENT_ID",
    "YT_CLIENT_SECRET": "GOOGLE_CLIENT_SECRET",
    "YT_REFRESH_TOKEN": "GOOGLE_REFRESH_TOKEN",
    "FB_PAGE_ID": "META_PAGE_ID",
    "FB_PAGE_TOKEN": "META_PAGE_TOKEN",
}

# Copied only if the user already has them in the local file.
OPTIONAL_MAP = {
    "SMTP_HOST": "SMTP_HOST",
    "SMTP_PORT": "SMTP_PORT",
    "SMTP_USER": "SMTP_USER",
    "SMTP_PASS": "SMTP_PASS",
    "MAIL_TO": "MAIL_TO",
    "MAIL_FROM": "MAIL_FROM",
}


def read_env(path: str) -> dict[str, str]:
    """Minimal .env reader: KEY=value or export KEY=value, # comments ignored."""
    values: dict[str, str] = {}
    if not os.path.isfile(path):
        return values
    with open(path, encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip().strip('"').strip("'")
            if key.strip():
                values[key.strip()] = value
    return values


def resolve_pat(values: dict[str, str]) -> str:
    """Prefer the shell environment; fall back to the .env file."""
    return (os.environ.get("TOKEN_GUARD_PAT", "").strip()
            or values.get("TOKEN_GUARD_PAT", "").strip())


def build_plan(values: dict[str, str], pat: str) -> list[tuple[str, str, str]]:
    """Return (source key, target secret, status) triples — no values."""
    plan: list[tuple[str, str, str]] = []
    if pat:
        plan.append(("TOKEN_GUARD_PAT", "TOKEN_GUARD_PAT", "ready"))
    else:
        plan.append(("TOKEN_GUARD_PAT", "TOKEN_GUARD_PAT", "skip (PAT missing)"))

    for source, target in {**SECRET_MAP, **OPTIONAL_MAP}.items():
        value = values.get(source, "")
        if not value:
            plan.append((source, target, "skip (not present)"))
        elif not Provider._usable(value):
            plan.append((source, target, "skip (placeholder)"))
        else:
            plan.append((source, target, "ready"))
    return plan


def _value_for(source: str, values: dict[str, str], pat: str) -> str:
    return pat if source == "TOKEN_GUARD_PAT" else values.get(source, "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", default=DEFAULT_ENV_PATH, help="local .env file to read")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", TARGET_REPO),
                        help="GitHub repo whose Secrets are updated")
    parser.add_argument("--dry-run", action="store_true", help="print the plan only (default)")
    parser.add_argument("--write", action="store_true", help="actually write the secrets")
    args = parser.parse_args(argv)

    if args.write and args.dry_run:
        parser.error("choose either --write or --dry-run")

    values = read_env(args.env)
    pat = resolve_pat(values)
    plan = build_plan(values, pat)

    print(f"Source: {args.env}")
    print(f"Target: {args.repo}")
    print(f"Mode:   {'WRITE' if args.write else 'dry-run'}")
    print("-" * 68)
    for source, target, status in plan:
        print(f"{target:<24} <- {source:<20} {status}")
    print("-" * 68)

    if not args.write:
        print("No secrets were written. Re-run with --write when the PAT is ready.")
        return 0

    if not pat:
        print("ERROR: a valid TOKEN_GUARD_PAT is required to write secrets.", file=sys.stderr)
        print("Create one with Secrets: read+write on this repo, then set it in the "
              "shell or in the local .env.", file=sys.stderr)
        return 2

    vault = Vault(repo=args.repo, token=pat)
    if not vault.configured:
        print(f"ERROR: invalid target repo '{args.repo}'.", file=sys.stderr)
        return 2

    failures = 0
    for source, target, status in plan:
        if not status == "ready":
            continue
        try:
            result = vault.set_secret(target, _value_for(source, values, pat))
            print(f"{target:<24} {result}")
        except Exception as exc:  # noqa: BLE001 — keep seeding the other secrets
            failures += 1
            print(f"{target:<24} FAILED ({redact(exc)})")

    if failures:
        print(f"{failures} secret(s) failed — check the PAT scopes.", file=sys.stderr)
        return 1
    print("Done. Token values were never printed or saved to any repo file.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
