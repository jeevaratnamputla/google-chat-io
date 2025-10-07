#!/usr/bin/env python3
import os
import json
import time
import uuid
import logging
from typing import Any, Dict, Optional

from flask import Flask, request, jsonify, g
import requests

# ---------------- Config ----------------
GCA_POST_URL = os.getenv("GCA_POST_URL", "http://gca-post.gca:9000/post")
GOOGLE_CHAT_APP_NAME = os.getenv("GOOGLE_CHAT_APP_NAME", "test-chat-app")
HTTP_TIMEOUT_SECONDS = float(os.getenv("HTTP_TIMEOUT_SECONDS", "15"))

ARGONAUT_URL = os.getenv("ARGONAUT_URL", "http://argonaut.argonaut:80/webhook")
ARGONAUT_TIMEOUT = float(os.getenv("ARGONAUT_TIMEOUT", "15"))
ARGONAUT_POST_TOKEN = os.getenv("ARGONAUT_POST_TOKEN", "").strip()

PORT = int(os.getenv("PORT", "7070"))
HOST = os.getenv("HOST", "0.0.0.0")

MAX_LOG_BODY = int(os.getenv("MAX_LOG_BODY", "600"))  # truncate long bodies in logs

# -------------- Logging -----------------
log = logging.getLogger("gca+argonaut-service")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

# -------------- App ---------------------
app = Flask(__name__)

def _normalize_url(url: str) -> str:
    if url.startswith("http:/") and not url.startswith("http://"):
        return url.replace("http:/", "http://", 1)
    if url.startswith("https:/") and not url.startswith("https://"):
        return url.replace("https:/", "https://", 1)
    return url

def _last_segment(path: str) -> str:
    if not isinstance(path, str) or not path:
        return ""
    return path.split("/")[-1]

def _redact_headers(h: Dict[str, str]) -> Dict[str, str]:
    if not h:
        return {}
    redacted = dict(h)
    for k in list(redacted.keys()):
        if k.lower() in ("authorization", "x-post-token"):
            redacted[k] = "REDACTED"
    return redacted

def _json_snippet(obj: Any, limit: int = MAX_LOG_BODY) -> str:
    try:
        s = json.dumps(obj, ensure_ascii=False)
    except Exception:
        s = str(obj)
    return (s[:limit] + ("..." if len(s) > limit else ""))

def _post_json(url: str, payload: Dict[str, Any], timeout: float,
               extra_headers: Optional[Dict[str, str]] = None,
               rid: str = "-") -> Dict[str, Any]:
    url = _normalize_url(url)
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)

    start = time.perf_counter()
    log.debug(f"[{rid}] POST -> {url} headers={_redact_headers(headers)} body={_json_snippet(payload)} timeout={timeout}s")
    try:
        resp = requests.post(url, json=payload, timeout=timeout, headers=headers)
        elapsed = (time.perf_counter() - start) * 1000.0
        log.debug(f"[{rid}] <- {url} status={resp.status_code} elapsed_ms={elapsed:.1f} resp_text_snippet={resp.text[:MAX_LOG_BODY]}")
        resp.raise_for_status()
    except requests.RequestException as e:
        # include any response text if available
        body = getattr(e.response, "text", "") if hasattr(e, "response") and e.response is not None else ""
        body_snip = (body[:MAX_LOG_BODY] + ("..." if len(body) > MAX_LOG_BODY else ""))
        raise RuntimeError(f"[{rid}] POST to {url} failed: {e}\nBody: {body_snip}")

    try:
        return resp.json()
    except json.JSONDecodeError:
        # Some webhooks return empty/non-JSON bodies; provide minimal info
        return {"status": "ok", "code": resp.status_code, "text": resp.text[:200]}

