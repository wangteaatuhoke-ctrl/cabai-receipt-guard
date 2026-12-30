"""Pinecone semantic memory of redacted receipt features.

Only synthetic feature text leaves the private Sprite: verdict status,
sanitized reason codes, coarse amount band, item-count band, coarse
item categories and hour bucket. Never merchant, exact amount,
fingerprint, item names or receipt text. The Pinecone key stays in
the Sprites connector gateway; calls carry no Authorization header.
"""
import hashlib
import math
import re

INDEX_NAME = "cabai-receipt-memory"
NAMESPACE = "receipts"
EMBED_MODEL = "llama-text-embed-v2"  # index schema embed model, 1024 cosine
API_VERSION = "2026-10"
DOC_HEADERS = {"X-Pinecone-Api-Version": API_VERSION}
REASON_RE = re.compile(r"^[a-z0-9_]{1,48}$")
STATUS_ENUM = ("OK", "FLAG", "QUARANTINE")
# Internal reason codes produced by core.verdict_receipt only. Anything
# else (including a poisoned verdict dict) is dropped, never forwarded.
REASON_ALLOWLIST = frozenset({
    "prompt_injection_quarantine",
    "total_mismatch",
    "duplicate_receipt",
    "over_daily_budget",
    "no_items_parsed",
})
DEFAULT_DIMENSION = 1024  # multilingual-e5-large index dimension


def sanitize_status(value):
    """Force status into the verdict enum; anything else is unknown."""
    status = str(value or "").strip().upper()
    return status if status in STATUS_ENUM else "unknown"


def local_hashed_vector(text, dimension=DEFAULT_DIMENSION):
    """Deterministic hashed bag-of-features vector over redacted text.

    Fallback when hosted embedding is unavailable (e.g. gateway 403):
    same redacted feature text, no new data leaves. Note the vector
    space differs from hosted embeddings; payloads/metadata label the
    source so mixed-space neighbors are never claimed as semantic.
    """
    try:
        dimension = int(dimension)
    except (TypeError, ValueError):
        dimension = DEFAULT_DIMENSION
    if dimension <= 0:
        dimension = DEFAULT_DIMENSION
    vector = [0.0] * dimension
    for token in re.findall(r"[a-z0-9_]+", str(text).lower()):
        digest = hashlib.sha256(token.encode()).digest()
        idx = int.from_bytes(digest[:4], "big") % dimension
        vector[idx] += 1.0 if digest[4] % 2 == 0 else -1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]

CATEGORY_KEYWORDS = {
    "food": ("beras", "telur", "ayam", "daging", "sayur", "buah", "roti",
             "mie", "gula", "kopi", "teh", "susu", "minyak", "tepung"),
    "drink": ("air", "jus", "soda", "minuman"),
    "household": ("sabun", "deterjen", "tisu", "sampo", "pasta", "sikat"),
    "transport": ("bensin", "parkir", "tol", "ojek", "taksi", "bus"),
    "health": ("obat", "vitamin", "masker", "apotek"),
    "office": ("kertas", "tinta", "pulpen", "buku", "map"),
}


def amount_band(amount):
    if isinstance(amount, bool):
        return "unknown"
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(amount) or amount <= 0:
        return "unknown"
    for limit, label in [(50_000, "under_50k"), (100_000, "50k_100k"),
                         (200_000, "100k_200k"), (500_000, "200k_500k")]:
        if amount <= limit:
            return label
    return "over_500k"


def item_categories(items):
    cats = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).lower()
        matched = [c for c, words in CATEGORY_KEYWORDS.items()
                   if any(w in name for w in words)]
        cats.update(matched or ["other"])
    return sorted(cats) or ["other"]


def reason_codes(verdict):
    codes = []
    reasons = verdict.get("reasons", []) if isinstance(verdict, dict) else []
    if not isinstance(reasons, (list, tuple)):
        reasons = []
    for reason in reasons:
        if not isinstance(reason, str):
            continue
        code = reason.split()[0].strip().lower() if reason.split() else ""
        code = re.sub(r"[^a-z0-9_]", "_", code)
        if code in REASON_ALLOWLIST and code not in codes:
            codes.append(code)
    return codes[:8]


def build_feature_text(verdict, hour=None):
    verdict = verdict if isinstance(verdict, dict) else {}
    parsed = verdict.get("parsed", {})
    parsed = parsed if isinstance(parsed, dict) else {}
    amount = parsed.get("stated_total") or parsed.get("computed_total")
    items = parsed.get("items", [])
    items = items if isinstance(items, (list, tuple)) else []
    if isinstance(hour, bool) or not isinstance(hour, int) \
            or not 0 <= hour <= 23:
        hour_bucket = "unknown"
    else:
        hour_bucket = ("morning" if 5 <= hour < 12 else
                       "afternoon" if 12 <= hour < 18 else "evening")
    parts = [
        f"receipt verdict {sanitize_status(verdict.get('status')).lower()}",
        "reasons " + (" ".join(reason_codes(verdict)) or "none"),
        f"amount band {amount_band(amount)}",
        f"items {'few' if len(items) <= 3 else 'many' if len(items) > 8 else 'several'}",
        "categories " + " ".join(item_categories(items)),
        f"time {hour_bucket}",
    ]
    return "; ".join(parts)


