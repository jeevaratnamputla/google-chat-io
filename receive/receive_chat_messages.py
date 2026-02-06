
# receive/receive_chat_messages.py
import os, sys, json, time, threading, logging, subprocess
from flask import Flask, request, jsonify

# Optional JWT verification libs
import requests
import jwt
from jwt import PyJWKClient, algorithms
from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests

from typing import Optional, Dict, Any, List, Tuple

app = Flask(__name__)
log = app.logger
logging.getLogger("werkzeug").setLevel(logging.WARNING)

# ---------------- Config ----------------
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
app.logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))

# Classic (Chat interaction events) verification
CLASSIC_JWKS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/chat@system.gserviceaccount.com"
X509_URL = "https://www.googleapis.com/service_accounts/v1/metadata/x509/chat@system.gserviceaccount.com"
PROJECT_NUMBER = os.getenv("GOOGLE_CLOUD_PROJECT_NUMBER", "")  # audience for classic tokens

# Add-ons verification
ADDONS_AUDIENCE = os.getenv("ADDONS_AUDIENCE")  # e.g. "https://google-chat.sandbox.opsmx.net/chat"

# Toggle verification behavior
VERIFY_REQUESTS = os.getenv("VERIFY_REQUESTS", "true").lower() == "true"
ENFORCE_AUTH = os.getenv("ENFORCE_AUTH", "false").lower() == "true"

# Legacy/global forward settings (kept as fallback to avoid breaking other flows)
FORWARD_URL = os.getenv("FORWARD_URL")  # e.g., http://argonaut.argonaut/webhook
FORWARD_TIMEOUT = float(os.getenv("FORWARD_TIMEOUT", "10"))
FORWARD_AUTH = os.getenv("FORWARD_AUTH")  # e.g., "Bearer xxx"

# Per-space mapping file (JSON array) env var
SPACE_MAP_PATH_ENV = "google_chat_space_url_map_path"

_jwk_client = PyJWKClient(CLASSIC_JWKS_URL)

def _sanitize_headers(h):
    out = {}
    for k, v in h.items():
        if k.lower() == "authorization" and isinstance(v, str) and v.startswith("Bearer "):
            out[k] = "Bearer ***"
        else:
            out[k] = v
    return out

def _jwks_force_refresh():
    return requests.get(CLASSIC_JWKS_URL, headers={"Cache-Control": "no-cache"},
                        params={"ts": int(time.time())}, timeout=5).json()

# ---------------- Mapping file loader (per-space forwarding) ----------------

_SPACE_MAP: Optional[List[Dict[str, Any]]] = None
_SPACE_MAP_MTIME: Optional[float] = None
_SPACE_MAP_LOCK = threading.Lock()

def _load_space_map() -> Optional[List[Dict[str, Any]]]:
    """
    Load and cache the per-space forwarding map from the JSON file path given by
    env var `google_chat_space_url_map_path`. Hot-reloads if the file changes.
    The file must be a JSON array of objects like:
      {
        "google_chat_display_name": "My Space",
        "FORWARD_URL": "https://example.com/webhook",
        "FORWARD_TIMEOUT": 12,
        "FORWARD_AUTH": "Bearer abc..."
      }
    """
    global _SPACE_MAP, _SPACE_MAP_MTIME
    path = os.getenv(SPACE_MAP_PATH_ENV)
    if not path:
        return None

    try:
        st = os.stat(path)
        mtime = st.st_mtime
    except FileNotFoundError:
        log.warning("Space map file not found at %s", path)
        return None
    except Exception as e:
        log.error("Cannot stat space map file %s: %s", path, e)
        return None

    with _SPACE_MAP_LOCK:
        if _SPACE_MAP is not None and _SPACE_MAP_MTIME == mtime:
            return _SPACE_MAP

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                log.error("Space map file must be a JSON array; got %s", type(data))
                return None
            # Lightweight validation (skip bad rows, don't crash)
            valid_rows: List[Dict[str, Any]] = []
            for i, row in enumerate(data):
                if not isinstance(row, dict):
                    log.warning("Skipping non-object row %s in space map", i)
                    continue
                dn = row.get("google_chat_display_name")
                url = row.get("FORWARD_URL")
                if not dn or not isinstance(dn, str):
                    log.warning("Skipping row %s: missing/invalid google_chat_display_name", i)
                    continue
                if not url or not isinstance(url, str) or not url.startswith(("http://", "https://")):
                    log.warning("Skipping row %s: missing/invalid FORWARD_URL", i)
                    continue
                # Optional fields
                tout = row.get("FORWARD_TIMEOUT")
                if tout is not None:
                    try:
                        row["FORWARD_TIMEOUT"] = float(tout)
                    except Exception:
                        log.warning("Row %s: invalid FORWARD_TIMEOUT %r; ignoring", i, tout)
                        row.pop("FORWARD_TIMEOUT", None)
                auth = row.get("FORWARD_AUTH")
                if auth is not None and not isinstance(auth, str):
                    log.warning("Row %s: invalid FORWARD_AUTH type; ignoring", i)
                    row.pop("FORWARD_AUTH", None)

                # Normalize display name key used for matching
                row["_match_key"] = dn.strip().casefold()
                valid_rows.append(row)

            _SPACE_MAP = valid_rows
            _SPACE_MAP_MTIME = mtime
            log.info("Loaded %d per-space forward routes from %s", len(valid_rows), path)
            return _SPACE_MAP
        except Exception as e:
            log.error("Failed to load/parse space map file %s: %s", path, e)
            return None