def _unwrap_gchat_message(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Handles both shapes: { ... } or { "response": { ... } }"""
    if isinstance(payload, dict) and isinstance(payload.get("response"), dict):
        return payload["response"]
    return payload

def transform_to_argonaut_schema(gchat_message: Dict[str, Any], rid: str = "-") -> Dict[str, Any]:
    sender = gchat_message.get("sender", {}) or {}
    space = gchat_message.get("space", {}) or {}
    thread = gchat_message.get("thread", {}) or {}

    user_name = sender.get("name", "")  # e.g., 'users/117045...'
    display_name = sender.get("displayName") or GOOGLE_CHAT_APP_NAME

    thread_name = thread.get("name", "")   # 'spaces/<space>/threads/<thread_ts>'
    space_name = space.get("name", "")     # 'spaces/<channel>'

    thread_ts = _last_segment(thread_name)   # after '/threads/'
    channel = _last_segment(space_name)      # after 'spaces/'
    message_text = (
        gchat_message.get("text")
        or gchat_message.get("argumentText")
        or gchat_message.get("formattedText")
        or ""
    )

    payload = {
        "user": user_name,
        "type": "message",  # don't change
        "thread_ts": thread_ts,
        "channel": channel,
        "text": f"@{display_name} {message_text}".strip(),
        "IO_type": "google_chat",  # don't change
        "isFirstMessage": "true",  # don't change (string)
    }
    log.debug(f"[{rid}] transformed argonaut_payload={_json_snippet(payload)}")
    return payload

@app.before_request
def _before():
    g.rid = request.headers.get("X-Request-ID", str(uuid.uuid4()))
    g.t0 = time.perf_counter()
    try:
        body = request.get_json(silent=True)
    except Exception:
        body = None
    log.info(f"[{g.rid}] -> {request.method} {request.path} from={request.remote_addr} "
             f"headers={_redact_headers({k: v for k, v in request.headers.items()})} "
             f"body={_json_snippet(body)}")

@app.after_request
def _after(resp):
    elapsed = (time.perf_counter() - getattr(g, "t0", time.perf_counter())) * 1000.0
    log.info(f"[{getattr(g, 'rid', '-')}] <- {request.method} {request.path} "
             f"status={resp.status_code} elapsed_ms={elapsed:.1f}")
    # propagate request id
    resp.headers["X-Request-ID"] = getattr(g, "rid", "-")
    return resp

@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok"}), 200

# Canonical endpoint (no spaces)
@app.route("/post_to_google_chat_and_argonaut", methods=["POST"])
def post_to_google_chat_and_argonaut():
    rid = getattr(g, "rid", "-")
    try:
        body = request.get_json(force=True, silent=False)
    except Exception as e:
        log.warning(f"[{rid}] invalid JSON: {e}")
        return jsonify({"error": f"Invalid JSON: {e}"}), 400

    if not isinstance(body, dict):
        log.warning(f"[{rid}] non-object JSON body: {type(body)}")
        return jsonify({"error": "JSON object required"}), 400

    text = body.get("text")
    space = body.get("space")
    if not text or not space:
        log.warning(f"[{rid}] missing required fields text={bool(text)} space={bool(space)}")
        return jsonify({"error": "Both 'text' and 'space' are required"}), 400

    log.debug(f"[{rid}] CONFIG GCA_POST_URL={GCA_POST_URL} ARGONAUT_URL={ARGONAUT_URL}")

    # Step 1: post to gca-post
    try:
        gchat_resp = _post_json(
            GCA_POST_URL,
            {"text": text, "space": space},
            HTTP_TIMEOUT_SECONDS,
            rid=rid,
        )
    except Exception as e:
        log.error(f"[{rid}] gca-post failed: {e}")
        return jsonify({"error": "gca-post failed", "detail": str(e)}), 502

    # Step 2: transform to Argonaut schema
    try:
        gchat_msg = _unwrap_gchat_message(gchat_resp)
        log.debug(f"[{rid}] unwrapped_gchat_msg={_json_snippet(gchat_msg)}")
        argonaut_payload = transform_to_argonaut_schema(gchat_msg, rid=rid)
    except Exception as e:
        log.error(f"[{rid}] transform failed: {e}")
        return jsonify({"error": "transform failed", "detail": str(e), "gchat_response": gchat_resp}), 500

    # Step 3: post to Argonaut webhook
    headers = {}
    if ARGONAUT_POST_TOKEN:
        headers["Authorization"] = f"Bearer {ARGONAUT_POST_TOKEN}"

    try:
        argonaut_resp = _post_json(ARGONAUT_URL, argonaut_payload, ARGONAUT_TIMEOUT, headers, rid=rid)
    except Exception as e:
        log.error(f"[{rid}] argonaut webhook failed: {e}")
        # Return the outgoing payload so caller can inspect/retry
        return jsonify({
            "error": "argonaut webhook failed",
            "detail": str(e),
            "argonaut_payload": argonaut_payload,
            "gchat_response": gchat_resp
        }), 502

    # Success
    out = {
        "status": "ok",
        "argonaut_payload": argonaut_payload,
        "gchat_response": gchat_resp,
        "argonaut_webhook_response": argonaut_resp
    }
    log.info(f"[{rid}] success: argonaut_payload.channel={argonaut_payload.get('channel')} "
             f"thread_ts={argonaut_payload.get('thread_ts')} text_len={len(argonaut_payload.get('text',''))}")
    return jsonify(out), 200

if __name__ == "__main__":
    log.info("Starting service on %s:%s", HOST, PORT)
    # TIP: if running via gunicorn in Docker, this block won't be used.
    app.run(host=HOST, port=PORT)
