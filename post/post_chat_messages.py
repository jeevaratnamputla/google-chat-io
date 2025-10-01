# post/post_chat_messages.py  (server-only)
import os, json, logging
from typing import Optional, Tuple, Dict, Any
from flask import Flask, request, jsonify
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials
import google.auth

log = logging.getLogger("post_chat_messages")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

SCOPES = ["https://www.googleapis.com/auth/chat.bot"]
POST_ENDPOINT_TOKEN = os.getenv("POST_ENDPOINT_TOKEN")  # optional shared-secret header
DEFAULT_TIMEOUT = float(os.getenv("CHAT_POST_TIMEOUT", "15"))
# default strict: fail if thread doesn't exist (no silent new thread)
DEFAULT_STRICT = os.getenv("CHAT_REPLY_STRICT", "true").lower() == "true"

def _load_credentials() -> Credentials:
    key_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if key_path and os.path.exists(key_path):
        log.info("Using service account key from %s", key_path)
        return Credentials.from_service_account_file(key_path, scopes=SCOPES)
    log.info("Using application default credentials")
    creds, _ = google.auth.default(scopes=SCOPES)
    return creds

def _authorized_session() -> AuthorizedSession:
    return AuthorizedSession(_load_credentials())

def _normalize_thread(space: str, thread_or_id: Optional[str]) -> Optional[str]:
    if not thread_or_id:
        return None
    return thread_or_id if thread_or_id.startswith("spaces/") else f"{space}/threads/{thread_or_id}"

def post_message(space: str, text: str, thread: Optional[str] = None,
                 timeout: float = DEFAULT_TIMEOUT, strict: bool = True) -> Tuple[int, Dict[str, Any]]:
    if not space or not text:
        raise ValueError("space and text are required")
    thread_full = _normalize_thread(space, thread)
    url = f"https://chat.googleapis.com/v1/{space}/messages"

    params: Dict[str, Any] = {}
    if thread_full and strict:
        params["messageReplyOption"] = "REPLY_MESSAGE_OR_FAIL"

    payload: Dict[str, Any] = {"text": text}
    if thread_full:
        payload["thread"] = {"name": thread_full}

    log.warning("post_chat: space=%s thread_in=%s thread_full=%s strict=%s",
                space, thread, thread_full, strict)
    log.warning("Chat API request -> url=%s params=%s payload=%s", url, params, json.dumps(payload, ensure_ascii=False))

    resp = _authorized_session().post(url, params=params, json=payload, timeout=timeout)
    try:
        data = resp.json()
    except Exception:
        data = {"_raw": resp.text}
    ok = 200 <= resp.status_code < 300
    log.info("Chat API status=%s ok=%s", resp.status_code, ok)
    if not ok:
        log.warning("Chat API response body: %s", data)
    return resp.status_code, data

app = Flask(__name__)

@app.get("/")
def health():
    return "ok", 200

# ...existing imports/config...

@app.post("/post")
def http_post():
    # Optional shared-secret auth
    if POST_ENDPOINT_TOKEN and request.headers.get("X-Post-Token") != POST_ENDPOINT_TOKEN:
        return jsonify({"error": "unauthorized"}), 401

    body = request.get_json(silent=True) or {}
    # NEW: log the raw request body
    log.warning("HTTP /post body: %s", json.dumps(body, ensure_ascii=False))

    space = body.get("space") or body.get("channel")
    text = body.get("text")
    thread = body.get("thread") or body.get("thread_ts")
    timeout = float(body.get("timeout", DEFAULT_TIMEOUT))
    strict = body.get("strict", DEFAULT_STRICT)

    # Normalize bare thread IDs to full resource
    if thread and not thread.startswith("spaces/"):
        thread = f"{space}/threads/{thread}"

    # NEW: log normalized values
    log.warning("HTTP /post normalized -> space=%s thread=%s strict=%s", space, thread, strict)

    if not space or not text:
        return jsonify({"error": "space and text are required"}), 400

    status, data = post_message(space, text, thread, timeout=timeout, strict=strict)


    try:
        log.warning("Chat API response JSON: %s", json.dumps(data, ensure_ascii=False))
        space_name = (data.get("space") or {}).get("name")
        thread_name = (data.get("thread") or {}).get("name")
        msg_name = data.get("name")
        log.warning("Posted -> space=%s thread=%s msg=%s", space_name, thread_name, msg_name)
    except Exception as e:
        log.warning("Could not pretty-print response: %s | raw=%s", e, data)

    # NEW: always log full API response JSON

    ok = 200 <= status < 300
    return jsonify({
        "status": "ok" if ok else "error",
        "status_code": status,
        "response": data
    }), (200 if ok else 502)

