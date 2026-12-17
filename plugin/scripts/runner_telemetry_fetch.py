#!/usr/bin/env python3
"""Brings the release telemetry of a project home: the new events of its collector, through
the kit's export contract (docs/telemetry.md), into .tgma/state/telemetry/<date>.jsonl.

Run by the runner at its start, never by an agent: the export token never reaches a prompt.
The runner, preview_pr.py and play_base.py first take it and the backend keys out of their
environment (hide_secrets), so no agent session and no toolchain run inherits them.
Does nothing without a `telemetry` key in .tgma/config.json ({ endpoint, keyEnv, trigger }).
Reads the token only from the environment variable named by keyEnv: it is never written to
disk or to a log. Pages through GET <endpoint>/export?project=<p>&since=<cursor> until the
cursor stops moving, keeps the envelopes that pass the kit validation (the rest is counted
and dropped: exported data is untrusted), appends them in one write to the file of the UTC
day, and only then saves the cursor (.tgma/state/telemetry/export-cursor.json). A failure
before that writes nothing and keeps the cursor. The project name sent is the name of the
project folder.
trigger "start" fetches at every runner start; "daily" (default) at most once a UTC day.
The endpoint is HTTPS; plain HTTP is accepted for a loopback address only (a local stub).

Command: runner_telemetry_fetch.py --project-dir <root> [--dry-run]
--dry-run fetches and validates, prints what would be stored, writes no file and keeps the
cursor.
"""
import argparse
import ipaddress
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import kit
import ps_compat
import redact
import telemetry_validate

# Pages fetched at most in one run: a collector that never stops moving its cursor.
MAX_PAGES = 1000
# Seconds a page may take.
TIMEOUT = 60
# The name the fetch gives itself to the collector.
USER_AGENT = 'tgma-telemetry-fetch'

# scheme://authority, then the rest. The authority is cut as urllib.request cuts it, so the
# host that is checked is the host that gets the token.
_ENDPOINT = re.compile(r'^(https?)://([^/?#]*)', re.IGNORECASE)
_AUTHORITY = re.compile(r'^(\[[0-9A-Fa-f:.]+\]|[^\[\]:@%]+)(?::([0-9]*))?$')

# The export token and backend keys taken out of the environment of this process, by variable name.
_HIDDEN = {}


class ExportError(Exception):
    """A page that could not be fetched. 'status' is the HTTP status of the answer, or
    None when there was no answer. It carries no other detail on purpose: the text of the
    fault could name a header or the address."""

    def __init__(self, status=None):
        super().__init__('The telemetry export failed.')
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirection is not followed: the token goes to the configured address only."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_setting(name, settings=None):
    """A value of the `telemetry` key as text, '' when it is missing or the key is not an
    object."""
    if isinstance(settings, dict) and ps_compat.has_member(settings, name):
        return ps_compat.to_text(ps_compat.get_member(settings, name))
    return ''


def _loopback_host(host):
    """Whether the host of an address is this machine: localhost, 127.x.x.x or [::1]."""
    if host.lower() == 'localhost':
        return True
    try:
        if host.startswith('['):
            address = ipaddress.IPv6Address(host[1:-1])
            mapped = address.ipv4_mapped
            return address.is_loopback or (mapped is not None and mapped.is_loopback)
        return ipaddress.IPv4Address(host).is_loopback
    except ValueError:
        return False


def _endpoint_host(endpoint):
    """(scheme, host) of an endpoint that is an absolute http or https address, or None.
    Blanks, control characters, a backslash and a user name before the host are refused."""
    if re.search(r'[\x00-\x20\x7f\\]', endpoint):
        return None
    match = _ENDPOINT.match(endpoint)
    if not match:
        return None
    authority = _AUTHORITY.match(match.group(2))
    if not authority:
        return None
    host, port = authority.group(1), authority.group(2)
    if port and int(port) > 65535:
        return None
    if host.startswith('['):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return None
    elif host.startswith('.') or '..' in host:
        return None
    return match.group(1).lower(), host


def test_endpoint(endpoint):
    """Whether the endpoint may get the token: an https address, or an http one on a
    loopback address."""
    found = _endpoint_host(endpoint)
    if not found:
        return False
    scheme, host = found
    return scheme == 'https' or _loopback_host(host)


def get_export_page(url, token):
    """One page of the export: (the bytes of the body, the next cursor or ''). Raises
    ExportError for anything else than a 2xx answer, a redirection included."""
    handlers = [_NoRedirect()]
    found = _endpoint_host(url)
    if found and _loopback_host(found[1]):
        # A loopback address is never asked through a proxy.
        handlers.append(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method='GET', headers={
        'Authorization': 'Bearer ' + token, 'User-Agent': USER_AGENT})
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=TIMEOUT) as response:
            body = response.read()
            cursors = response.headers.get_all('X-Next-Cursor') or []
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        raise ExportError(status) from None
    except Exception:
        raise ExportError() from None
    return body, (str(cursors[0]).strip() if cursors else '')


def _valid_line(line):
    """Whether a trimmed line of the export is one valid envelope (an object, not a batch)."""
    try:
        return bool(telemetry_validate.test_telemetry_body(line)['valid']) and line.startswith('{')
    except Exception:
        return False


def _read_json(path):
    """The file as ConvertFrom-Json gives it to a variable: an array of one value is that
    value, an empty one is nothing."""
    data = ps_compat.parse_json(ps_compat.read_all_text(path))
    if isinstance(data, list) and len(data) < 2:
        return data[0] if data else None
    return data


