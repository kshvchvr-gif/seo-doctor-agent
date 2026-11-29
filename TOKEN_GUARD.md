# 🔑 Token Guard — automatic social API token manager

Free, server-less add-on to the SEO Doctor Agent. Every **Monday 04:00 UTC**
(~9:30 AM IST) it checks Facebook/Instagram, YouTube, Pinterest, LinkedIn, X
and TikTok tokens, refreshes the ones that are close to expiry, writes the new
values back into GitHub Secrets, and sends **one** email with the result.

Result also appears on the dashboard: <https://kshvchvr-gif.github.io/seo-doctor-agent/#tokens>

## Reality check (important)

- OAuth providers do **not** let an app invent a new token. A human must click
  "Allow" **once** per platform. After that the refresh token can keep the
  connection alive automatically.
- If a refresh token is revoked (password change, app permission removed,
  Pinterest account inactive >60 days), no code can recreate it. Token Guard
  detects this and emails a direct **Re-authorise** link.
- Token values are **never** written to `reports/`, logs, dashboard or email.
  The committed `reports/token_health.json` contains only status + expiry.
- Meta long-lived tokens are valid ~60 days; they are refreshed through the
  Graph API before they expire. Page tokens (from `/me/accounts`) usually do
  not expire — use a long-lived **user** token here.
- The `FB_PAGE_TOKEN` used by autopublish2 is a **Page token**, not a user token.
  It has no refresh endpoint, so Token Guard only validates it with Graph and
  emails an alert if it was revoked (it cannot silently renew it).

## 1. Add the secrets

Repo → Settings → Secrets and variables → Actions → New repository secret.

| Secret | Value | Needed for |
|---|---|---|
| `TOKEN_GUARD_PAT` | Fine-grained PAT with **Secrets: read + write** on this repo (classic PAT with `repo` also works) | writing refreshed tokens back. Without it the run is **read-only** and emails a warning |
| `META_APP_ID`, `META_APP_SECRET`, `META_ACCESS_TOKEN` | Meta app + long-lived user token | Facebook + Instagram |
| `META_PAGE_ID`, `META_PAGE_TOKEN` | autopublish2 Page token (legacy `FB_PAGE_ID` / `FB_PAGE_TOKEN` names also work) | Facebook Page validity check — **checked, never refreshed** |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`, `YOUTUBE_ACCESS_TOKEN` | Google OAuth client (Desktop app or Web) | YouTube |
| `PINTEREST_APP_ID`, `PINTEREST_APP_SECRET`, `PINTEREST_REFRESH_TOKEN`, `PINTEREST_ACCESS_TOKEN` | Pinterest app credentials | Pinterest |
| `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET`, `LINKEDIN_REFRESH_TOKEN`, `LINKEDIN_ACCESS_TOKEN` | LinkedIn app credentials | LinkedIn (optional) |
| `X_CLIENT_ID`, `X_CLIENT_SECRET`, `X_REFRESH_TOKEN`, `X_ACCESS_TOKEN` | X app credentials (OAuth 2.0 + PKCE) | X (optional) |
| `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_REFRESH_TOKEN`, `TIKTOK_ACCESS_TOKEN` | TikTok developer app keys | TikTok (optional) |
| `*_REDIRECT_URI` | e.g. `http://localhost:8080/callback`, must match the app's registered redirect URI exactly | re-auth links + first consent |

`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_TO` are the **same
secrets the weekly SEO report already uses** — no new email setup needed.

Optional repository variable: `TOKEN_REFRESH_WINDOW_DAYS` (default `7`) —
refresh when fewer than N days remain.

## 2. Autopublish2 / PythonAnywhere credentials (already seeded)

The PythonAnywhere `.env` (`/home/kshvchvr/panchang/.env`) and the local
`~/autopublish2/.env` were checked read-only. The **working** values are now in
this repo's GitHub Secrets; values were encrypted with the repo public key and
never printed or written to any repo file.

