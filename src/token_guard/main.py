"""Weekly token health check + refresh orchestrator.

Run locally:
    python -m src.token_guard.main

Run in Actions: .github/workflows/token-guard.yml (Monday 04:00 UTC).
The workflow later calls `python -m src.token_guard.notify` to send exactly one
heartbeat email — success or failure.
"""
from __future__ import annotations

import datetime as dt
import html
import os
import sys

from . import providers, state as store
from .providers import PROVIDERS
from .vault import Vault

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DIGEST_TXT = os.environ.get("TOKEN_DIGEST_PATH", os.path.join(ROOT, "reports", "token_guard_digest.txt"))
DIGEST_HTML = os.environ.get("TOKEN_DIGEST_HTML_PATH", os.path.join(ROOT, "reports", "token_guard_digest.html"))
DASHBOARD_URL = os.environ.get(
    "DASHBOARD_URL", "https://kshvchvr-gif.github.io/seo-doctor-agent/"
)
REPO_URL = os.environ.get(
    "REPO_URL", "https://github.com/kshvchvr-gif/seo-doctor-agent"
)

STATUS_ICON = {
    "ok": "✅", "refreshed": "🔄", "action_needed": "🚨",
    "blocked": "⚠️", "not_configured": "⚪", "unknown": "❔",
}


def _window_days() -> int:
    try:
        return max(1, int(os.environ.get("TOKEN_REFRESH_WINDOW_DAYS", "7")))
    except ValueError:
        return 7


def check_all(window_days: int | None = None) -> tuple[dict, list[dict]]:
    window = window_days or _window_days()
    now = store.now_utc()
    old = store.load()
    data = {
        "schema": store.SCHEMA,
        "last_check": store.iso(now),
        "providers": dict(old.get("providers") or {}),
        "history": list(old.get("history") or []),
    }
    vault = Vault()
    results = []

    for key, spec in PROVIDERS.items():
        record = dict(store.blank_record())
        record.update(data["providers"].get(key) or {})
        creds = spec.credentials()

        if not spec.is_configured(creds):
            record.update(status="not_configured", last_check=store.iso(now),
                          message="credentials not set — skipped",
                          reauth_url=spec.auth_link(creds))
            data["providers"][key] = record
            results.append({"key": key, "label": spec.label, **record})
            continue

        redacted_link = spec.auth_link(creds)
        record["reauth_url"] = redacted_link or (
            spec.docs if spec.kind == "meta_page" else ""
        )

        # A Page token (autopublish2's FB_PAGE_TOKEN) has no refresh endpoint:
        # validate it and alert if revoked. Never attempt a fake refresh.
        if spec.kind == "meta_page":
            probe = providers.probe_meta_page(spec, creds)
            record.update(last_check=store.iso(now), last_error=None,
                          never_expires=True, expires_at=None, days_left=None)
            if probe["ok"]:
                record.update(status="ok", message=probe["message"])
            else:
                record.update(
                    status="action_needed", last_error=probe["message"],
                    message=f"Page token invalid — reissue it: {probe['message']}",
                )
            data["providers"][key] = record
            results.append({"key": key, "label": spec.label, **record})
            continue

        # Meta publishes the real expiry; use it to catch early revocation.
        forced = False
        if spec.kind == "meta":
            real_expiry = providers.probe_meta_expiry(spec, creds)
            if real_expiry is not None:
                if real_expiry < 0:
                    forced = True
                    record["message"] = "Graph reports token as invalid"
                elif real_expiry == 0:
                    record["never_expires"] = True
                    record["expires_at"] = None
                    record["message"] = "token does not expire"
                else:
                    record["never_expires"] = False
                    record["expires_at"] = dt.datetime.fromtimestamp(
                        real_expiry, tz=dt.timezone.utc
                    ).isoformat(timespec="seconds").replace("+00:00", "Z")

        need, reason = store.needs_refresh(record, window, now)
        if forced:
            need = True
        record["days_left"] = _days_left(record.get("expires_at"), now)
        record["last_check"] = store.iso(now)
        record["last_error"] = None

        if not need:
            record["status"] = "ok"
            record["message"] = reason
            data["providers"][key] = record
            results.append({"key": key, "label": spec.label, **record})
            continue

        # A refresh that cannot be written back would kill the working token.
        if not vault.configured:
            record["status"] = "blocked"
            record["message"] = (reason + "; set TOKEN_GUARD_PAT to enable "
                                 "automatic refresh (read-only mode now)")
            data["providers"][key] = record
            results.append({"key": key, "label": spec.label, **record})
            continue

        try:
            fresh = providers.refresh(spec, creds)
            updates = {spec.access_secret: fresh["access_token"]}
            if spec.refresh_secret and fresh.get("refresh_token"):
                updates[spec.refresh_secret] = fresh["refresh_token"]
            changes = vault.set_many(updates)
            record.update(
                status="refreshed",
                never_expires=False,
                expires_at=fresh["expires_at"],
                lifetime_days=round(fresh["lifetime"] / 86400, 2),
                days_left=round(fresh["lifetime"] / 86400, 2),
                last_refresh=store.iso(now),
                refresh_count=int(record.get("refresh_count") or 0) + 1,
                message=f"{reason}; rotated: {', '.join(changes)}",
            )
        except Exception as exc:  # noqa: BLE001 — one provider must not kill the run
            record.update(
                status="action_needed",
                last_error=providers.redact(exc),
                message=f"{reason}; refresh failed: {providers.redact(exc)}",
            )

        data["providers"][key] = record
        results.append({"key": key, "label": spec.label, **record})

    store.append_history(data, results)
    data["last_check"] = store.iso(now)
    store.save(data)
    return data, results