def _lookup_forward_for_display_name(display_name: Optional[str]) -> Optional[Dict[str, Any]]:
    """Return a per-request forward config dict for the given space display name."""
    if not display_name or not isinstance(display_name, str):
        return None
    mp = _load_space_map()
    if not mp:
        return None

    key = display_name.strip().casefold()
    for row in mp:
        if row.get("_match_key") == key:
            # Build a minimal config object used by the forwarder
            return {
                "url": row["FORWARD_URL"],
                "timeout": row.get("FORWARD_TIMEOUT", FORWARD_TIMEOUT),
                "auth": row.get("FORWARD_AUTH", None),
                "matched_display_name": display_name,
            }
    return None

# ---------------- Verification ----------------

def verify_classic_request(auth_header: str):
    """Verify Chat classic interaction request (Authorization: Bearer <jwt>)."""
    if not auth_header or not auth_header.startswith("Bearer "):
        raise ValueError("Missing or invalid Authorization header")
    token = auth_header.split(" ", 1)[1]

    hdr = jwt.get_unverified_header(token)
    claims_unverified = jwt.decode(token, options={"verify_signature": False})
    kid = hdr.get("kid")
    iss = claims_unverified.get("iss")
    aud = claims_unverified.get("aud")

    expected_iss = "chat@system.gserviceaccount.com"
    log.warning("Classic token: iss=%s aud=%s kid=%s", iss, aud, kid)

    try:
        key = _jwk_client.get_signing_key_from_jwt(token).key
    except Exception:
        jwks = _jwks_force_refresh()
        match = next((k for k in jwks.get("keys", []) if k.get("kid") == kid), None)
        if match:
            key = algorithms.RSAAlgorithm.from_jwk(match)
        else:
            certs = requests.get(X509_URL, headers={"Cache-Control": "no-cache"},
                                 params={"ts": int(time.time())}, timeout=5).json()
            pem = certs.get(kid)
            if not pem:
                raise jwt.PyJWKClientError(f"No matching key for kid={kid}")
            key = pem

    # audience for classic is the Google Cloud project number of the Chat app
    return jwt.decode(token, key, algorithms=["RS256"],
                      audience=PROJECT_NUMBER if PROJECT_NUMBER else None,
                      issuer=expected_iss)

def verify_addons_request(body: dict):
    """Verify Add-ons 'systemIdToken' (issuer accounts.google.com; aud must be your HTTPS endpoint)."""
    tok = (body.get("authorizationEventObject") or body.get("chat", {}).get("authorizationEventObject") or {}).get("systemIdToken") \
          or (body.get("authorizationEventObject") or {}).get("systemIdToken")
    if not tok:
        # fallback to the original location
        tok = (body.get("authorizationEventObject") or {}).get("systemIdToken") or (body.get("chat") or {}).get("authorizationEventObject", {}).get("systemIdToken")
    if not tok:
        raise ValueError("Missing systemIdToken for Add-ons request")
    req_adapter = google_requests.Request()
    claims = google_id_token.verify_token(tok, req_adapter, audience=ADDONS_AUDIENCE)
    iss = claims.get("iss")
    aud = claims.get("aud")
    email = claims.get("email")
    log.warning("Add-ons token: iss=%s aud=%s email=%s", iss, aud, email)
    return claims

# ---------------- Minimal extract helpers ----------------