| Source | GitHub Secret | Live check / outcome |
|---|---|---|
| local `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN` | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN` | ✅ Google refresh returned `200`, `expires_in=3599`; the first run also created `YOUTUBE_ACCESS_TOKEN` |
| PA `FB_PAGE_ID`, `FB_PAGE_TOKEN` | `META_PAGE_ID`, `META_PAGE_TOKEN` | ✅ Graph returned `200`; dashboard row `Facebook Page token` is healthy. The older local token (`code 190`, `subcode 460`) was **not** used |
| PA `GITHUB_TOKEN` (`repo, workflow`) | `TOKEN_GUARD_PAT` | ✅ `/user` and the secret public-key endpoint returned `200`; secret writes confirmed |
| local `GITHUB_TOKEN` | *not copied* | 🚨 `/user` returned `401` — revoked |
| PA `YT_REFRESH_TOKEN` | *not copied* | 🚨 refresh returned `400`; the local one was used instead |
| `PINTEREST_TOKEN`, `PINTEREST_BOARD_ID` | *not copied* | ⚪ placeholders (`your_...`); real Pinterest app credentials are still required |
| PA `IG_ACCESS_TOKEN` | *not copied* | ✅ valid, but the current Meta adapter needs app credentials, not a raw IG token |

To repeat a **local** seeding later:

```bash
python -m src.token_guard.seed_from_env --dry-run   # preview only
TOKEN_GUARD_PAT='<PAT>' python -m src.token_guard.seed_from_env --write
```

The tool always targets this SEO repo, skips placeholders/revoked tokens, and
accepts the old `YT_*` / `FB_*` secret names as fallbacks.

> **Email note:** this repo currently has no `SMTP_*` / `MAIL_TO` secrets, so
> the test run used the GitHub issue-comment fallback (`Token Guard — Latest`).
> Add those secrets (same ones as the SEO report) to get the real digest email.

## 3. Get the first token (one time only)

Create an OAuth app on each platform, register `http://localhost:8080/callback`
as a redirect URI, then from a local terminal in this repo:

```bash
pip install -r requirements.txt

# env vars can hold the client id/secret, or the script will ask for them
export GOOGLE_CLIENT_ID=...
export GOOGLE_CLIENT_SECRET=...
python -m src.token_guard.authorize youtube

# Pinterest / LinkedIn / X / TikTok — same pattern
python -m src.token_guard.authorize pinterest --update-secrets
```

The script opens a browser consent URL, catches the redirect on localhost,
exchanges the code and prints the secret names/values. Either paste those into
GitHub Secrets manually or use `--update-secrets` (needs `TOKEN_GUARD_PAT`).
For Meta you can also use the
[Graph API Explorer](https://developers.facebook.com/tools/explorer/) →
"Get User Access Token" → "Generate Access Token" → exchange for a long-lived
token. Nothing is saved to disk unless you pass `--update-secrets`.

For X, the script generates the required PKCE `code_challenge` automatically.

## 4. Enable the workflow

Push the code, then Actions tab → enable **Token Guard Weekly**. You can click
"Run workflow" to test immediately. The `token-health` issue label is created
automatically on the first run.

## What an email looks like

```
TOKEN GUARD — weekly OAuth check
Checked: 2026-11-30T04:00:12Z
Refreshed: 2 · Need action: 1 · Healthy: 3 · Not configured: 0

✅ Facebook + Instagram        ok           45d left
🔄 YouTube / Google            refreshed    0d left
🚨 Pinterest                   action_needed  —
    expires in 2 days; refresh failed: HTTP 400: invalid_grant (code ...)
    Re-authorise: https://www.pinterest.com/oauth/?client_id=...
```

One email arrives after **every** run (success or failure). If it stops coming,
the pipeline itself is broken — check the Actions page. If SMTP is not set, the
digest is posted as a comment on the rolling GitHub issue instead, which still
triggers GitHub's own email.

## Platform notes / token lifetimes

| Platform | Access token | Refresh token | Rotates on refresh? |
|---|---|---|---|
| Meta (FB/IG) | ~60 days (long-lived user token) | none — re-exchange the current token | new access token each time |
| Google/YouTube | 1 hour | long-lived until revoked | no |
| Pinterest | 30 days | 60 days, renewed on each refresh | yes — old refresh token dies |
| LinkedIn | ~60 days | long-lived | sometimes |
| X | 2 hours | long-lived, rotates | yes |
| TikTok | 24 hours | long-lived, rotates | yes |

Rotating refresh tokens are written back together with the new access token, so
the next weekly run never uses a dead token.

## Troubleshooting

- **All rows say `not_configured`** → the secrets are not passed to the
  workflow (check spelling), or the platform is optional and deliberately left
  blank.
- **All rows say `blocked`** → `TOKEN_GUARD_PAT` missing or lacks secret-write
  permission. No refresh is attempted in this mode on purpose.
- **`invalid_grant` / `code 190`** → re-authorise via the link in the email.
- **Email missing** → SMTP secrets invalid (the notify step fails loudly), or
  the workflow is disabled. Look at `reports/token_guard_digest.txt` in the repo.

## Adding another platform

Add one `Provider(...)` entry to `src/token_guard/providers.py`, add its secrets
to `.github/workflows/token-guard.yml`, and document the secret names here.
The check/refresh/email/dashboard code is generic and needs no change.
