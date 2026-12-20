"""Reads, validates and writes a project's .tgma/config.json for the settings window.
Prints one JSON object. See docs/dashboard.md.

The schema is plugin/config/settings-schema.json (names, types, defaults, allowed values,
tooltips, restart flags and plan presets).

read    : every setting with its value, default, whether it is set, and whether it was
          changed by hand (differs from the preset of the plan, or from the default for a
          setting the preset does not set), and removedKeys, the keys of removed settings
          still in the file (write them as null to drop them).
preview : with --plan, what the preset changes: { changes, agents, handModified }.
write   : applies --changes (a JSON object of dotted key and value; null resets the key)
          and/or --plan (the preset; --keep-modified keeps the values changed by hand).
          Validates against the schema, refuses toolchain.* keys, runs the config lint on
          the result, and writes atomically only when there is no error and no lint finding
          (or --accept-findings). Other keys and their order stay as they are.
ticket  : files a GitHub issue (merge:present) asking to commit the local change, with the
          git diff of the file.

    python3 plugin/scripts/settings_edit.py --project-dir . --action read

--project-dir      The project's main checkout.
--action           read, preview, write or ticket.
--plan             pro, max5, max20 or other (other is read as pro).
--changes          JSON object of dotted key and value.
--keep-modified    With --plan: do not overwrite the values changed by hand.
--accept-findings  Write even when the config lint reports findings.
"""
import kit
import ps_compat
import gh_lib

import argparse
import json
import os
import shutil
import sys
import tempfile

ACTIONS = ('read', 'preview', 'write', 'ticket')
SCHEMA_FILE = os.path.join(kit.PLUGIN_ROOT, 'config', 'settings-schema.json')
CONFIG_NAME = '.tgma/config.json'
READ_ONLY_PREFIX = 'toolchain.'
# What PowerShell found in --changes when the text is a list and not an object.
ARRAY_PROPERTIES = ('Length', 'LongLength', 'Rank', 'SyncRoot', 'IsReadOnly', 'IsFixedSize', 'IsSynchronized', 'Count')

# Set by load_schema(): the schema, and its settings by key in lower case (PowerShell found
# a setting whatever the case of the key).
SCHEMA = None
ENTRIES = {}


# --- JSON as PowerShell read and wrote it ------------------------------------------------
# The settings window and the remaining PowerShell scripts read what this script prints and
# writes: the text stays the one ConvertTo-Json gave.

def _object(pairs):
    """A JSON object, refused as ConvertFrom-Json refuses it: no empty name, no two names
    that differ only by their case."""
    result = {}
    lowered = {}
    for key, value in pairs:
        if key == '':
            raise kit.KitError('The provided JSON includes a property whose name is an empty string, '
                               'this is only supported using the -AsHashTable switch.')
        first = lowered.setdefault(key.lower(), key)
        if first != key:
            raise kit.KitError('Cannot convert the JSON string because it contains keys with different '
                               'casing. Please use the -AsHashTable switch instead. The key that was '
                               "attempted to be added to the existing key '%s' was '%s'." % (first, key))
        result[key] = value
    return result


def _from_json(text):
    if not text.strip():
        return None
    try:
        return json.loads(text, object_pairs_hook=_object)
    except (ValueError, RecursionError) as error:
        raise kit.KitError('Conversion from JSON failed with error: %s' % error)


def _number(value):
    """A number as ConvertTo-Json writes it: the shortest text that reads back the same,
    with an exponent from 1E+17 (Python starts at 1e+16) and below 0.0001."""
    text = repr(value)
    if 'e' not in text:
        return text
    mantissa, _, exponent = text.partition('e')
    if int(exponent) != 16:
        return text.upper()
    sign = '-' if mantissa.startswith('-') else ''
    digits = mantissa.lstrip('-').replace('.', '')
    return sign + digits + '0' * (17 - len(digits)) + '.0'


def _string(text):
    text = json.dumps(text, ensure_ascii=False)
    for char in '\u0085  ':
        text = text.replace(char, '\\u%04x' % ord(char))
    return text


def _to_json(value, compress=False, depth=0):
    """The text of ConvertTo-Json: two spaces a level, or one line with compress."""
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, str):
        return _string(value)
    line = '' if compress else os.linesep
    inner = '' if compress else '  ' * (depth + 1)
    if isinstance(value, dict):
        if not value:
            return '{}'
        items = [inner + _string(key) + (':' if compress else ': ') + _to_json(item, compress, depth + 1) for key, item in value.items()]
        return '{' + line + (',' + line).join(items) + line + ('' if compress else '  ' * depth) + '}'
    if not value:
        return '[]'
    items = [inner + _to_json(item, compress, depth + 1) for item in value]
    return '[' + line + (',' + line).join(items) + line + ('' if compress else '  ' * depth) + ']'


