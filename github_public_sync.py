"""Local-only wiring proposal: GitHub issue endpoint + public-safe sync summary.

No network call happens on import. GitHub is reached only through the
Sprites connector gateway (no Authorization header here), and only when a
caller explicitly invokes create_github_issue with a granted connection.
Public summary is strict allowlist: anything not listed never leaves.
"""
import json
import os
import re
from datetime import datetime, timezone

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SAFE_STATUSES = ("OK", "FLAG", "QUARANTINE", "VOICE")

# Fields allowed privat -> publik. Everything else is denied by default.
PUBLIC_SAFE_FIELDS = {
    "generated_at": "ISO timestamp of summary generation",
    "entries_total": "count of ledger entries, no rows",
    "counts_by_status": "counts for OK/FLAG/QUARANTINE/VOICE only",
    "box_upload_status": "HTTP status of last ledger upload to Box",
    "last_sync_at": "ISO timestamp of last private sync",
    "provider_names": "connector provider names only, no connection ids",
    "sprite_role": "public/private role label",
}
PUBLIC_DENIED_FIELDS = (
    "merchant", "amount", "amounts", "reasons", "fingerprint",
    "file", "filename", "receipt", "receipt_text", "transcript",
    "connection_id", "token", "owner_token", "ledger", "rows",
    "entries", "checked", "upload", "error",
)

def sanitize_public_summary(raw):
    """Return only allowlisted, type-checked fields from a private summary."""
    if not isinstance(raw, dict):
        raise TypeError("summary must be a dict")
    out = {}
    for field in PUBLIC_SAFE_FIELDS:
        if field not in raw:
            continue
        value = raw[field]
        if field == "counts_by_status":
            if not isinstance(value, dict):
                continue
            out[field] = {s: int(value[s]) for s in _SAFE_STATUSES
                          if isinstance(value.get(s), int)
                          and not isinstance(value.get(s), bool)
                          and 0 <= value[s] <= 10**9}
        elif field == "provider_names":
            if isinstance(value, (list, tuple)):
                out[field] = [str(v)[:40] for v in value
                              if isinstance(v, str) and re.fullmatch(r"[a-z0-9_-]+", v)]
        elif field in ("entries_total", "box_upload_status"):
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10**9:
                out[field] = value
        elif field == "sprite_role":
            if value in ("public", "private"):
                out[field] = value
        elif field in ("generated_at", "last_sync_at"):
            if isinstance(value, str):
                try:
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                    out[field] = value[:40]
                except ValueError:
                    pass
    out.setdefault("generated_at", datetime.now(timezone.utc).isoformat())
    return out

def build_issue_payload(verdict):
    """Issue text from safe verdict fields only; never receipt text/merchant."""
    if not isinstance(verdict, dict):
        verdict = {}
    status = verdict.get("status", "FLAG")
    if status not in _SAFE_STATUSES:
        status = "FLAG"
    raw_reasons = verdict.get("reasons", [])
    if not isinstance(raw_reasons, (list, tuple)):
        raw_reasons = []
    reasons = [r for r in raw_reasons
               if isinstance(r, str) and re.fullmatch(r"[a-z0-9_-]{1,40}", r)][:5]
    title = f"[Cabai] Receipt verdict: {status}"
    body = ("Deterministic verdict from Cabai Receipt Guard.\n\n"
            f"- Status: {status}\n"
            + "".join(f"- Reason: {r}\n" for r in reasons)
            + "\nReceipt text, merchant, amount and fingerprint are "
              "intentionally omitted (private Box ledger only).")
    return {"title": title, "body": body, "labels": ["cabai-receipt-guard"]}

def create_github_issue(call, gateway_base, connection_id, repo, verdict):
    """call = connectors.call-compatible; injected for local tests."""
    if not _REPO_RE.fullmatch(repo or ""):
        return 400, {"ok": False, "error": "repo must be owner/name"}
    if not gateway_base or not connection_id:
        return 502, {"ok": False, "error": "GitHub connector not granted"}
    payload = build_issue_payload(verdict)
    if ".." in repo or repo.endswith(".") or len(repo) > 100:
        return 400, {"ok": False, "error": "repo must be owner/name"}
    try:
        status, resp = call(gateway_base, "github", connection_id,
                            f"repos/{repo}/issues", method="POST", body=payload)
    except Exception:
        return 502, {"ok": False, "error": "GitHub gateway unavailable"}
    number = resp.get("number") if isinstance(resp, dict) else None
    return status, {"ok": status in (200, 201), "issue_number": number}

def handle_github_issue_endpoint(*, private, owner_ok, repo, verdict,
                                 discover, find_connection, call, environ):
    """Endpoint logic for POST /github-issue; wire in app.py do_POST.

    Private Sprite + owner token required, same gate as /sync.
    No consent/grant -> 502, never a fake success.
    """
    if not private:
        return 403, {"ok": False, "error": "private Sprite only"}
    if not owner_ok:
        return 401, {"ok": False, "error": "owner token required"}
    base, providers = discover()
    conn = environ.get("CABAI_GITHUB_CONNECTION_ID") or \
        find_connection(providers, "github")
    return create_github_issue(call, base, conn, repo, verdict)


def build_public_summary(ledger, provider_names=(), box_upload_status=None,
                         last_sync_at=None):
    """Allowlisted summary from ledger counts only; sanitize is the gate."""
    raw = dict(ledger.summary_counts())
    raw.update({"provider_names": list(provider_names),
                "sprite_role": "private"})
    if box_upload_status is not None:
        raw["box_upload_status"] = box_upload_status
    if last_sync_at is not None:
        raw["last_sync_at"] = last_sync_at
    return sanitize_public_summary(raw)

def write_summary_file(path, summary):
    """Write sanitized summary atomically; returns what was written."""
    clean = sanitize_public_summary(summary)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    return clean

def load_summary_file(path):
    """Load + re-sanitize: a poisoned file still cannot leak fields."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    return sanitize_public_summary(raw)
