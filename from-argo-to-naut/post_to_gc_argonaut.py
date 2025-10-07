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

MAX_LOG_BODY = int(os.getenv("MAX_LOG_BODY", "600"))

# -------------- Logging -----------------
log = logging.getLogger("gca+argonaut-service")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

app = Flask(__name__)

def _wire_gunicorn_logging():
    """
    If running under gunicorn, reuse its handlers so app logs appear in container logs.
    """
    gunicorn_error = logging.getLogger("gunicorn.error")
    if gunicorn_error.handlers:
        for handler in gunicorn_error.handlers:
            if handler not in log.handlers:
                log.addHandler(handler)
            if handler not in app.logger.handlers:
                app.logger.addHandler(handler)
        log.setLevel(gunicorn_error.level)
        app.logger.setLevel(gunicorn_error.level)
        # Avoid double-logging if basicConfig already added a handler
        logging.getLogger().handlers = gunicorn_error.handlers

_wire_gunicorn_logging()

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
    red = dict(h)
    for k in list(red.keys()):
        if k.lower() in ("authorization", "x-post-token"):
            red[k] = "REDACTED"
    return red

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

    t0 = time.perf_counter()
    log.info(f"[{rid}] POST -> {url}")
    log.debug(f"[{rid}] outbound headers={_redact_headers(headers)} body={_json_snippet(payload)} timeout={timeout}s")
    try:
        resp = requests.post(url, json=payload, timeout=timeout, headers=headers)
        elapsed = (time.perf_counter() - t0) * 1000.0
        log.info(f"[{rid}] <- {url} status={resp.status_code} elapsed_ms={elapsed:.1f}")
        log.debug(f"[{rid}] resp_text_snippet={resp.text[:MAX_LOG_BODY]}")
        resp.raise_for_status()
    except requests.RequestException as e:
        body = getattr(e.response, "text", "") if getattr(e, "response", None) is not None else ""
        body_snip = (body[:MAX_LOG_BODY] + ("..." if len(body) > MAX_LOG_BODY else ""))
        log.error(f"[{rid}] POST to {url} failed: {e} body_snippet={body_snip}")
        raise RuntimeError(f"POST to {url} failed: {e}\nBody: {body_snip}")

    try:
        return resp.json()
    except json.JSONDecodeError:
        return {"status": "ok", "code": resp.status_code, "text": resp.text[:200]}

def _unwrap_gchat_message(payload: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("response"), dict):
        return payload["response"]
    return payload

def transform_to_argonaut_schema(gchat_message: Dict[str, Any], rid: str = "-") -> Dict[str, Any]:
    sender = gchat_message.get("sender", {}) or {}
    space = gchat_message.get("space", {}) or {}
    thread = gchat_message.get("thread", {}) or {}

    user_name = sender.get("name", "")
    display_name = sender.get("displayName") or GOOGLE_CHAT_APP_NAME

    thread_name = thread.get("name", "")
    space_name = space.get("name", "")

    thread_ts = _last_segment(thread_name)
    channel = _last_segment(space_name)
    message_text = (
        gchat_message.get("text")
        or gchat_message.get("argumentText")
        or gchat_message.get("formattedText")
        or ""
    )

    payload = {
        "user": user_name,
        "type": "message",
        "thread_ts": thread_ts,
        "channel": channel,
        "text": f"@{display_name} {message_text}".strip(),
        "IO_type": "google_chat",
        "isFirstMessage": "true",
    }
    log.info(f"[{rid}] transformed channel={channel} thread_ts={thread_ts} text_len={len(payload['text'])}")
    log.debug(f"[{rid}] transformed payload={_json_snippet(payload)}")
    return payload

@app.before_request
def _before():
    g.rid = request.headers.get("X-Request-ID", str(uuid.uuid4()))
    g.t0 = time.perf_counter()
    try:
        body = request.get_json(silent=True)
    except Exception:
        body = None
    log.info(f"[{g.rid}] -> {request.method} {request.path} from={request.remote_addr}")
    log.debug(f"[{g.rid}] inbound headers={_redact_headers({k: v for k, v in request.headers.items()})} "
              f"body={_json_snippet(body)}")

@app.after_request
def _after(resp):
    elapsed = (time.perf_counter() - getattr(g, "t0", time.perf_counter())) * 1000.0
    log.info(f"[{getattr(g, 'rid', '-')}] <- {request.method} {request.path} status={resp.status_code} elapsed_ms={elapsed:.1f}")
    resp.headers["X-Request-ID"] = getattr(g, "rid", "-")
    return resp

@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok"}), 200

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

    log.info(f"[{rid}] sending to gca-post: space={space} text_len={len(text)}")
    try:
        gchat_resp = _post_json(GCA_POST_URL, {"text": text, "space": space}, HTTP_TIMEOUT_SECONDS, rid=rid)
    except Exception as e:
        log.error(f"[{rid}] gca-post failed: {e}")
        return jsonify({"error": "gca-post failed", "detail": str(e)}), 502

    gchat_msg = _unwrap_gchat_message(gchat_resp)
    log.info(f"[{rid}] unwrapped gchat response")
    log.debug(f"[{rid}] gchat_msg={_json_snippet(gchat_msg)}")

    try:
        argonaut_payload = transform_to_argonaut_schema(gchat_msg, rid=rid)
    except Exception as e:
        log.error(f"[{rid}] transform failed: {e}")
        return jsonify({"error": "transform failed", "detail": str(e), "gchat_response": gchat_resp}), 500

    headers = {}
    if ARGONAUT_POST_TOKEN:
        headers["Authorization"] = f"Bearer {ARGONAUT_POST_TOKEN}"

    log.info(f"[{rid}] forwarding to Argonaut webhook: channel={argonaut_payload.get('channel')} thread_ts={argonaut_payload.get('thread_ts')}")
    try:
        argonaut_resp = _post_json(ARGONAUT_URL, argonaut_payload, ARGONAUT_TIMEOUT, headers, rid=rid)
    except Exception as e:
        log.error(f"[{rid}] argonaut webhook failed: {e}")
        return jsonify({
            "error": "argonaut webhook failed",
            "detail": str(e),
            "argonaut_payload": argonaut_payload,
            "gchat_response": gchat_resp
        }), 502

    out = {
        "status": "ok",
        "argonaut_payload": argonaut_payload,
        "gchat_response": gchat_resp,
        "argonaut_webhook_response": argonaut_resp
    }
    log.info(f"[{rid}] success")
    return jsonify(out), 200

if __name__ == "__main__":
    log.info("Starting service on %s:%s", HOST, PORT)
    app.run(host=HOST, port=PORT)