def _neighbors_from(payload):
    neighbors = []
    if not isinstance(payload, dict):
        return neighbors
    matches = payload.get("matches") or payload.get("hits") or payload.get("results") or []
    if not isinstance(matches, (list, tuple)):
        return neighbors
    for match in matches[:5]:
        if not isinstance(match, dict):
            continue
        meta = match.get("metadata") or match.get("fields") or match
        meta = meta if isinstance(meta, dict) else {}
        neighbors.append({
            "id": match.get("_id") or match.get("id"),
            "score": match.get("_score", match.get("score")),
            "status": sanitize_status(meta.get("status")),
            "reason_codes": reason_codes({"reasons": meta.get("reason_codes", [])})})
    return neighbors


def handle_pinecone_memory_endpoint(*, private, owner_ok, verdict,
                                    discover, find_connection, call,
                                    environ=None, hour=None):
    if not private:
        return 403, {"ok": False, "error": "private Sprite only"}
    if not owner_ok:
        return 401, {"ok": False, "error": "owner token required"}
    verdict = verdict if isinstance(verdict, dict) else {}
    parsed = verdict.get("parsed", {})
    parsed = parsed if isinstance(parsed, dict) else {}
    environ = environ if isinstance(environ, dict) else {}
    base, providers = discover()
    conn = environ.get("CABAI_PINECONE_CONNECTION_ID") or \
        find_connection(providers, "pinecone")
    if not base or not conn:
        return 502, {"ok": False, "error": "Pinecone connector not granted"}
    index = environ.get("CABAI_PINECONE_INDEX", INDEX_NAME)
    text = build_feature_text(verdict, hour=hour)
    record_id = "receipt-" + hashlib.sha256(text.encode()).hexdigest()[:16]
    metadata = {"status": sanitize_status(verdict.get("status")),
                "reason_codes": reason_codes(verdict),
                "amount_band": amount_band(parsed.get("stated_total")
                                           or parsed.get("computed_total"))}
    # Primary: Documents API on the integrated-schema index (chunk_text
    # embedded server-side by llama-text-embed-v2, 1024 cosine).
    document = {"_id": record_id, "chunk_text": text, **metadata}
    up_status, _ = call(base, "pinecone", conn,
                        f"indexes/{index}/namespaces/{NAMESPACE}/documents/upsert", method="POST",
                        headers=DOC_HEADERS,
                        body={"documents": [document]})
    q_status, q_payload = (None, {})
    if up_status in (200, 201, 202):
        q_status, q_payload = call(
            base, "pinecone", conn, f"indexes/{index}/namespaces/{NAMESPACE}/documents/search",
            method="POST", headers=DOC_HEADERS,
            body={"top_k": 5,
                  "score_by": [{"type": "embed", "fields": ["chunk_text"],
                                "query": text}],
                  "include_fields": ["status", "reason_codes"]})
    if up_status in (200, 201, 202) and q_status in (200, 201, 202):
        return 200, {"ok": True, "index": index, "api": "documents",
                     "embed_source": "integrated_llama",
                     "feature_text": text, "upsert_status": up_status,
                     "query_status": q_status,
                     "neighbors": _neighbors_from(q_payload),
                     "note": "redacted features only; no merchant, amount, "
                             "fingerprint or receipt text sent"}
    # Fallback, declared: legacy vectors path (hosted embed, then local
    # hashed vector) if Documents API is unavailable on this index.
    doc_status = {"documents_upsert_status": up_status,
                  "documents_search_status": q_status}
    status, payload = call(base, "pinecone", conn, "inference/embed",
                           method="POST",
                           body={"model": "multilingual-e5-large",
                                 "inputs": [{"text": text}],
                                 "parameters": {"input_type": "passage",
                                                "truncate": "END"}})
    embed_source = "hosted"
    try:
        vector = payload["data"][0]["values"]
        if status not in (200, 201) or not isinstance(vector, list) or not vector:
            raise ValueError("hosted embed unavailable")
    except (KeyError, IndexError, TypeError, ValueError):
        embed_source = "local_hashed_fallback"
        vector = local_hashed_vector(text, environ.get("CABAI_PINECONE_DIM", DEFAULT_DIMENSION))
    legacy_meta = {**metadata, "embed_source": embed_source}
    up2, _ = call(base, "pinecone", conn, f"indexes/{index}/vectors/upsert",
                  method="POST",
                  body={"namespace": NAMESPACE,
                        "vectors": [{"id": record_id, "values": vector,
                                     "metadata": legacy_meta}]})
    q2, q2_payload = call(base, "pinecone", conn, f"indexes/{index}/query",
                          method="POST",
                          body={"namespace": NAMESPACE, "vector": vector,
                                "topK": 5, "includeMetadata": True})
    return 200, {"ok": up2 in (200, 201), "index": index,
                 "api": "legacy_vectors_fallback", **doc_status,
                 "embed_source": embed_source, "embed_status": status,
                 "feature_text": text, "upsert_status": up2,
                 "query_status": q2,
                 "neighbors": _neighbors_from(q2_payload),
                 "note": "Documents API unavailable, legacy fallback used; "
                         "redacted features only"}
