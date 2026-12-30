"""Sprites connector gateway client.

Calls carry NO Authorization header: the gateway identifies the Sprite
from Fly.io's own identity and attaches the stored credential itself.
That is the whole point of Hack-mas — the key never enters the Sprite,
so code the agent runs (or a receipt that tricks it) cannot leak it.

Docs: https://docs.fly.io/sprites/concepts/connectors
  Sprites 2 gateway: http://sprite.internal/v1/gateway
  Sprites 1 gateway: https://api.sprites.dev/v1/gateway
Discovery: GET <gateway>/list  (or `sprite-env connectors find <provider>`)
"""
import json
import urllib.request
import urllib.error

GATEWAYS = ["http://sprite.internal/v1/gateway",
            "https://api.sprites.dev/v1/gateway"]


def _request(url, method="GET", body=None, timeout=10, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Content-Type": "application/json"}
    for k, v in (headers or {}).items():
        if k.lower() != "authorization":  # gateway owns credentials
            hdrs[k] = v
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    # Deliberately no Authorization header. Ever.
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status = e.code
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw


def discover(timeout=5):
    """Return (gateway_base, providers) or (None, []) off-Sprite (local dev)."""
    for base in GATEWAYS:
        try:
            status, payload = _request(base + "/list", timeout=timeout)
            if status == 200:
                providers = payload.get("providers", payload) \
                    if isinstance(payload, dict) else payload
                return base, providers
        except (urllib.error.URLError, OSError, ValueError):
            continue
    return None, []


def call(gateway_base, provider, connection_id, path, method="GET", body=None, headers=None):
    url = f"{gateway_base}/{provider}/{connection_id}/{path.lstrip('/')}"
    return _request(url, method=method, body=body, headers=headers)


# --- Box (partner prize $1,500): read receipts, write the ledger back ---
# Upload path through the gateway is upload/files/content (not
# 2.0/files/content), attributes part before the file part — learned
# from the Hacksgiving Box connector thread on community.fly.io.
def box_list_folder(gateway_base, connection_id, folder_id="0"):
    return call(gateway_base, "box", connection_id,
                f"2.0/folders/{folder_id}/items")


def box_download(gateway_base, connection_id, file_id):
    return call(gateway_base, "box", connection_id,
                f"2.0/files/{file_id}/content")


# --- Deepgram (partner): Indonesian voice expense in, spoken reply out ---
def deepgram_transcribe(gateway_base, connection_id, audio_url,
                        language="id"):
    return call(gateway_base, "deepgram", connection_id,
                f"v1/listen?model=nova-3&language={language}&smart_format=true",
                method="POST", body={"url": audio_url})


# --- OpenRouter (optional summary only; verdicts stay deterministic) ---
# Hard allowlist: :free models only, so a runaway agent cannot spend.
FREE_MODEL_SUFFIX = ":free"


def openrouter_summarise(gateway_base, connection_id, model, prompt):
    if not model.endswith(FREE_MODEL_SUFFIX):
        raise ValueError(f"refusing non-free model: {model}")
    return call(gateway_base, "openrouter", connection_id,
                "v1/chat/completions", method="POST",
                body={"model": model,
                      "messages": [{"role": "user", "content": prompt}],
                      "max_tokens": 200})


def box_upload_text(gateway_base, connection_id, name, text, folder_id="0", existing_file_id=None):
    """Multipart upload; attributes part BEFORE file part (gateway rule)."""
    import uuid
    boundary = "cabai" + uuid.uuid4().hex
    attrs = json.dumps({"name": name, "parent": {"id": folder_id}})
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; "
        f'name="attributes"\r\n\r\n{attrs}\r\n'
        f"--{boundary}\r\nContent-Disposition: form-data; "
        f'name="file"; filename="{name}"\r\n'
        f"Content-Type: text/markdown\r\n\r\n{text}\r\n"
        f"--{boundary}--\r\n").encode()
    url = f"{gateway_base}/box/{connection_id}/upload/files/content"
    if existing_file_id:
        url = (f"{gateway_base}/box/{connection_id}"
               f"/upload/files/{existing_file_id}/content")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def deepgram_transcribe_bytes(gateway_base, connection_id, audio,
                              content_type="audio/wav", language="id"):
    """Raw audio bytes to Deepgram through the gateway, no key here."""
    url = (f"{gateway_base}/deepgram/{connection_id}/v1/listen"
           f"?model=nova-3&language={language}&smart_format=true")
    req = urllib.request.Request(url, data=audio, method="POST",
                                 headers={"Content-Type": content_type})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8", "replace"))


# --- GitHub (OAuth connector, no key): quarantine report as an issue ---
def github_create_issue(gateway_base, connection_id, repo, title, body):
    """repo is 'owner/name'. Only ever called from the private Sprite
    behind the owner token; the OAuth token stays in the gateway."""
    return call(gateway_base, "github", connection_id,
                f"repos/{repo}/issues", method="POST",
                body={"title": title, "body": body})
