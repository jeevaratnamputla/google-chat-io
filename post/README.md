# Google Chat Poster

Small Flask service that posts messages to Google Chat using a service account or Application Default Credentials.

## What it does
- Accepts `POST /post` with a simple JSON payload.
- Sends a message to the Google Chat API on your behalf.
- Optionally enforces a shared-secret header for the `/post` endpoint.

## Endpoints
- `GET /` health check (returns `ok`).
- `POST /post` send a message to a space/thread.

## Environment variables
- `LOG_LEVEL` (default `INFO`).
- `GOOGLE_APPLICATION_CREDENTIALS` path to a service account JSON key (optional if ADC is configured).
- `POST_ENDPOINT_TOKEN` optional shared-secret; if set, requests must include `X-Post-Token`.
- `CHAT_POST_TIMEOUT` (default `15`).
- `CHAT_REPLY_STRICT` (default `true`) when true, fail if thread doesn't exist.

## Request body
```json
{
  "space": "spaces/AAA...",
  "text": "Hello from the poster",
  "thread": "spaces/AAA.../threads/BBB" ,
  "timeout": 15,
  "strict": true
}
```
Notes:
- `space` is required. `text` is required.
- `thread` can be a full thread resource or a bare thread ID.
- `channel` can be used instead of `space`.
- `thread_ts` can be used instead of `thread` (Slack-like field name).

## Run locally
```powershell
cd post
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:GOOGLE_APPLICATION_CREDENTIALS='C:\path\to\service-account.json'
python .\post_chat_messages.py
```

## Run with Docker
```powershell
cd post
docker build -t google-chat-poster .
docker run --rm -p 9090:9090 -e GOOGLE_APPLICATION_CREDENTIALS=/secrets/key.json -v C:\path\to\key.json:/secrets/key.json google-chat-poster
```

## Example request
```powershell
$body = @{
  space = 'spaces/AAA...'
  text = 'Hello from the poster'
  thread = 'BBB'
  strict = $true
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri http://localhost:9090/post -ContentType 'application/json' -Body $body
```

If `POST_ENDPOINT_TOKEN` is set, include header `X-Post-Token: <token>`.