# Argonaut -> Google Chat -> Argonaut Bridge

Small Flask service that accepts a request, posts to Google Chat via the gca-post service, then forwards a normalized message to an Argonaut webhook.

## What it does
- Accepts `POST /post_to_google_chat_and_argonaut` with `text` and `space`.
- Sends the message to Google Chat using `GCA_POST_URL`.
- Transforms the Chat API response to an Argonaut-friendly schema.
- Forwards the transformed payload to `ARGONAUT_URL`.

## Endpoints
- `GET /healthz` health check.
- `POST /post_to_google_chat_and_argonaut` main entrypoint.

## Environment variables
- `GCA_POST_URL` (default `http://gca-post.gca:9000/post`).
- `GOOGLE_CHAT_APP_NAME` (default `test-chat-app`) used in the forwarded text.
- `HTTP_TIMEOUT_SECONDS` (default `15`) timeout for posting to gca-post.

Argonaut webhook:
- `ARGONAUT_URL` (default `http://argonaut.argonaut:80/webhook`).
- `ARGONAUT_TIMEOUT` (default `15`).
- `ARGONAUT_POST_TOKEN` optional bearer token for the Argonaut webhook.

Server:
- `HOST` (default `0.0.0.0`).
- `PORT` (default `7070`).
- `LOG_LEVEL` (default `INFO`).
- `MAX_LOG_BODY` (default `600`).

## Request body
```json
{
  "text": "Hello from ArgoCD",
  "space": "spaces/AAA..."
}
```

## Response body
Returns a JSON object containing:
- `gchat_response` the Chat API response.
- `argonaut_payload` the transformed payload sent to Argonaut.
- `argonaut_webhook_response` the webhook response.

## Run locally
```powershell
cd from-argo-to-naut
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:GCA_POST_URL='http://gca-post.gca:9000/post'
$env:ARGONAUT_URL='http://argonaut.argonaut:80/webhook'
python .\post_to_gc_argonaut.py
```

## Run with Docker
```powershell
cd from-argo-to-naut
docker build -t gca-argonaut-bridge .
docker run --rm -p 7070:7070 gca-argonaut-bridge
```

## Notes
- If `ARGONAUT_POST_TOKEN` is set, it is sent as `Authorization: Bearer <token>`.
- The Dockerfile expects `service.py`; if you are running this repo as-is, either rename `post_to_gc_argonaut.py` to `service.py` or update the Dockerfile entrypoint.