def _days_left(expires_at: str | None, now: dt.datetime) -> float | None:
    expiry = store.parse(expires_at)
    if not expiry:
        return None
    return round((expiry - now).total_seconds() / 86400, 1)


# --------------------------------------------------------------------------- #
# digest
# --------------------------------------------------------------------------- #
def build_digest(results: list[dict], data: dict) -> tuple[str, str, str]:
    counter = {}
    for row in results:
        counter[row["status"]] = counter.get(row["status"], 0) + 1
    refreshed = counter.get("refreshed", 0)
    urgent = counter.get("action_needed", 0) + counter.get("blocked", 0)
    if urgent:
        subject = f"🚨 Token Guard — {urgent} need action, {refreshed} refreshed"
    elif refreshed:
        subject = f"🔄 Token Guard — {refreshed} token(s) refreshed"
    else:
        subject = f"🔑 Token Guard — all tokens healthy"

    lines = [
        "TOKEN GUARD — weekly OAuth check",
        f"Checked: {data.get('last_check') or '-'}",
        f"Refreshed: {refreshed} · Need action: {urgent} · "
        f"Healthy: {counter.get('ok', 0)} · Not configured: {counter.get('not_configured', 0)}",
        "",
    ]
    for row in results:
        icon = STATUS_ICON.get(row["status"], "•")
        days = row.get("days_left")
        days_txt = f"{days}d left" if isinstance(days, (int, float)) else "—"
        lines.append(f"{icon} {row['label']:<22} {row['status']:<15} {days_txt}")
        if row.get("message"):
            lines.append(f"    {row['message']}")
        if row["status"] in ("action_needed", "blocked") and row.get("reauth_url"):
            lines.append(f"    Re-authorise: {row['reauth_url']}")
    lines += [
        "",
        "Token values are never stored in the repo — only expiry/status metadata.",
        f"Dashboard: {DASHBOARD_URL}",
        f"Actions:   {REPO_URL}/actions",
        "",
        "— Yeh email har Monday aati hai. Na aaye to Actions page check karo.",
    ]
    text = "\n".join(lines)

    esc = html.escape
    trs = []
    for row in results:
        days = row.get("days_left")
        days_txt = f"{days}d" if isinstance(days, (int, float)) else "—"
        note = esc(str(row.get("message") or ""))
        if row["status"] in ("action_needed", "blocked") and row.get("reauth_url"):
            note += (f' <a href="{esc(row["reauth_url"])}">Re-authorise →</a>')
        trs.append(
            f"<tr><td>{STATUS_ICON.get(row['status'], '•')} {esc(row['label'])}</td>"
            f"<td>{esc(row['status'])}</td><td>{days_txt}</td><td>{note}</td></tr>"
        )
    html_body = f"""<!doctype html><html><body style="font-family:system-ui,Segoe UI,Roboto,sans-serif;max-width:680px;margin:0 auto;padding:16px;color:#222">
<h2>🔑 Token Guard — {esc(data.get('last_check') or '')}</h2>
<p style="color:#666">Refreshed: <b>{refreshed}</b> · Need action: <b>{urgent}</b> · Healthy: {counter.get('ok', 0)}</p>
<table style="border-collapse:collapse;width:100%;font-size:13px">
<tr><th align=left>Platform</th><th align=left>Status</th><th align=left>Valid</th><th align=left>Note</th></tr>
{''.join(trs)}
</table>
<p style="margin-top:18px"><a href="{esc(DASHBOARD_URL)}">Dashboard</a> · <a href="{esc(REPO_URL)}/actions">Actions</a></p>
<p style="color:#999;font-size:12px">Token values are never stored in this repo.</p>
</body></html>"""
    return subject, text, html_body


def write_digest(subject: str, text: str, html_body: str) -> None:
    for path, body in ((DIGEST_TXT, f"{subject}\n\n{text}"), (DIGEST_HTML, html_body)):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)


def main() -> int:
    try:
        data, results = check_all()
        subject, text, html_body = build_digest(results, data)
    except Exception as exc:  # noqa: BLE001 — the notify step still sends a heartbeat
        message = providers.redact(exc)
        subject = "🚨 Token Guard — run failed"
        text = f"Token Guard crashed: {message}\n\nOpen {REPO_URL}/actions for the log."
        html_body = f"<p>Token Guard crashed: {html.escape(message)}</p>"
        results = []
        data = {"last_check": store.iso()}
        print(f"ERROR: {message}", file=sys.stderr)
    write_digest(subject, text, html_body)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