def _derive_thread_from_message_name(space_name: str | None, message_name: str | None) -> str | None:
    if not (space_name and message_name):
        return None
    tail = message_name.split("/")[-1]
    parts = tail.split(".")
    if len(parts) == 2 and parts[0]:
        return f"{space_name}/threads/{parts[0]}"
    return None

def _extract_addons(body: dict) -> Tuple[Optional[str], Optional[str], str, Optional[str]]:
    mp = (body.get("chat") or {}).get("messagePayload") or {}
    msg = mp.get("message") or {}
    space = (msg.get("space") or mp.get("space") or {})
    space_name = space.get("name")
    space_display_name = space.get("displayName")
    msg_name = msg.get("name")
    explicit_thread = (msg.get("thread") or {}).get("name")
    derived_thread = _derive_thread_from_message_name(space_name, msg_name)
    chosen_thread = explicit_thread or derived_thread
    arg_text = msg.get("argumentText")
    raw_text = msg.get("text")
    fmt_text = msg.get("formattedText")
    chosen_text = (arg_text or raw_text or fmt_text or "").strip()
    log.warning(
        "ADDONS EXTRACT:\n  space.name=%r\n  space.displayName=%r\n  message.name=%r\n  explicit_thread=%r\n  derived_thread=%r\n  chosen_thread=%r\n  chosen_text=%r",
        space_name, space_display_name, msg_name, explicit_thread, derived_thread, chosen_thread, chosen_text
    )
    return space_name, chosen_thread, chosen_text, space_display_name

def _extract_classic(body: dict) -> Tuple[Optional[str], Optional[str], str, Optional[str]]:
    msg = body.get("message") or {}
    space = msg.get("space") or body.get("space") or {}
    space_name = space.get("name")
    space_display_name = space.get("displayName")
    msg_name = msg.get("name")
    explicit_thread = (msg.get("thread") or {}).get("name")
    derived_thread = _derive_thread_from_message_name(space_name, msg_name)
    chosen_thread = explicit_thread or derived_thread
    arg_text = msg.get("argumentText")
    raw_text = msg.get("text")
    chosen_text = (arg_text or raw_text or "").strip()
    log.warning(
        "CLASSIC EXTRACT:\n  space.name=%r\n  space.displayName=%r\n  message.name=%r\n  explicit_thread=%r\n  derived_thread=%r\n  chosen_thread=%r\n  chosen_text=%r",
        space_name, space_display_name, msg_name, explicit_thread, derived_thread, chosen_thread, chosen_text
    )
    return space_name, chosen_thread, chosen_text, space_display_name

# ---------------- Sync reply builders ----------------

def _respond_addons_quick(text: str, thread_name: str | None):
    msg = {"text": text}
    if thread_name:
        msg["thread"] = {"name": thread_name}
    return jsonify({
        "hostAppDataAction": {
            "chatDataAction": {
                "createMessageAction": {
                    "message": msg
                }
            }
        }
    }), 200

def _respond_classic_quick(text: str, thread_name: str | None):
    msg = {"text": text}
    if thread_name:
        msg["thread"] = {"name": thread_name}
    return jsonify(msg), 200

# ---------------- Optional forwarding (internal webhook) ----------------

