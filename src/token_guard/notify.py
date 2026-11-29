"""One heartbeat email per Token Guard run (success *or* failure).

Reuses the SMTP helpers from src/notify.py so both pipelines share exactly the
same Gmail app-password behaviour. No SMTP secrets configured? Prints a hint
and stays green; the workflow then posts the digest as an issue comment instead,
so a GitHub-style email still reaches watchers.
"""
from __future__ import annotations

import os
import sys

from .. import notify as base_notify  # noqa: F401 - kept for a stable import path
from .main import DIGEST_HTML, DIGEST_TXT, REPO_URL, write_digest


def read_digest() -> tuple[str, str, str]:
    try:
        with open(DIGEST_TXT, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        raw = ""
    if not raw.strip():
        subject = "🚨 Token Guard — no digest produced"
        text = (f"The weekly check did not produce a digest. Open {REPO_URL}/actions "
                "for the run log.")
        write_digest(subject, text, f"<p>{text}</p>")
        return subject, text, ""
    subject, _, text = raw.partition("\n\n")
    try:
        with open(DIGEST_HTML, "r", encoding="utf-8") as f:
            html_body = f.read()
    except OSError:
        html_body = ""
    return subject.strip(), text.strip(), html_body


def main() -> int:
    subject, text, html_body = read_digest()
    if "--print" in sys.argv[1:]:
        print(text)
        return 0
    cfg = base_notify.smtp_config()
    if not cfg["configured"]:
        print("Email not configured — set SMTP_HOST, SMTP_USER, SMTP_PASS, MAIL_TO. Skipping.")
        return 0
    try:
        base_notify.send(subject, text, html_body, cfg)
        return 0
    except Exception as exc:  # noqa: BLE001 — a broken notifier must be visible
        print(f"ERROR sending email: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