def hide_secrets(project_dir):
    """Takes the variables named by telemetry.keyEnv and by the keyEnv of each backend out of
    the environment of this process, so no child inherits them. fetch_telemetry still reads
    its token, backend_key.py never reads the process environment, and redact knows the
    values. Pass the main checkout: a branch could name another variable. Does nothing when
    the config cannot be read (fetch_telemetry reports that)."""
    try:
        config = _read_json(kit.config_path(project_dir))
    except (OSError, ValueError):
        return
    backends = ps_compat.get_property(config, 'backends')
    sections = [ps_compat.get_property(config, 'telemetry')]
    sections += backends.values() if isinstance(backends, dict) else []
    for section in sections:
        key_env = get_setting('keyEnv', section)
        secret = os.environ.pop(key_env, None) if key_env else None
        if secret:
            _HIDDEN[key_env] = secret
            redact.SECRETS.add(secret)


def runner_env():
    """The environment for another runner process (a lane, a restart): with what hide_secrets
    took out, which that process hides again at its start."""
    return dict(os.environ, **_HIDDEN)


def fetch_telemetry(project_dir, dry_run=False):
    """Fetches the new events of the project. Returns the lines to show (none when there is
    nothing to do). Raises kit.KitError with a message for the log: the settings are wrong,
    the token is missing or the export failed."""
    try:
        project_dir = ps_compat.resolve_path(project_dir)
    except FileNotFoundError as error:
        raise kit.KitError(str(error))
    config_path = kit.config_path(project_dir)
    if not os.path.isfile(config_path):
        return []
    try:
        if os.path.getsize(config_path) == 0:
            return []
        config = _read_json(config_path)
    except (OSError, ValueError) as error:
        raise kit.KitError(str(error))
    if config is None:
        # What PowerShell answers for a file that holds no value (blanks or null).
        raise kit.KitError('Cannot index into a null array.')
    settings = ps_compat.get_member(config, 'telemetry')
    if settings is None:
        return []

    endpoint = get_setting('endpoint', settings).rstrip('/')
    key_env = get_setting('keyEnv', settings)
    trigger = get_setting('trigger', settings) or 'daily'

    if not test_endpoint(endpoint):
        raise kit.KitError('telemetry.endpoint must be an https URL (http only for a loopback address).')
    if not re.search(r'^[A-Za-z_][A-Za-z0-9_]*$', key_env):
        raise kit.KitError('telemetry.keyEnv must name an environment variable.')
    if not any(ps_compat.equals_ignore_case(trigger, known) for known in ('start', 'daily')):
        raise kit.KitError("telemetry.trigger '{}' is not start or daily.".format(trigger))
    token = os.environ.get(key_env) or _HIDDEN.get(key_env)
    if not token:
        raise kit.KitError('The environment variable {} (telemetry.keyEnv) is not set: nothing fetched.'.format(key_env))

    folder = kit.project_path(project_dir, 'state', 'telemetry')
    cursor_path = os.path.join(folder, 'export-cursor.json')
    cursor = ''
    fetched_on = ''
    if os.path.isfile(cursor_path):
        try:
            saved = _read_json(cursor_path)
            saved_cursor = ps_compat.get_property(saved, 'cursor')
            saved_day = ps_compat.get_property(saved, 'fetchedOn')
            if isinstance(saved_cursor, str):
                cursor = saved_cursor
            if isinstance(saved_day, str):
                fetched_on = saved_day
        except (OSError, ValueError):
            cursor = ''
    today = kit.utc_now().strftime('%Y-%m-%d')
    if ps_compat.equals_ignore_case(trigger, 'daily') and fetched_on == today:
        return []

    project = os.path.basename(project_dir.rstrip('/' + os.sep))
    # A folder name that is not UTF-8 is sent as .NET reads it: with replacement characters.
    project = project.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')
    lines = []
    dropped = 0
    pages = 0
    while pages < MAX_PAGES:
        pages += 1
        url = '{}/export?project={}&since={}'.format(
            endpoint, urllib.parse.quote(project, safe=''),
            urllib.parse.quote(cursor.encode('utf-8', 'replace'), safe=''))
        try:
            body, next_cursor = get_export_page(url, token)
        except ExportError as error:
            # Never the text of the fault: only the status, so no header or URL detail reaches a log.
            status = ' (HTTP {})'.format(error.status) if error.status else ''
            raise kit.KitError('The telemetry export failed{}: nothing stored, the cursor is kept.'.format(status)) from None
        for line in re.split(r'\r?\n', body.decode('utf-8', 'replace')):
            # Trimmed as .NET trims, before the check: the JSON reader of the PowerShell
            # version takes those blanks around a value, the one of Python does not.
            line = ps_compat.trim(line)
            if not line:
                continue
            if _valid_line(line):
                lines.append(line)
            else:
                dropped += 1
        if not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor

    count = len(lines)
    message = 'Telemetry: {} event(s) fetched, {} refused.'.format(count, dropped)
    if dry_run:
        return ['Dry run: {} Nothing written, cursor kept.'.format(message)]

    os.makedirs(folder, exist_ok=True)
    if count > 0:
        with open(os.path.join(folder, today + '.jsonl'), 'a', encoding='utf-8', newline='') as handle:
            handle.write('\n'.join(lines) + '\n')
    # The cursor moves only now, after the complete write: a crash before it re-fetches, never loses.
    temporary = cursor_path + '.tmp'
    with open(temporary, 'w', encoding='utf-8', newline='') as handle:
        handle.write(kit.to_json({'cursor': cursor, 'fetchedOn': today}, None))
    os.replace(temporary, cursor_path)
    return [message]


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description="Fetches the new release telemetry events of a project from its collector.")
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--dry-run', action='store_true')
    options = parser.parse_args(argv)
    try:
        for line in fetch_telemetry(options.project_dir, options.dry_run):
            print(line)
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
