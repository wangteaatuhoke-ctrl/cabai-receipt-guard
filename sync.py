"""Private-Sprite Box sync: read receipts, verdict, write ledger back.

Never runs on the public demo Sprite. Every step reports its real
status; nothing here claims success it did not observe.
"""
import os
import re

import connectors
from core import verdict_receipt


def find_connection(providers, name):
    if isinstance(providers, dict):
        for c in providers.get("connections", []):
            if isinstance(c, dict) and c.get("provider") == name:
                return c.get("id")
    text = str(providers)
    m = re.search(rf"{name}[^a-z0-9_]{{0,40}}(conn_[a-z0-9]+)", text, re.I)
    return m.group(1) if m else None


def sync_box(ledger):
    base, providers = connectors.discover()
    if not base:
        return {"ok": False, "stage": "discover",
                "error": "no Sprites gateway reachable (not on a Sprite?)"}
    conn = os.environ.get("CABAI_BOX_CONNECTION_ID") or \
        find_connection(providers, "box")
    if not conn:
        return {"ok": False, "stage": "connector",
                "error": "Box connector not granted to this Sprite"}
    # Resolve Cabai/Inbox by name; receipts live there, not in root.
    def child_folder(parent_id, name):
        st, lst = connectors.box_list_folder(base, conn, parent_id)
        if st != 200 or not isinstance(lst, dict):
            return None
        for e in lst.get("entries", []):
            if e.get("type") == "folder" and e.get("name") == name:
                return e["id"]
        return None
    cabai_id = child_folder("0", "Cabai")
    inbox_id = child_folder(cabai_id, "Inbox") if cabai_id else None
    if not inbox_id:
        return {"ok": False, "stage": "folder",
                "error": "Cabai/Inbox folder not found in Box"}
    status, listing = connectors.box_list_folder(base, conn, inbox_id)
    if status != 200:
        return {"ok": False, "stage": "list", "status": status,
                "error": str(listing)[:300]}
    entries = listing.get("entries", []) if isinstance(listing, dict) else []
    checked = []
    for e in entries:
        if e.get("type") != "file" or not e.get("name", "").endswith(".txt"):
            continue
        st, content = connectors.box_download(base, conn, e["id"])
        if st != 200 or not isinstance(content, str):
            checked.append({"file": e["name"], "error": f"download {st}"})
            continue
        v = verdict_receipt(content, known_fingerprints=ledger.fingerprints())
        ledger.record(v)
        checked.append({"file": e["name"], "status": v["status"],
                        "reasons": v["reasons"]})
    # Existing ledger -> upload a new version, never a 409 name clash.
    existing_id = None
    st, lst = connectors.box_list_folder(base, conn, cabai_id)
    if st == 200 and isinstance(lst, dict):
        for e in lst.get("entries", []):
            if e.get("type") == "file" and e.get("name") == "cabai-ledger.md":
                existing_id = e["id"]
    up_status, up_body = connectors.box_upload_text(
        base, conn, "cabai-ledger.md", ledger.report_markdown(),
        folder_id=cabai_id, existing_file_id=existing_id)
    return {"ok": up_status in (200, 201), "checked": checked,
            "upload_status": up_status, "upload": str(up_body)[:300]}
