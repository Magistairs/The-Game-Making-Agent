"""Pure validation of tgma.telemetry/1 envelopes (see docs/telemetry.md). Import it, then:
  test_telemetry_body(text)        -> {'valid': bool, 'errors': [...]} for one envelope or a batch
  test_telemetry_envelope(object)  -> list of errors (empty when valid)
The limits and the refused identifier keys come from plugin/config/telemetry-schema.json.
"""
import kit

import datetime
import json as json_lib
import os
import re
import unicodedata

TELEMETRY_SCHEMA = kit.read_json(os.path.join(kit.PLUGIN_ROOT, 'config', 'telemetry-schema.json'))

# The PowerShell version read the body with ConvertFrom-Json, which turns a text that looks
# like a date into a date before any check: such a value is no longer a string there. The
# same texts are recognised here, so that both versions refuse and accept the same bodies.
_ISO_DATE = re.compile(r'(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.(\d{1,7}))?([Zz]|[+-]\d{2}(:?\d{2})?)?')
_MICROSOFT_DATE = re.compile(r'/Date\(-?\d+([+-]\d{4})?\)/')


def _real_date(year, month, day, hour, minute, second, fraction):
    """True for a date that exists. 24:00:00 is the end of the day, as the JSON reader of
    PowerShell accepts it."""
    if hour == 24:
        if minute or second or fraction.strip('0'):
            return False
        hour = 0
    try:
        datetime.datetime(year, month, day, hour, minute, second)
    except ValueError:
        return False
    return True


def _json_date_kind(value):
    """'utc', 'other' or None: what ConvertFrom-Json makes of this JSON string (a UTC date,
    a date of another kind, or a plain string)."""
    if not isinstance(value, str) or not value.isascii():
        return None
    found = _MICROSOFT_DATE.fullmatch(value)
    if found:
        return 'other' if found.group(1) else 'utc'
    found = _ISO_DATE.fullmatch(value)
    if not found:
        return None
    numbers = [int(found.group(index)) for index in range(1, 7)]
    if not _real_date(*numbers, fraction=found.group(8) or ''):
        return None
    zone = found.group(9)
    if zone in ('Z', 'z'):
        return 'utc'
    return 'other'


def _is_string(value):
    return isinstance(value, str) and _json_date_kind(value) is None


def _utf16_length(text):
    # .NET counts UTF-16 code units: a character outside the basic plane counts for two.
    return len(text.encode('utf-16-le', 'surrogatepass')) // 2


def _find(envelope, name):
    """(found, value) of a field, ignoring case as PowerShell property access does."""
    lowered = name.lower()
    for key, value in envelope.items():
        if key.lower() == lowered:
            return True, value
    return False, None


def get_telemetry_forbidden_keys(value, path):
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            norm = re.sub(r'[^A-Za-z0-9]', '', key).lower()
            name = format_telemetry_key(key)
            if norm in TELEMETRY_SCHEMA['x-forbiddenKeys']:
                found.append('{}{}'.format(path, name))
            found.extend(get_telemetry_forbidden_keys(item, '{}{}.'.format(path, name)))
    elif isinstance(value, list):
        for item in value:
            found.extend(get_telemetry_forbidden_keys(item, path))
    return found


# Key names come from the sender: no control or line-break characters, 40 characters at most.
def format_telemetry_key(name):
    # .NET sees a character outside the basic plane as two surrogates, which are of the
    # control class: it is dropped too.
    clean = ''.join(
        char for char in name
        if ord(char) <= 0xFFFF and not unicodedata.category(char).startswith('C')
        and unicodedata.category(char) not in ('Zl', 'Zp'))
    return clean[:40]


# The schema's patterns end in '$' (ECMA); in Python that also matches before a final newline.
def get_telemetry_pattern(pattern):
    return re.sub(r'\$\Z', lambda _found: r'\Z', pattern)


def test_telemetry_project(name):
    """Whether a text is a project name of the envelope (telemetry.project in the config)."""
    pattern = get_telemetry_pattern(TELEMETRY_SCHEMA['properties']['project']['pattern'])
    return isinstance(name, str) and re.search(pattern, name) is not None


