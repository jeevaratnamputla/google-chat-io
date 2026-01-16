# google-chat-io
Python services for sending and receiving Google Chat messages, plus a bridge that forwards to Argonaut.

## Services
- `receive/` inbound webhook for Google Chat events; verifies tokens and can forward normalized payloads to an internal webhook.
- `post/` outbound poster that sends messages to Google Chat via the Chat API.
- `from-argo-to-naut/` bridge that accepts a request, posts to Google Chat using the post service, then forwards a normalized payload to Argonaut.

Each service folder contains its own README with endpoints, environment variables, and run instructions.
