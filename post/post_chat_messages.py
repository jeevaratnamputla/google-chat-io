# post/post_chat_messages.py
import os, json, logging, argparse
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

def _load_credentials() -> Credentials:
    key_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if key_path and os.path.exists(key_path):
        log.info("Using service account key from %s", key_path)
        return Credentials.from_service_account_file(key_path, scopes=SCOPES)
    log.info("Using application default credentials")
    creds, _ = google.auth.default(scopes=SCOPES)
    return creds

def _authorized_session() -> AuthorizedSession:
    creds = _load_credentials()
    return AuthorizedSession(creds)

def _normalize_thread(space: str, thread_or_id: Optional[str]) -> Optional[str]:
    if not thread_or_id:
        return None
    if thread_or_id.startswith("spaces/"):
        return thread_or_id
    return f"{space}/threads/{thread_or_id}"

def post_message(space: str, text: str, thread: Optional[str] = None,
                 timeout: float = DEFAULT_TIMEOUT) -> Tuple[int, Dict[str, Any]]:
    if not space or not text:
        raise ValueError("space and text are required")
    thread_full = _normalize_thread(space, thread)
    url = f"https://chat.googleapis.com/v1/{space}/messages"
    payload: Dict[str, Any] = {"text": text}
    if thread_full:
        payload["thread"] = {"name": thread_full}
    session = _authorized_session()
    log.debug("POST %s payload=%s", url, json.dumps(payload, ensure_ascii=False))
    resp = session.post(url, json=payload, timeout=timeout)
    try:
        data = resp.json()
    except Exception:
        data = {"_raw": resp.text}
    ok = 200 <= resp.status_code < 300
    log.info("Chat API status=%s ok=%s", resp.status_code, ok)
    if not ok:
        log.warning("Chat API response body: %s", data)
    return resp.status_code, data

# --------------- Flask app ---------------
app = Flask(__name__)

@app.get("/")
def health():
    return "ok", 200

@app.post("/post")
def http_post():
    """
    POST JSON:
      {
        "space": "spaces/AAQA0qrttlk",
        "text": "hello",
        "thread": "spaces/.../threads/<id>"  # or bare id
      }
    Header auth (optional):
      X-Post-Token: <POST_ENDPOINT_TOKEN>
    """
    if POST_ENDPOINT_TOKEN:
        token = request.headers.get("X-Post-Token")
        if token != POST_ENDPOINT_TOKEN:
            return jsonify({"error": "unauthorized"}), 401

    body = request.get_json(silent=True) or {}
    space = body.get("space") or body.get("channel")
    text = body.get("text")
    thread = body.get("thread") or body.get("thread_ts")
    timeout = float(body.get("timeout", DEFAULT_TIMEOUT))

    if not space or not text:
        return jsonify({"error": "space and text are required"}), 400

    try:
        status, data = post_message(space=space, text=text, thread=thread, timeout=timeout)
        return jsonify({"status": "ok" if 200 <= status < 300 else "error",
                        "status_code": status, "response": data}), (200 if 200 <= status < 300 else 502)
    except Exception as e:
        log.exception("POST /post failed")
        return jsonify({"status": "error", "error": str(e)}), 500

# --------------- CLI ---------------
def _cli():
    p = argparse.ArgumentParser(description="Post a message to Google Chat (CLI or HTTP server).")
    sub = p.add_subparsers(dest="cmd")

    p_post = sub.add_parser("post", help="Send a message (default).")
    p_post.add_argument("--space", required=True, help="spaces/<id>")
    p_post.add_argument("--text", required=True, help="Message text")
    p_post.add_argument("--thread", default=None, help="Full thread resource or bare thread id")
    p_post.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)

    p_srv = sub.add_parser("serve", help="Run HTTP server exposing /post")
    p_srv.add_argument("--host", default="0.0.0.0")
    p_srv.add_argument("--port", type=int, default=int(os.getenv("PORT", "9090")))
    p_srv.add_argument("--debug", action="store_true")

    args, extra = p.parse_known_args()
    if not args.cmd:
        args = p.parse_args(["post"] + extra)

    if args.cmd == "post":
        status, data = post_message(args.space, args.text, args.thread, timeout=args.timeout)
        ok = 200 <= status < 300
        print(json.dumps(data, indent=2))
        raise SystemExit(0 if ok else 1)

    if args.cmd == "serve":
        log.info("Starting HTTP server on %s:%s", args.host, args.port)
        app.run(host=args.host, port=args.port, debug=args.debug)

if __name__ == "__main__":
    _cli()
