// tgma telemetry collector: POST /events and GET /export of the kit's HTTP contract, on a
// Cloudflare Worker with a D1 database. The sender's IP is never read, stored or logged.
//   DB            D1 binding (schema.sql)
//   PROJECTS      { "<project>": ["<allowed origin>", ...] }
//   EXPORT_TOKEN  secret bearer token of the export
import { validateBody } from './validate.mjs';

const PAGE_SIZE = 500;

const reply = (status, body = null, headers = {}) => new Response(body, { status, headers });
const originsOf = (env, project) => (Object.hasOwn(env.PROJECTS ?? {}, project) ? env.PROJECTS[project] : null);
const corsHeaders = (origin) => ({ 'Access-Control-Allow-Origin': origin, Vary: 'Origin' });

function preflight(request, env) {
  const origin = request.headers.get('Origin');
  if (!Object.values(env.PROJECTS ?? {}).some((origins) => origins.includes(origin))) return reply(403);
  return reply(204, null, {
    ...corsHeaders(origin),
    'Access-Control-Allow-Methods': 'POST',
    'Access-Control-Allow-Headers': 'Content-Type',
    'Access-Control-Max-Age': '86400',
  });
}

async function postEvents(request, env) {
  const { tooLarge, errors, envelopes } = validateBody(await request.text());
  if (errors.length) return reply(tooLarge ? 413 : 400, errors.join('\n'));
  // A browser always sends Origin on a cross-origin POST; a native build sends none.
  const origin = request.headers.get('Origin');
  for (const { project } of envelopes) {
    const origins = originsOf(env, project);
    if (!origins) return reply(403, `project not allowed: ${project}`);
    if (origin && !origins.includes(origin)) return reply(403, `origin not allowed for ${project}`);
  }
  // One statement for the whole batch: atomic, and within the queries allowed per request.
  await env.DB.prepare("INSERT INTO events (project, envelope) SELECT json_extract(value, '$.project'), value FROM json_each(?)")
    .bind(JSON.stringify(envelopes))
    .run();
  return reply(204, null, origin ? corsHeaders(origin) : {});
}

// Compares digests, so that the time taken tells nothing about the token.
async function hasToken(request, env) {
  if (!env.EXPORT_TOKEN) return false;
  const digest = async (text) => new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)));
  const given = await digest(request.headers.get('Authorization') ?? '');
  const expected = await digest(`Bearer ${env.EXPORT_TOKEN}`);
  return given.reduce((diff, byte, i) => diff | (byte ^ expected[i]), 0) === 0;
}

async function getExport(url, request, env) {
  if (!(await hasToken(request, env))) return reply(401);
  const project = url.searchParams.get('project');
  const since = url.searchParams.get('since') || '0';
  if (!project || !/^\d{1,15}$/.test(since)) return reply(400, 'expected ?project=<p>&since=<cursor>');
  const { results } = await env.DB.prepare('SELECT id, envelope FROM events WHERE project = ? AND id > ? ORDER BY id LIMIT ?')
    .bind(project, Number(since), PAGE_SIZE)
    .all();
  return reply(200, results.map((row) => `${row.envelope}\n`).join(''), {
    'Content-Type': 'application/x-ndjson; charset=utf-8',
    'X-Next-Cursor': String(results.length ? results[results.length - 1].id : since),
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/events' && request.method === 'OPTIONS') return preflight(request, env);
    if (url.pathname === '/events' && request.method === 'POST') return postEvents(request, env);
    if (url.pathname === '/export' && request.method === 'GET') return getExport(url, request, env);
    return reply(404);
  },
};
