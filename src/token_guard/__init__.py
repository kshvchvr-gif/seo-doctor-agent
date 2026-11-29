"""Token Guard — weekly OAuth token health check + automatic refresh.

Nothing in this package writes a token value to a file, a log line or an email.
Token values live only in GitHub Actions Secrets; the committed state file keeps
expiry timestamps and status flags only.
"""
