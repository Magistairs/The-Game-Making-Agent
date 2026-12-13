// The kit's envelope validation (plugin/scripts/telemetry_validate.py) for a JavaScript
// collector: same rules, with the limits and refused keys read from telemetry-schema.json.
import schema from './telemetry-schema.json' with { type: 'json' };

const limits = schema['x-limits'];
const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

function forbiddenKeys(value, path) {
  if (Array.isArray(value)) return value.flatMap((item) => forbiddenKeys(item, path));
  if (!isObject(value)) return [];
  return Object.entries(value).flatMap(([name, child]) => {
    const refused = schema['x-forbiddenKeys'].includes(name.replace(/[^A-Za-z0-9]/g, '').toLowerCase());
    return [...(refused ? [path + name] : []), ...forbiddenKeys(child, `${path}${name}.`)];
  });
}

// A real UTC date: Date rolls 30 February over to March, so compare it back.
function isUtcTime(at) {
  if (typeof at !== 'string' || !new RegExp(schema.properties.at.pattern).test(at)) return false;
  const date = new Date(at);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 19) === at.slice(0, 19);
}

function envelopeErrors(envelope) {
  if (!isObject(envelope)) return ['envelope must be an object'];
  const has = (name) => Object.hasOwn(envelope, name);
  const errors = [];
  for (const name of schema.required) if (!has(name)) errors.push(`missing field: ${name}`);
  for (const name of Object.keys(envelope)) {
    if (!Object.hasOwn(schema.properties, name)) errors.push(`unknown field: ${name}`);
  }
  const format = schema.properties.format.const;
  if (has('format') && envelope.format !== format && envelope.format !== schema['x-formerFormat']) errors.push(`format must be ${format}`);
  for (const name of ['project', 'buildVersion', 'event', 'balanceHash']) {
    if (!has(name)) continue;
    const value = envelope[name];
    const rule = schema.properties[name];
    if (typeof value !== 'string' || value.length < 1) {
      errors.push(`${name} must be a non-empty string`);
      continue;
    }
    if (rule.maxLength && value.length > rule.maxLength) errors.push(`${name} is too long`);
    if (rule.pattern && !new RegExp(rule.pattern).test(value)) errors.push(`${name} has an invalid form`);
  }
  if (has('at') && !isUtcTime(envelope.at)) errors.push('at must be a UTC ISO 8601 date-time ending in Z');
  if (has('payload') && !isObject(envelope.payload)) errors.push('payload must be an object');
  for (const key of forbiddenKeys(envelope, '')) errors.push(`identifier field refused: ${key}`);
  return errors;
}

// One envelope or a batch. Returns {tooLarge, errors, envelopes}; valid when errors is empty.
export function validateBody(text) {
  const refuse = (error, tooLarge = false) => ({ tooLarge, errors: [error], envelopes: [] });
  if (new TextEncoder().encode(text).length > limits.maxBodyBytes) return refuse('body is too large', true);
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    return refuse('body is not valid JSON');
  }
  const envelopes = Array.isArray(data) ? data : [data];
  if (envelopes.length < 1) return refuse('empty batch');
  if (envelopes.length > limits.maxBatchEnvelopes) return refuse('batch is too large');
  const errors = envelopes.flatMap((envelope, i) => envelopeErrors(envelope).map((e) => `[${i}] ${e}`));
  return { tooLarge: false, errors, envelopes };
}
