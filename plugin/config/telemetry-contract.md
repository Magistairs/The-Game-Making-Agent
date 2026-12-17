# Release telemetry contract

The `tgma.telemetry/1` data format and HTTP contract. Any backend that implements them works
with a tgma project. The schema is [telemetry-schema.json](telemetry-schema.json).

## Envelope

One event is one JSON object:

```json
{
  "format": "tgma.telemetry/1",
  "project": "my-game",
  "buildVersion": "1.2.0",
  "event": "run_end",
  "at": "2026-12-08T10:00:00Z",
  "balanceHash": "abc123",
  "payload": { "won": true, "seconds": 412 }
}
```

- `format`, `project`, `buildVersion`, `event`, `at` (UTC, ISO 8601, ending in `Z`) and
  `payload` are required. `balanceHash` is optional: it identifies the set of balance values the build ran
  with.
- `payload` is an object of gameplay values, defined by the project.
- **No player or device identifier, no IP address**, in the envelope or in the payload. The
  validation refuses the keys listed in `x-forbiddenKeys` of the schema (`playerId`,
  `deviceId`, `sessionId`, `ip`, ...). A collector must not store the sender's IP.
- Unknown top-level fields are refused.
- Limits (`x-limits` in the schema): a body of at most 64 KiB and a batch of at most 100
  envelopes.

## HTTP contract

The endpoint is HTTPS only: the game and the runner never send an event or the export token
over plain HTTP.

- `POST <endpoint>/events`: the body is one envelope or a JSON array of envelopes (a batch).
  Over the size cap: `413`. Any invalid envelope: `400`, and nothing from the batch is stored.
  Success: any `2xx`. The game never retries forever and never fails when sending fails.
- `GET <endpoint>/export?project=<p>&since=<cursor>`: behind `Authorization: Bearer <token>`
  (`401` otherwise). The response is JSON lines, one envelope per line, in storage order,
  and the next cursor in the `X-Next-Cursor` header. An empty `since` starts from the
  beginning; the cursor is opaque to the client.

The export token is a secret held by the human and the runner only, never by a game build or
an agent.
