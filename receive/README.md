# Google Chat Receiver

Small Flask service that receives Google Chat events on `/chat`, verifies tokens, normalizes the payload, and optionally forwards the message to an internal webhook.

## What it does
- Accepts Chat Classic and Add-ons payloads on `POST /chat`.
- Verifies JWTs (classic) or `systemIdToken` (add-ons) when enabled.
- Extracts the space, thread, and text and returns a quick sync reply.
- Normalizes the event to a Slack-like JSON shape and forwards it asynchronously.
- Supports per-space forwarding via a JSON mapping file.

## Endpoints
- `GET /` health check (returns `ok`).
- `POST /chat` main webhook endpoint.

## Environment variables
- `LOG_LEVEL` (default `INFO`).
- `VERIFY_REQUESTS` (default `true`) toggles token verification.
- `ENFORCE_AUTH` (default `false`) returns `401` if verification fails.

Classic verification:
- `GOOGLE_CLOUD_PROJECT_NUMBER` audience used for classic Chat tokens.

Add-ons verification:
- `ADDONS_AUDIENCE` expected audience for add-ons `systemIdToken`.

Forwarding:
- `FORWARD_URL` global fallback target (e.g. `http://argonaut.argonaut/webhook`).
- `FORWARD_TIMEOUT` (default `10`).
- `FORWARD_AUTH` optional auth header value (e.g. `Bearer ...`).

Per-space forwarding (optional):
- `google_chat_space_url_map_path` path to a JSON file with rows like:
  ```json
  [
    {
      "google_chat_display_name": "My Space",
      "FORWARD_URL": "https://example.com/webhook",
      "FORWARD_TIMEOUT": 12,
      "FORWARD_AUTH": "Bearer abc..."
    }
  ]
  ```

## Normalized payload (forwarded)
The receiver forwards a Slack-like JSON object including:
- `user`, `text`, `channel` (space name), `thread_ts`, and `IO_type: "google_chat"`.

## Run locally
```powershell
cd receive
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:GOOGLE_CLOUD_PROJECT_NUMBER='1234567890'
$env:VERIFY_REQUESTS='false'
python .\receive_chat_messages.py
```

## Run with Docker
```powershell
cd receive
docker build -t google-chat-receiver .
docker run --rm -p 8080:8080 google-chat-receiver
```

## Notes
- The service replies immediately and does forwarding in a background thread.
- For classic Chat payloads, the Authorization header must be `Bearer <jwt>`.
- For add-ons payloads, the `systemIdToken` is read from the request body.