def test_telemetry_envelope(envelope):
    errors = []
    if not isinstance(envelope, dict):
        return ['envelope must be an object']
    schema = TELEMETRY_SCHEMA
    # PowerShell lists the names of an object without any field as one empty name, which is
    # then reported as an unknown field.
    names = list(envelope.keys()) or ['']
    for required in schema['required']:
        if required not in names:
            errors.append('missing field: {}'.format(required))
    for name in names:
        if name not in schema['properties']:
            errors.append('unknown field: {}'.format(format_telemetry_key(name)))
    expected = schema['properties']['format']['const']
    has_format, value = _find(envelope, 'format')
    if has_format and (not isinstance(value, str) or value != expected):
        errors.append('format must be {}'.format(expected))
    for field in ('project', 'buildVersion', 'event', 'balanceHash', 'runId'):
        found, value = _find(envelope, field)
        if not found:
            continue
        rules = schema['properties'][field]
        if not _is_string(value) or len(value) < 1:
            errors.append('{} must be a non-empty string'.format(field))
            continue
        if rules.get('maxLength') and _utf16_length(value) > rules['maxLength']:
            errors.append('{} is too long'.format(field))
        if rules.get('pattern') and not re.search(get_telemetry_pattern(rules['pattern']), value):
            errors.append('{} has an invalid form'.format(field))
    has_at, at = _find(envelope, 'at')
    if has_at:
        # ConvertFrom-Json already turned ISO 8601 strings into dates: only a 'Z' one was UTC.
        kind = _json_date_kind(at)
        if kind is not None:
            utc = kind == 'utc'
        else:
            utc = (isinstance(at, str)
                   and re.search(get_telemetry_pattern(schema['properties']['at']['pattern']), at) is not None
                   and _parses_as_date(at))
        if not utc:
            errors.append('at must be a UTC ISO 8601 date-time ending in Z')
    has_payload, payload = _find(envelope, 'payload')
    if has_payload and not isinstance(payload, dict):
        errors.append('payload must be an object')
    for key in get_telemetry_forbidden_keys(envelope, ''):
        errors.append('identifier field refused: {}'.format(key))
    return errors


def _parses_as_date(text):
    """A text of the schema's form whose date exists (what DateTimeOffset.TryParse checked)."""
    if not text.isascii():
        return False
    numbers = [int(part) for part in re.findall(r'\d+', text)[:6]]
    if numbers[3] == 24:
        return False
    return _real_date(*numbers, fraction='')


def _object(pairs):
    """Builds a JSON object as ConvertFrom-Json does: it refuses an empty key and two keys
    that differ only in case; of two identical keys the last one wins."""
    result = {}
    lowered = {}
    for key, value in pairs:
        if key == '':
            raise ValueError('empty key')
        if lowered.setdefault(key.lower(), key) != key:
            raise ValueError('keys with different casing')
        result[key] = value
    return result


def test_telemetry_body(json):
    limits = TELEMETRY_SCHEMA['x-limits']
    if len(json.encode('utf-8', 'surrogatepass')) > limits['maxBodyBytes']:
        return {'valid': False, 'errors': ['body is too large']}
    try:
        # An empty text is no value at all, which is then refused as 'not an object'.
        data = json_lib.loads(json, object_pairs_hook=_object) if json.strip() else None
    except (ValueError, RecursionError):
        return {'valid': False, 'errors': ['body is not valid JSON']}
    items = data if isinstance(data, list) else [data]
    if len(items) < 1:
        return {'valid': False, 'errors': ['empty batch']}
    if len(items) > limits['maxBatchEnvelopes']:
        return {'valid': False, 'errors': ['batch is too large']}
    errors = []
    for index, item in enumerate(items):
        for error in test_telemetry_envelope(item):
            errors.append('[{}] {}'.format(index, error))
    return {'valid': len(errors) == 0, 'errors': errors}