def _forward_normalized_async(record: dict, fwd_cfg: Optional[Dict[str, Any]] = None):
    """
    Forward the normalized record using per-request forwarding config if provided;
    otherwise fall back to legacy env vars FORWARD_URL/TIMEOUT/AUTH.
    """
    # Determine effective settings
    url = None
    timeout = FORWARD_TIMEOUT
    auth = FORWARD_AUTH

    if fwd_cfg:
        url = fwd_cfg.get("url") or url
        timeout = fwd_cfg.get("timeout", timeout)
        auth = fwd_cfg.get("auth", auth)

    if not url:
        # If still no URL, try global fallback
        url = FORWARD_URL

    if not url:
        return  # nothing to do

    def _send(p=record, target_url=url, target_timeout=timeout, target_auth=auth):
        try:
            body = json.dumps(p, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            headers = {"Content-Type": "application/json"}
            if target_auth:
                headers["Authorization"] = target_auth
            resp = requests.post(target_url, data=body, headers=headers, timeout=float(target_timeout))
            # Log endpoint host (avoid leaking sensitive paths)
            try:
                from urllib.parse import urlparse
                host = urlparse(target_url).netloc
            except Exception:
                host = target_url
            log.warning("Forwarded 1 record to %s status=%s", host, resp.status_code)
            if resp.status_code >= 400:
                log.warning("Forward response body: %s", resp.text)
        except Exception as e:
            log.error("Forward failed: %s", e)

    threading.Thread(target=_send, daemon=True).start()

def _to_slack_like(body: dict, is_addons: bool) -> dict | None:
    try:
        if is_addons:
            mp = (body.get("chat") or {}).get("messagePayload") or {}
            msg = mp.get("message") or {}
            space = (msg.get("space") or mp.get("space") or {})
            thread = msg.get("thread") or {}
            thread_name = thread.get("name") or _derive_thread_from_message_name(space.get("name"), msg.get("name"))
            thread_id = thread_name.split("/")[-1] if thread_name else None
            text = (msg.get("argumentText") or msg.get("text") or msg.get("formattedText") or "").strip()
            user = (msg.get("sender") or {}).get("name") or (body.get("chat") or {}).get("user", {}).get("name")
            return {
                "user": user,
                "type": "message",
                "thread_ts": thread_id,
                "channel": space.get("name"),
                "text": text,
                "IO_type": "google_chat",
                "isFirstMessage": True if (msg.get("name","").split("/")[-1].split(".")[0] == msg.get("name","").split("/")[-1].split(".")[-1]) else False
            }
        else:
            msg = body.get("message") or {}
            space = msg.get("space") or {}
            thread = msg.get("thread") or {}
            thread_name = thread.get("name") or _derive_thread_from_message_name(space.get("name"), msg.get("name"))
            thread_id = thread_name.split("/")[-1] if thread_name else None
            text = (msg.get("argumentText") or msg.get("text") or "").strip()
            user = (msg.get("sender") or {}).get("name")
            return {
                "user": user,
                "type": "message",
                "thread_ts": thread_id,
                "channel": space.get("name"),
                "text": text,
                "IO_type": "google_chat",
                "isFirstMessage": None
            }
    except Exception as e:
        log.error("Normalization error: %s", e)
        return None

# ---------------- Routes ----------------

@app.get("/")
def health():
    return "ok", 200

@app.post("/chat")
def chat_webhook():
    # 1) log quickly
    try:
        log.warning("Headers: %s", json.dumps(_sanitize_headers(request.headers), ensure_ascii=False))
        raw = request.get_data(as_text=True)
        log.warning("Raw body: %s", raw)
    except Exception as e:
        log.error("Logging error: %s", e)

    body = request.get_json(silent=True) or {}
    is_addons = isinstance(body, dict) and ("chat" in body or "commonEventObject" in body)
    log.warning("Detected payload type: %s", "ADDONS" if is_addons else "CLASSIC")

    # 2) verify
    verified = True
    if VERIFY_REQUESTS:
        try:
            if is_addons:
                claims = verify_addons_request(body)
                log.warning("Add-ons token OK: sub=%s aud=%s email=%s", claims.get("sub"), claims.get("aud"), claims.get("email"))
            else:
                claims = verify_classic_request(request.headers.get("Authorization", ""))
                log.warning("Classic token OK: sub=%s aud=%s iss=%s", claims.get("sub"), claims.get("aud"), claims.get("iss"))
        except Exception as e:
            verified = False
            log.error("AUTH FAILED: %s", e)
            if ENFORCE_AUTH:
                return ("", 401)

    # 3) extract minimal for immediate sync reply
    if is_addons:
        space_name, thread_name, text_in, display_name = _extract_addons(body)
        sync_resp = _respond_addons_quick("✅ received", thread_name)
    else:
        space_name, thread_name, text_in, display_name = _extract_classic(body)
        sync_resp = _respond_classic_quick("✅ received", thread_name)

    # 4) fire background work after preparing response
    if verified:
        def _bg(dn=display_name):
            try:
                rec = _to_slack_like(body, is_addons)
                if rec:
                    # Determine per-space forward target (by display name)
                    fwd_cfg = _lookup_forward_for_display_name(dn)
                    if fwd_cfg:
                        log.warning("Per-space forward chosen for %r -> url host configured", dn)
                    else:
                        if os.getenv(SPACE_MAP_PATH_ENV):
                            log.warning("No per-space mapping found for %r; using global FORWARD_URL fallback", dn)
                    log.warning("Normalized (slack-like): %s", json.dumps(rec, ensure_ascii=False))
                    _forward_normalized_async(rec, fwd_cfg=fwd_cfg)
            except Exception as e:
                log.error("Background work error: %s", e)
        threading.Thread(target=_bg, daemon=True).start()

    return sync_resp

# WSGI entrypoint
if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080)
