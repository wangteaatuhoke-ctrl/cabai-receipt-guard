"""SQLite ledger — survives Sprite sleep/restart on the Sprite disk."""
import json
import sqlite3
import time


class Ledger:
    def __init__(self, path="ledger.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS entries ("
            "fingerprint TEXT PRIMARY KEY, merchant TEXT, amount INTEGER,"
            "status TEXT, reasons TEXT, created_at REAL)")
        self.db.commit()

    def fingerprints(self):
        return [r[0] for r in self.db.execute("SELECT fingerprint FROM entries")]

    def record(self, verdict):
        p = verdict["parsed"]
        self.db.execute(
            "INSERT OR IGNORE INTO entries VALUES (?,?,?,?,?,?)",
            (verdict["fingerprint"], p["merchant"],
             p["stated_total"] or p["computed_total"], verdict["status"],
             json.dumps(verdict["reasons"]), time.time()))
        self.db.commit()

    def record_voice(self, expense, fingerprint):
        self.db.execute(
            "INSERT OR IGNORE INTO entries VALUES (?,?,?,?,?,?)",
            (fingerprint, expense.get("merchant"), expense.get("amount"),
             "VOICE", json.dumps([expense.get("item")]), time.time()))
        self.db.commit()

    def summary_counts(self):
        """Counts only, for the public-safe summary. No rows leave."""
        rows = list(self.db.execute(
            "SELECT status, COUNT(*) FROM entries GROUP BY status"))
        counts = {str(k): int(v) for k, v in rows}
        return {"entries_total": sum(counts.values()),
                "counts_by_status": counts}

    def report_markdown(self):
        rows = list(self.db.execute(
            "SELECT merchant, amount, status, reasons FROM entries"
            " ORDER BY created_at"))
        total_ok = sum(r[1] or 0 for r in rows if r[2] in ("OK", "VOICE"))
        lines = ["# Cabai Receipt Guard — ledger", "",
                 f"Entries: {len(rows)}  ·  Accepted total: Rp{total_ok:,}", ""]
        for merchant, amount, status, reasons in rows:
            lines.append(f"- [{status}] {merchant} — Rp{(amount or 0):,} {reasons}")
        lines += ["", "Verdicts are deterministic code. "
                  "No provider API key lives on the Sprite (only an owner auth token); Box/Deepgram/OpenRouter "
                  "are reached through Sprites connectors."]
        return "\n".join(lines) + "\n"
