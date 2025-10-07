#!/usr/bin/env python3
import os
import json
import logging
from typing import Any, Dict, Optional

from flask import Flask, request, jsonify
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


def _post_json(url: str, payload: Dict[str, Any], timeout: float, extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    url = _normalize_url(url)
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)

    resp = requests.post(url, json=payload, timeout=timeout, headers=headers)
    try:
        resp.raise_for_status()
    except requests.HTTPError as e:
        body = resp.text[:1000]
        raise RuntimeError(f"POST to {url} failed: {e}\nBody: {body}")

    try:
        return resp.json()
    except json.JSONDecodeError:
        # Some webhooks return empty bodies; provide minimal info
        return {"status": "ok", "code": resp.status_code, "text": resp.text[:200]}


def transform_to_argonaut_schema(gchat_message: Dict[str, Any]) -> Dict[str, Any]:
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

    return {
        "user": user_name,
        "type": "message",  # don't change
        "thread_ts": thread_ts,
        "channel": channel,
        "text": f"@{display_name} {message_text}".strip(),
        "IO_type": "google_chat",  # don't change
        "isFirstMessage": "true",  # don't change (string)
    }


@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok"}), 200


# Canonical endpoint (no spaces)
@app.route("/post_to_google_chat_and_argonaut", methods=["POST"])
def post_to_google_chat_and_argonaut():
    try:
        body = request.get_json(force=True, silent=False)
    except Exception as e:
        return jsonify({"error": f"Invalid JSON: {e}"}), 400

    if not isinstance(body, dict):
        return jsonify({"error": "JSON object required"}), 400

    text = body.get("text")
    space = body.get("space")
    if not text or not space:
        return jsonify({"error": "Both 'text' and 'space' are required"}), 400

    # Step 1: post to gca-post
    try:
        gchat_resp = _post_json(
            GCA_POST_URL,
            {"text": text, "space": space},
            HTTP_TIMEOUT_SECONDS,
        )
    except Exception as e:
        log.error("gca-post failed: %s", e)
        return jsonify({"error": "gca-post failed", "detail": str(e)}), 502

    # Step 2: transform to Argonaut schema
    try:
        argonaut_payload = transform_to_argonaut_schema(gchat_resp)
    except Exception as e:
        log.error("transform failed: %s", e)
        return jsonify({"error": "transform failed", "detail": str(e), "gchat_response": gchat_resp}), 500

    # Step 3: post to Argonaut webhook
    headers = {}
    if ARGONAUT_POST_TOKEN:
        headers["Authorization"] = f"Bearer {ARGONAUT_POST_TOKEN}"

    try:
        argonaut_resp = _post_json(ARGONAUT_URL, argonaut_payload, ARGONAUT_TIMEOUT, headers)
    except Exception as e:
        log.error("argonaut webhook failed: %s", e)
        # Return the outgoing payload so caller can inspect/retry
        return jsonify({
            "error": "argonaut webhook failed",
            "detail": str(e),
            "argonaut_payload": argonaut_payload,
            "gchat_response": gchat_resp
        }), 502

    # Success
    return jsonify({
        "status": "ok",
        "argonaut_payload": argonaut_payload,
        "gchat_response": gchat_resp,
        "argonaut_webhook_response": argonaut_resp
    }), 200


if __name__ == "__main__":
    log.info("Starting service on %s:%s", HOST, PORT)
    app.run(host=HOST, port=PORT)
