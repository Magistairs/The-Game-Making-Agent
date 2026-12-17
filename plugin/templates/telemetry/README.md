# Telemetry collector: Cloudflare Worker + D1

A ready collector for the kit's release telemetry (`tgma.telemetry/1`, `POST /events`,
`GET /export`; see the
[contract](https://github.com/Magistairs/The-Game-Making-Agent/blob/main/plugin/config/telemetry-contract.md)).
It is one option: your own server or a paid service behind an adapter works the same way.

There is no tgma server. Each game copies this folder and runs it on its human's own
account, with its own D1 database: **one collector per game** by default. Rows are keyed by
`project`, so one deployment can also serve several games (one line each in `wrangler.toml`).

## Free plan limits

Past a free-plan cap, **requests are refused, never billed** (as long as you stay on the free
plan). The figures below may change: check the
[Workers limits](https://developers.cloudflare.com/workers/platform/limits/) and
[D1 limits](https://developers.cloudflare.com/d1/platform/limits/) before you deploy.

| Limit | Free plan |
|---|---|
| Worker requests | 100,000 per day |
| CPU time | 10 ms per request |
| D1 rows written | 100,000 per day (one event writes more than one: table and index) |
| D1 rows read | 5,000,000 per day |
| D1 storage | 5 GB per account, 500 MB per database |
| D1 databases | 10 per account |

**The quota is per account**, shared by all your collectors and anything else you run on it.
A game that sends too much loses events until the next day; it must not fail because of it.

## Deploy

You need a free Cloudflare account and Node.js. No code to write. Only the account, the login
(step 2) and the secret value (step 6) need the human: in a Claude session, `/tgma:present`
offers to run the migration, the deploy and the check once you are logged in, and records the
deploy, so that a later change of this folder is listed as awaiting deploy.

1. Copy this folder into your game's repository, for example as `telemetry/`, and open a
   terminal in the copy.
2. Sign in: `npx wrangler login`
3. Create the database: `npx wrangler d1 create my-game-telemetry`
4. In `wrangler.toml`, set `name`, `database_name` and `database_id` (printed by step 3).
   Under `[vars.PROJECTS]` (keep that header), replace the `"my-game" = [...]` line with your
   project name (the `project` field your game sends) and the origins of your web build. The origin is the `Origin` header of the game's
   requests, shown in the browser's network tab: scheme and host, no path, no final `/`.
5. Create the table: `npx wrangler d1 execute my-game-telemetry --remote --file=schema.sql`
6. Set the export token, a long random secret that you keep:
   `npx wrangler secret put EXPORT_TOKEN`
7. Deploy: `npx wrangler deploy`. The printed URL is your telemetry endpoint.
8. Check it. The export must answer `200` with your token and `401` without:
   `curl -i -H "Authorization: Bearer <token>" "<url>/export?project=my-game"`
   Without the token at hand: a valid envelope with an unknown `project`, sent to
   `<url>/events`, must answer `403 project not allowed`. Neither check writes data.

The export token never goes into a game build, a repository or an agent prompt.

## Behaviour

- `POST /events`: one envelope or a batch. `204` stored; `400` invalid (nothing stored);
  `403` project or origin not listed; `413` body over the size cap. Send the body as a plain
  string (`navigator.sendBeacon(url, JSON.stringify(envelope))`).
- `GET /export?project=<p>&since=<cursor>`: JSON lines, at most 500 per call, and the next
  cursor in `X-Next-Cursor`. Call again with it until the response is empty.
- The allowlist stops other websites, not a script that forges its `Origin`: treat the data
  as unauthenticated.
- Delete old rows when the database fills up, for example everything before a cursor:
  `npx wrangler d1 execute my-game-telemetry --remote --command "DELETE FROM events WHERE id <= 1000"`

`telemetry-schema.json` is a copy of the kit's schema, and `validate.mjs` follows the kit's
validation. To get a newer version, copy `worker.mjs`, `validate.mjs` and
`telemetry-schema.json` again (keep your `wrangler.toml`), then redeploy.