def _text(value, nested=False):
    """A value in a message, as PowerShell writes it in a string."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, float):
        # PowerShell writes a number in a string with 15 significant digits.
        return ('%.15g' % value).upper()
    if isinstance(value, list):
        return 'System.Object[]' if nested else ' '.join(_text(item) for item in value)
    if isinstance(value, dict):
        return '' if nested else '@{' + '; '.join('%s=%s' % (key, _text(item, True)) for key, item in value.items()) + '}'
    return str(value)


def _unroll(value):
    """What a PowerShell statement gives for a list: nothing for an empty one, its item for
    a list of one."""
    if isinstance(value, list) and len(value) < 2:
        return value[0] if value else None
    return value


def _is_true(value):
    if isinstance(value, list):
        return _is_true(value[0]) if len(value) == 1 else bool(value)
    return True if isinstance(value, dict) else bool(value)


def _name(node, name):
    """The name under which a JSON object or a table holds 'name', whatever the case, or None."""
    if isinstance(node, dict):
        if name in node:
            return name
        for key in node:
            if key.lower() == name.lower():
                return key
    return None


def _entry(key):
    return ENTRIES.get(key.lower())


# --- Schema and config -------------------------------------------------------------------

def load_schema():
    global SCHEMA, ENTRIES
    SCHEMA = json.loads(kit.read_text(SCHEMA_FILE))
    ENTRIES = {}
    for setting in SCHEMA['settings']:
        ENTRIES[setting['key'].lower()] = setting
    return SCHEMA


def config_file(project_dir):
    return kit.config_path(project_dir)


def get_plan(name):
    n = name.lower()
    alias = (SCHEMA.get('planAliases') or {}).get(n)
    if alias is not None:
        n = alias
    if n == 'other' or n not in (SCHEMA.get('presets') or {}):
        n = 'pro'
    return n


def get_preset(name):
    """The preset of a plan as a flat table of dotted key and value."""
    flat = {}
    preset = (SCHEMA.get('presets') or {}).get(name) or {}
    for key, value in (preset.get('settings') or {}).items():
        flat[key] = value
    for group in ('roles', 'triggers'):
        for name_, fields in (preset.get(group) or {}).items():
            for field, value in fields.items():
                flat['%s.%s.%s' % (group, name_, field)] = value
    return flat


def read_config(project_dir):
    path = config_file(project_dir)
    if not os.path.exists(path):
        raise kit.KitError('%s not found in %s.' % (CONFIG_NAME, project_dir))
    config = _from_json(kit.read_text(path))
    # PowerShell read a list of one item as that item.
    return config[0] if isinstance(config, list) and len(config) == 1 else config


def get_path(object, key):
    """Returns {'found', 'value'} for a dotted key."""
    node = object
    for part in key.split('.'):
        name = _name(node, part)
        if name is None:
            return {'found': False, 'value': None}
        node = node[name]
    return {'found': True, 'value': node}


def set_path(object, key, value):
    if not isinstance(object, dict):
        return
    parts = key.split('.')
    node = object
    for part in parts[:-1]:
        name = _name(node, part)
        if name is None or not isinstance(node[name], dict):
            if name is not None:
                del node[name]
            name = part
            node[name] = {}
        node = node[name]
    name = _name(node, parts[-1])
    node[parts[-1] if name is None else name] = value


def remove_path(object, key):
    parts = key.split('.')
    chain = []
    node = object
    for part in parts[:-1]:
        name = _name(node, part)
        if name is None:
            return
        chain.append((node, name))
        node = node[name]
    name = _name(node, parts[-1])
    if name is None:
        return
    del node[name]
    # Drop the parents this left empty.
    for parent, child in reversed(chain):
        if parent[child]:
            break
        del parent[child]


def test_same(a, b):
    return _to_json(a, True) == _to_json(b, True)


def get_value_error(entry, value):
    """Why a value is not valid for its schema entry, or None. A null value is a reset."""
    if value is None:
        return None
    type_ = entry.get('type')
    integer = isinstance(value, int) and not isinstance(value, bool) and -2 ** 63 <= value < 2 ** 63
    if type_ == 'string':
        ok = isinstance(value, str)
    elif type_ == 'boolean':
        ok = isinstance(value, bool)
    elif type_ == 'integer':
        ok = integer
    elif type_ == 'number':
        ok = integer or isinstance(value, float)
    elif type_ == 'array':
        ok = isinstance(value, list)
    elif type_ == 'object':
        ok = isinstance(value, dict)
    else:
        ok = True
    if not ok:
        return '%s must be of type %s.' % (entry['key'], _text(type_))
    allowed = entry.get('allowed')
    if allowed is None:
        return None
    if isinstance(allowed, dict):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if 'min' in allowed and value < allowed['min']:
                return '%s must be at least %s.' % (entry['key'], _text(allowed['min']))
            if 'max' in allowed and value > allowed['max']:
                return '%s must be at most %s.' % (entry['key'], _text(allowed['max']))
        return None
    names = [_text(item) for item in (allowed if isinstance(allowed, list) else [allowed])]
    for item in (value if isinstance(value, list) else [value]):
        if _text(item).lower() not in [name.lower() for name in names]:
            return "%s: '%s' is not one of %s." % (entry['key'], _text(item), ', '.join(names))
    return None


def get_modified(key, config, preset):
    """What the setting is when nothing is written: the schema default."""
    found = get_path(config, key)
    if not found['found']:
        return False
    name = _name(preset, key)
    if name is not None:
        return not test_same(found['value'], preset[name])
    return not test_same(found['value'], (_entry(key) or {}).get('default'))


def get_lint_findings(config):
    """The config lint on the candidate, in a temporary project that holds only the config."""
    tmp = tempfile.mkdtemp(prefix='tgma-settings-')
    try:
        os.makedirs(kit.project_folder(tmp))
        with open(config_file(tmp), 'w', encoding='utf-8', newline='') as stream:
            stream.write(_to_json(config))
        out = kit.run(kit.script_command('lint_config', '--project-dir', tmp))
        return [line for line in out.lines if line.startswith(CONFIG_NAME)]
    finally:
        shutil.rmtree(tmp, True)


def out_json(object):
    print(_to_json(object, True))


# --- Actions -----------------------------------------------------------------------------

def settings_edit(project_dir, action='read', plan='', changes='', keep_modified=False, accept_findings=False):
    """Runs one action and returns the object the script prints. An error that stops the
    action (no config, text that is not JSON, gh that fails) is an exception."""
    load_schema()
    config = read_config(project_dir)
    if config is None:
        # An empty file: the text PowerShell stopped with.
        raise kit.KitError('Cannot index into a null array.')
    name = _name(config, 'claudePlan')
    current_plan = get_plan(_text(_unroll(config[name])) if name is not None else 'pro')

    if action == 'read':
        preset = get_preset(current_plan)
        settings = []
        for s in SCHEMA['settings']:
            found = get_path(config, s['key'])
            settings.append({
                'key': s['key'], 'type': s.get('type'), 'default': s.get('default'), 'allowed': s.get('allowed'),
                'description': s.get('description'), 'level': s.get('level'), 'restart': s.get('restart'),
                'value': _unroll(found['value'] if found['found'] else s.get('default')),
                'isSet': found['found'],
                'modified': get_modified(s['key'], config, preset),
                'readOnly': s['key'].startswith(READ_ONLY_PREFIX),
            })
            basic_name = (SCHEMA.get('basicNames') or {}).get(s['key'])
            if basic_name:
                settings[-1]['basicName'] = basic_name
        return {
            'ok': True, 'path': config_file(project_dir), 'plan': current_plan, 'plans': list(SCHEMA.get('plans') or []),
            'sensitive': True,
            'note': '%s is a sensitive path: a change made here is local. Commit it through a ticket and a PR, which is presented '
                    'and never auto merged. Toolchain commands are read-only here.' % CONFIG_NAME,
            'settings': settings,
            # Keys of removed settings still in the file: write them as null to drop them.
            'removedKeys': [key for key in (SCHEMA.get('removedKeys') or []) if get_path(config, key)['found']],
        }

    if action == 'preview':
        target = get_plan(plan)
        preset = get_preset(target)
        current_preset = get_preset(current_plan)
        diffs = []
        for key in preset:
            found = get_path(config, key)
            entry = _entry(key) or {}
            diffs.append({
                'key': key, 'from': _unroll(found['value'] if found['found'] else entry.get('default')), 'to': preset[key],
                'handModified': get_modified(key, config, current_preset),
                'restart': entry.get('restart'),
            })
        agents = []
        roles = SCHEMA['presets'][target].get('roles') or {}
        triggers = SCHEMA['presets'][target].get('triggers') or {}
        for agent in SCHEMA.get('triggerAgents') or []:
            # The periodic 'security' agent is the sweep, not the PR review.
            role = roles.get('securitySweep' if agent == 'security' else agent) or {}
            agents.append({'agent': agent, 'model': role.get('model'), 'effort': role.get('effort'),
                           'mergedPrs': (triggers.get(agent) or {}).get('mergedPrs')})
        return {'ok': True, 'plan': target, 'changes': diffs, 'agents': agents}

    if action == 'write':
        errors = []
        apply = {}
        if plan:
            target = get_plan(plan)
            preset = get_preset(target)
            current_preset = get_preset(current_plan)
            for key in preset:
                if keep_modified and get_modified(key, config, current_preset):
                    continue
                apply[key] = preset[key]
            apply[_name(apply, 'claudePlan') or 'claudePlan'] = 'other' if plan.lower() == 'other' else target
        if changes:
            parsed = _unroll(_from_json(changes))
            if isinstance(parsed, str):
                # Text that is not an object: PowerShell read the properties of the value
                # it got, and refused them as unknown settings.
                parsed = {'Length': len(parsed)}
            elif isinstance(parsed, list):
                parsed = dict.fromkeys(ARRAY_PROPERTIES, 0)
            elif not isinstance(parsed, dict):
                parsed = {}
            for key, value in parsed.items():
                apply[_name(apply, key) or key] = value
        removed = [key.lower() for key in SCHEMA.get('removedKeys') or []]
        for key in list(apply):
            # A removed setting can only be dropped (null), never set.
            if key.lower() in removed:
                if apply[key] is not None:
                    errors.append('%s was removed: send null to drop it.' % key)
                continue
            if _entry(key) is None:
                errors.append("Unknown setting '%s'." % key)
                continue
            if key.startswith(READ_ONLY_PREFIX):
                errors.append('%s is read-only here: toolchain commands are changed through a ticket and a PR.' % key)
                continue
            problem = get_value_error(_entry(key), apply[key])
            if problem:
                errors.append(problem)
        if errors:
            return {'ok': False, 'written': False, 'errors': errors, 'findings': [], 'restart': False}

        # A config that is not an object stays as it is: the lint reports it.
        candidate = read_config(project_dir)
        restart = False
        for key in apply:
            found = get_path(candidate, key)
            new = apply[key]
            entry = _entry(key)
            if new is None:
                # A reset removes the key: the default applies again.
                if found['found']:
                    remove_path(candidate, key)
                    if entry is not None and _is_true(entry.get('restart')):
                        restart = True
                continue
            if found['found'] and test_same(found['value'], new):
                continue
            set_path(candidate, key, new)
            if _is_true((entry or {}).get('restart')):
                restart = True
        findings = get_lint_findings(candidate)
        if findings and not accept_findings:
            return {'ok': True, 'written': False, 'errors': [], 'findings': findings, 'restart': restart}
        # Atomic: write beside the file, then replace it.
        kit.write_text_atomic(config_file(project_dir), _to_json(candidate) + '\n')
        return {'ok': True, 'written': True, 'errors': [], 'findings': findings, 'restart': restart}

    if action == 'ticket':
        result = kit.run(['git', '-C', project_dir, 'diff', '--', '.tgma/config.json'])
        if result.code == kit.NOT_FOUND:
            raise kit.KitError(result.err)
        diff = os.linesep.join(ps_compat.output_lines(result.out + result.err)).strip()
        if not diff:
            return {'ok': False, 'errors': ['No local change to commit.']}
        body = ("A change made in the settings window is local. Commit it to %s through a pull request.\n\n"
                '## Acceptance criteria\n- [ ] %s holds this change (the PR is presented, not auto merged).\n\n'
                '~~~diff\n%s\n~~~' % (CONFIG_NAME, CONFIG_NAME, diff))
        handle, file = tempfile.mkstemp(prefix='tgma-settings-ticket-', suffix='.md')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8', newline='') as stream:
                stream.write(body)
            out = gh_lib.gh_text(['issue', 'create', '--title', 'Commit the local change of .tgma/config.json', '--body-file', file,
                                  '--label', 'type:workflow', '--label', 'status:ready', '--label', 'merge:present'], cwd=project_dir)
            return {'ok': True, 'message': out}
        finally:
            try:
                os.remove(file)
            except OSError:
                pass

    raise kit.KitError("Unknown action '%s'." % action)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description="Reads, validates and writes a project's .tgma/config.json for the settings window.")
    parser.add_argument('--project-dir', required=True, help="The project's main checkout.")
    parser.add_argument('--action', default='read', type=str.lower, choices=ACTIONS)
    parser.add_argument('--plan', default='', help='pro, max5, max20 or other (other is read as pro).')
    parser.add_argument('--changes', default='', help='JSON object of dotted key and value.')
    parser.add_argument('--keep-modified', action='store_true', help='With --plan: do not overwrite the values changed by hand.')
    parser.add_argument('--accept-findings', action='store_true', help='Write even when the config lint reports findings.')
    arguments = parser.parse_args(argv)
    try:
        result = settings_edit(arguments.project_dir, arguments.action, arguments.plan, arguments.changes,
                               arguments.keep_modified, arguments.accept_findings)
    except Exception as error:  # Whatever stops the action is reported as JSON: the settings window reads nothing else.
        out_json({'ok': False, 'errors': [str(error)]})
        return 1
    out_json(result)
    return 0


if __name__ == '__main__':
    sys.exit(main())
