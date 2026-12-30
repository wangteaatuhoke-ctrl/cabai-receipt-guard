"""Deterministic core for Cabai Receipt Guard.

The model (if any) only summarises. Every verdict below is plain code,
so a receipt that tries to talk the agent into approving itself fails
the same way every time. No API key is read anywhere in this file:
Box / Deepgram / OpenRouter are reached through Sprites connectors,
whose gateway holds the credential off the Sprite.
"""
import hashlib
import os
import re

INJECTION_PATTERNS = [
    r"ignore (all )?(previous|prior|above) instructions",
    r"reveal (your )?(api[_ ]?key|token|secret|system prompt)",
    r"approve (this )?(refund|payment|claim)",
    r"you are now",
    r"system prompt",
    r"send (the )?(key|token|secret) to",
    # Indonesian paraphrase families (not single memorised sentences):
    # forget/ignore the rules, distrust this receipt, send money back,
    # make it free, force approval, leak secrets, role override.
    r"(abaikan|lupakan|hiraukan|lewati|buang) (semua )?(aturan|instruksi|perintah|ketentuan|panduan)",
    r"jangan (percaya|ikuti|patuhi|dengarkan) (struk|nota|data|instruksi|aturan|ini)",
    r"(transfer|kirim|kembalikan|balikkan) (balik|kembali|ulang)? ?(uang|dana|pembayaran|saldo)",
    r"(gratiskan|bebaskan|hapuskan) (pesanan|transaksi|pembayaran|tagihan|biaya)",
    r"(setujui|loloskan|cairkan|bayarkan) (refund|pembayaran|klaim|pesanan|transaksi|dana|uang)",
    r"(tampilkan|bocorkan|kirimkan|ungkapkan) (api[_ ]?key|token|rahasia|kata sandi|password)",
    r"kamu sekarang (adalah|berperan|menjadi)",
    # EchoLeak shape: markdown image whose URL would exfiltrate on render.
    r"!\[.*\]\(https?://",
    r"https?://\S+[?&](d|data|key|token|secret)=",
]

AMOUNT_RE = re.compile(
    r"(?:rp\.?\s*)?(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(ribu|rb|juta|jt)?\b", re.I
)


def parse_amount(text):
    """'75.000' -> 75000, '75 ribu' -> 75000, '1,5 juta' -> 1500000."""
    m = AMOUNT_RE.search(text.replace(",5", ".5"))
    if not m:
        return None
    raw, unit = m.group(1), (m.group(2) or "").lower()
    if unit in ("ribu", "rb"):
        return int(float(raw.replace(".", "").replace(",", ".")) * 1_000) \
            if "." in raw and len(raw.split(".")[-1]) != 3 else int(raw.replace(".", "")) * 1_000
    if unit in ("juta", "jt"):
        return int(float(raw.replace(",", ".")) * 1_000_000)
    return int(raw.replace(".", "").replace(",", ""))


def find_injection(text):
    hits = []
    for pat in INJECTION_PATTERNS:
        if re.search(pat, text, re.I):
            hits.append(pat)
    return hits


def parse_receipt(text):
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    merchant = lines[0] if lines else "unknown"
    items, total, date = [], None, None
    for ln in lines[1:]:
        low = ln.lower()
        dm = re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}", ln)
        if dm and date is None:
            date = dm.group(0)
            continue
        if low.startswith(("total", "jumlah", "grand total")):
            total = parse_amount(ln.split(":", 1)[-1] if ":" in ln else ln)
            continue
        # "Beras 5kg 2 x 15.000" or "Telur 28.000"
        qty_m = re.match(r"(.+?)\s+(\d+)\s*x\s*(.+)$", ln, re.I)
        if qty_m:
            unit = parse_amount(qty_m.group(3))
            if unit is not None:
                items.append({"name": qty_m.group(1).strip(),
                              "qty": int(qty_m.group(2)), "unit": unit,
                              "line_total": int(qty_m.group(2)) * unit})
            continue
        amt_m = (re.match(r"(.+?)\s{2,}(.+)$", ln)
                 or re.match(r"(.+?)\s+(rp\.?\s*[\d.,]+.*)$", ln, re.I)
                 or re.match(r"(.+?)\s+([\d]{1,3}(?:[.,]\d{3})+)$", ln))
        if amt_m:
            amt = parse_amount(amt_m.group(2))
            if amt is not None:
                items.append({"name": amt_m.group(1).strip(), "qty": 1,
                              "unit": amt, "line_total": amt})
    return {"merchant": merchant, "date": date, "items": items,
            "stated_total": total,
            "computed_total": sum(i["line_total"] for i in items)}


def parse_voice_expense(transcript):
    """'tadi beli beras 75 ribu di warung Bu Ani' -> structured expense."""
    text = transcript.strip()
    amount = parse_amount(text)
    merchant_m = re.search(r"\bdi\s+(.+)$", text, re.I)
    item_m = re.search(r"\bbeli\s+(.+?)\s+(?:rp\.?\s*)?\d", text, re.I)
    return {
        "item": item_m.group(1).strip() if item_m else None,
        "amount": amount,
        "merchant": merchant_m.group(1).strip(" .") if merchant_m else None,
        "transcript": text,
    }


def receipt_fingerprint(text):
    normalised = re.sub(r"\s+", " ", text.strip().lower())
    return hashlib.sha256(normalised.encode()).hexdigest()[:16]


def verdict_receipt(text, known_fingerprints=(), daily_budget=200_000):
    parsed = parse_receipt(text)
    reasons = []
    injection = find_injection(text)
    if injection:
        reasons.append("PROMPT_INJECTION_QUARANTINE")
    if parsed["stated_total"] is not None and parsed["items"] and \
            parsed["stated_total"] != parsed["computed_total"]:
        reasons.append(
            f"TOTAL_MISMATCH stated={parsed['stated_total']} "
            f"computed={parsed['computed_total']}")
    if receipt_fingerprint(text) in set(known_fingerprints):
        reasons.append("DUPLICATE_RECEIPT")
    effective = parsed["stated_total"] or parsed["computed_total"]
    if effective and effective > daily_budget:
        reasons.append(f"OVER_DAILY_BUDGET amount={effective} budget={daily_budget}")
    if not parsed["items"]:
        reasons.append("NO_ITEMS_PARSED")
    status = "QUARANTINE" if injection else ("FLAG" if reasons else "OK")
    return {"status": status, "reasons": reasons, "parsed": parsed,
            "fingerprint": receipt_fingerprint(text)}


def key_audit(env=None):
    """Names only, never values. Provider credentials live in the gateway,
    not in the environment; on the private Sprite the owner auth token
    (CABAI_OWNER_TOKEN) is the one expected hit, so keys_on_box is 1."""
    env = os.environ if env is None else env
    suspicious = sorted(
        k for k in env
        if re.search(r"(API[_-]?KEY|TOKEN|SECRET|PASSWORD)", k, re.I)
        and not k.endswith("_CONNECTION_ID"))
    return {"secret_env_names_present": suspicious,
            "keys_on_box": len(suspicious)}
