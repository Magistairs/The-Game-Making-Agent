"""What the settings window shows, as plain data: no widget, no display.

dashboard.py draws what these functions return. Each one takes the answer of settings_edit
(or of an action) and returns texts, rows and questions as dicts and lists, so that the
tests check the content of the window without opening one. The command of the buttons that
change the configuration is built here too: settings_edit, the entry point shared with the
skills.
"""
import kit

import json
import os
import re

ON_WINDOWS = os.name == 'nt'

REFRESH_SECONDS = 5  # how often the pause flag is read again
DEFAULT_SIZE = (620, 620)
MIN_SIZE = (360, 380)
CAPTURE_SIZE = (820, 760)
CAPTURE_NAME = 'dashboard-settings.png'
DISABLED_MESSAGE = 'The project is disabled. The tray and this window close in a moment.'

# The colours of the window, for the light and the dark theme of the system.
PALETTES = {
    'light': {'back': '#f3f3f3', 'panel': '#ffffff', 'fore': '#202020', 'muted': '#606060',
              'border': '#c8c8c8', 'select': '#cfe3fa', 'button': '#e6e6e6', 'tipBack': '#ffffe1', 'tipFore': '#202020'},
    'dark': {'back': '#202020', 'panel': '#2d2d2d', 'fore': '#ebebeb', 'muted': '#a0a0a0',
             'border': '#505050', 'select': '#234a70', 'button': '#3a3a3a', 'tipBack': '#3a3a3a', 'tipFore': '#ebebeb'},
}


def _text(value):
    return '' if value is None else str(value)


def _list(value):
    return value if isinstance(value, list) else []


# ---------------------------------------------------------------- small texts

def project_name(project_dir):
    return _text(project_dir).rstrip('\\/').replace('\\', '/').rsplit('/', 1)[-1] or 'tgma'


def window_title(project_dir):
    return 'The Game Making Agent : {}'.format(project_name(project_dir))


def failed_doc(error):
    """The answer of an action that could not run or print JSON."""
    return {'ok': False, 'message': 'The action failed: {}'.format(error), 'errors': [str(error)]}


# ---------------------------------------------------------------- the bar

def pause_button(paused):
    """(the action of the button, its text): Pause after current work, or Resume runner while paused. The
    texts are those of the tray's lines."""
    return ('resume', 'Resume runner') if paused else ('pause', 'Pause after current work')


def drain_button(draining):
    """(the action of the button, its text): Finish PRs, then pause, or Stop draining while the drain flag is
    set. The texts are those of the tray's lines."""
    return ('stop-draining', 'Stop draining') if draining else ('drain', 'Finish PRs, then pause')


def disable_question(text):
    """(title, text) of the confirmation of Disable project...: the question of the tray's
    line, whose first paragraph is the title."""
    title, _separator, rest = text.partition('\n\n')
    return title, rest


# ---------------------------------------------------------------- window place

def config_dir():
    """The folder of the user's tgma files: the place and size of the windows, and the files
    that keep one window per project."""
    if ON_WINDOWS:
        base = os.environ.get('APPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Roaming')
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')
    return os.path.join(base, kit.NAME)


def settings_path():
    return os.path.join(config_dir(), 'dashboard.json')


def read_window_settings():
    value = kit.read_json(settings_path(), default=None)
    return value if isinstance(value, dict) else {}


def window_geometry(saved, project_dir):
    """Where the window of a project opens: {width, height} and, when they were saved, x
    and y."""
    windows = saved.get('windows') if isinstance(saved.get('windows'), dict) else {}
    place = windows.get(project_dir) if isinstance(windows.get(project_dir), dict) else saved

    def number(name, default):
        value = place.get(name)
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default

    geometry = {'width': max(MIN_SIZE[0], number('width', DEFAULT_SIZE[0])),
                'height': max(MIN_SIZE[1], number('height', DEFAULT_SIZE[1]))}
    if number('x', None) is not None and number('y', None) is not None:
        geometry['x'], geometry['y'] = number('x', 0), number('y', 0)
    return geometry


def with_window_geometry(saved, project_dir, x, y, width, height):
    """The settings with the place of one project's window replaced."""
    saved = dict(saved)
    windows = dict(saved['windows']) if isinstance(saved.get('windows'), dict) else {}
    windows[project_dir] = {'x': int(x), 'y': int(y), 'width': int(width), 'height': int(height)}
    saved['windows'] = windows
    return saved


# ---------------------------------------------------------------- settings

PLANS = (('pro', 'Pro'), ('max5', 'Max'), ('max20', 'Ultra'), ('other', 'Other'))
BASIC_SETTINGS = ('pauseWhenUserActiveMinutes', 'window', 'autoMerge.fixes', 'autoMerge.featureChanges',
                  'autoMerge.newFeatures')
SETTING_GROUPS = ('Runner', 'Roles', 'Triggers', 'Merge lanes', 'Toolchain (read-only)')


def settings_group(key):
    """The group of an advanced setting."""
    if key.startswith('roles.'):
        return 'Roles'
    if key.startswith('triggers.'):
        return 'Triggers'
    if key.startswith('autoMerge.'):
        return 'Merge lanes'
    if key.startswith('toolchain.'):
        return 'Toolchain (read-only)'
    return 'Runner'


def settings_tooltip(setting):
    allowed = setting.get('allowed')
    if isinstance(allowed, dict):
        allowed_text = ', '.join('{} {}'.format(name, allowed[name]) for name in ('min', 'max') if name in allowed)
    elif isinstance(allowed, list):
        allowed_text = ', '.join(str(value) for value in allowed)
    else:
        allowed_text = 'any {}'.format(setting.get('type'))
    text = '{}\nDefault: {}\nAllowed: {}'.format(setting.get('description'), json.dumps(setting.get('default')),
                                               allowed_text)
    if setting.get('restart'):
        text += '\nNeeds a runner restart.'
    return text


def editor_text(row, value):
    """A value as the editor of a settings row shows it: a boolean for a switch, else text."""
    kind = row['editor']
    if kind == 'hours':
        value = value if isinstance(value, dict) else {}
        return tuple(_text(value.get(key)) for key in ('start', 'end'))
    if kind == 'switch':
        return bool(value)
    if kind == 'choice':
        return str(value) if value is not None and str(value) in row['choices'] else ''
    if kind == 'number':
        if value is None:
            return ''
        if isinstance(value, bool):
            return json.dumps(value)  # int(True) is 1: the box would hide the wrong value
        try:
            return str(int(value)) if row['type'] == 'integer' or float(value) == int(value) else str(value)
        except (TypeError, ValueError, OverflowError):
            return str(value)  # not a number: shown as the file holds it, and Save names the setting
    if kind == 'text':
        return '' if value is None else str(value)
    return json.dumps(value)


def editor_value(row, shown):
    """The value that the editor of a settings row holds. ValueError says what is wrong."""
    kind = row['editor']
    if kind == 'hours':
        if tuple(shown) == row['shown']:
            return row['value']
        start, end = (text.strip() for text in shown)
        if not start and not end:
            return None
        if not all(re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', text) for text in (start, end)):
            raise ValueError('{} needs two times in HH:MM, or both empty.'.format(row['label']))
        value = dict(row['value']) if isinstance(row['value'], dict) else {}
        return dict(value, start=start, end=end)
    if kind == 'switch':
        return bool(shown)
    text = _text(shown)
    if kind in ('choice', 'text'):
        return text or None
    if kind == 'number':
        if not text.strip():
            return None
        try:
            return int(text.strip()) if row['type'] == 'integer' else float(text.strip())
        except ValueError:
            raise ValueError('{} is not a number.'.format(row['key']))
    try:
        return json.loads(text or 'null')
    except ValueError:
        raise ValueError('{} is not valid JSON.'.format(row['key']))


def settings_row(setting, advanced=False):
    """One setting: its label, its tooltip, the kind of editor and what it shows."""
    key, kind, allowed = setting['key'], setting.get('type'), setting.get('allowed')
    name = key if advanced else setting.get('basicName') or key
    label = name + (' *' if setting.get('modified') else '') + (' (restart)' if advanced and setting.get('restart') else '')
    row = {'key': key, 'type': kind, 'label': label, 'bold': bool(setting.get('modified')),
           'tooltip': settings_tooltip(setting), 'value': setting.get('value'), 'default': setting.get('default'),
           'isSet': bool(setting.get('isSet')), 'readOnly': bool(setting.get('readOnly')), 'choices': [],
           'defaultText': 'default: {}'.format(json.dumps(setting.get('default'))) if advanced else ''}
    if not advanced:
        row['tooltip'] += '\nConfig key: ' + key
    if not advanced and key == 'window':
        row['editor'] = 'hours'
    elif kind == 'boolean':
        row['editor'] = 'switch'
    elif isinstance(allowed, list) and kind == 'string':
        row['editor'] = 'choice'
        row['choices'] = [str(item) for item in allowed] + ['']
        if row['value'] is not None and str(row['value']) not in row['choices']:
            # A stored value outside the list stays shown: Save must not remove it unasked.
            row['choices'].insert(-1, str(row['value']))
    elif kind in ('integer', 'number'):
        row['editor'] = 'number'
        limits = allowed if isinstance(allowed, dict) else {}
        row['min'], row['max'] = limits.get('min', -1e9), limits.get('max', 1e9)
        row['step'] = 1 if kind == 'integer' else 0.5
    elif kind == 'string':
        row['editor'] = 'text'
    else:
        row['editor'] = 'json'
    row['shown'] = editor_text(row, row['value'])
    return row


def reset_state(row, shown):
    """The Reset button of a row: {enabled, tip}. There is something to reset when the key
    is stored or what the editor shows differs from what was loaded."""
    enabled = row['isSet'] or shown != row['shown']
    text = 'Puts the default back: {}' if enabled else 'Already the default: {}'
    return {'enabled': enabled, 'tip': text.format(json.dumps(row['default']))}


def settings_view(data):
    """The settings page: {ok, status, note, plan, plans, planTip, basic, groups}. 'basic'
    holds rows, 'groups' holds {title, rows}. A setting of 'basic' is also in its group."""
    if not data.get('ok'):
        return {'ok': False, 'note': '', 'plan': '', 'plans': list(PLANS), 'planTip': '', 'basic': [], 'groups': [],
                'status': 'Could not read the settings: {}'.format('; '.join(_text(e) for e in _list(data.get('errors'))))}
    settings = [setting for setting in _list(data.get('settings')) if isinstance(setting, dict)]
    by_key = {setting['key']: setting for setting in settings}
    plan = by_key['claudePlan'].get('value') if 'claudePlan' in by_key else data.get('plan')
    groups = {}
    for setting in settings:
        groups.setdefault(settings_group(setting['key']), []).append(settings_row(setting, advanced=True))
    return {
        'ok': True,
        'status': '',
        'note': data.get('note') or '',
        'plan': 'max5' if plan == 'max' else _text(plan),
        'plans': list(PLANS),
        'planTip': by_key['claudePlan'].get('description') if 'claudePlan' in by_key else 'Your Claude plan.',
        'basic': [settings_row(by_key[key]) for key in BASIC_SETTINGS if key in by_key],
        'groups': [{'title': '{} ({})'.format(name, len(groups[name])), 'rows': groups[name]}
                   for name in SETTING_GROUPS if name in groups],
    }


def collect_settings_changes(entries, reset=()):
    """The keys whose editor differs from the loaded value, or that were reset: {key:
    value}, None for a key to remove. 'entries' holds (row, what its editor shows) for
    every row of the page. ValueError names the editor that holds no valid value."""
    by_key = {}
    for row, shown in entries:
        by_key.setdefault(row['key'], []).append((row, shown))
    changes = {}
    for key, items in by_key.items():
        setting = items[0][0]
        if setting['readOnly']:
            continue
        edited = [(row, shown) for row, shown in items if shown != row['shown']]
        # A row nobody touched must not stand against the corrected or reset one: it may hold no valid value.
        for row, shown in edited or ([] if key in reset else items):
            now = editor_value(row, shown)
            # True == 1: a number typed over a stored boolean is still an edit.
            wrong_kind = row['editor'] == 'number' and isinstance(setting['value'], bool)
            if (now != setting['value'] or wrong_kind) and not (key in reset and now == setting['default']):
                if key in changes and changes[key] != now:
                    raise ValueError('{} has conflicting edits in Basic and Advanced.'.format(key))
                changes[key] = now
        if key in reset and key not in changes and setting['isSet']:
            changes[key] = None
    return changes


def settings_edit_state(entries, reset=(), plan_pending=False, local_change=False):
    """Count changed keys, including invalid edits, and describe the available actions.
    'local_change': the config file differs from the committed one."""
    by_key = {}
    for row, shown in entries:
        by_key.setdefault(row['key'], []).append((row, shown))
    count = 0
    for items in by_key.values():
        try:
            changed = bool(collect_settings_changes(items, reset))
        except ValueError:
            changed = True
        count += int(changed)
    return {'count': count, 'save': count > 0, 'ticket': count == 0 and local_change,
            'applyPlan': plan_pending}


def plan_question(preview):
    """What 'Apply plan...' asks: {ok, error, title, text, hand, keepTitle, keepText}."""
    if not preview.get('ok'):
        return {'ok': False, 'error': 'Preview failed: {}'.format('; '.join(_text(e) for e in _list(preview.get('errors'))))}
    lines = ['{}: model {}, effort {}, runs every {} merged PRs'.format(
        agent.get('agent'), agent.get('model'), agent.get('effort'), agent.get('mergedPrs'))
        for agent in _list(preview.get('agents'))]
    changed = [change for change in _list(preview.get('changes')) if change.get('from') != change.get('to')]
    lines += ['', '{} setting(s) change.'.format(len(changed))]
    if any(change.get('restart') for change in changed):
        lines.append('A runner restart is needed.')
    hand = [change.get('key') for change in _list(preview.get('changes')) if change.get('handModified')]
    return {'ok': True, 'error': '', 'title': 'Apply the {} plan?'.format(dict(PLANS).get(preview.get('plan'), preview.get('plan'))),
            'text': '\n'.join(lines), 'hand': hand, 'keepTitle': 'Keep your own values?',
            'keepText': 'Changed by hand: {}.\n\nYes keeps them, No replaces them with the plan.'.format(', '.join(hand))}


def lint_question(answer):
    """The findings of the config lint to confirm before a save, or '' when it has none."""
    if answer.get('ok') and not answer.get('written') and answer.get('findings'):
        return '\n'.join(_text(line) for line in answer['findings']) + '\n\nSave anyway?'
    return ''


def save_result(answer):
    """(saved, the status line) after a write of the settings."""
    if not answer.get('ok') or not answer.get('written'):
        return False, 'Not saved: {}'.format('; '.join(_text(e) for e in _list(answer.get('errors')) or ['nothing written']))
    return True, 'Saved locally.' + (' A runner restart is needed for some of these.' if answer.get('restart') else '')


def ticket_result(answer):
    return answer.get('message') or '; '.join(_text(e) for e in _list(answer.get('errors')))


def settings_command(project_dir, action, plan='', changes=None, keep_modified=False, accept=False):
    """The settings page: settings_edit reads, checks and writes .tgma/config.json."""
    command = kit.script_command('settings_edit', '--project-dir', project_dir, '--action', action)
    if plan:
        command += ['--plan', plan]
    if changes:
        command.append('--changes=' + json.dumps(changes))
    if keep_modified:
        command.append('--keep-modified')
    if accept:
        command.append('--accept-findings')
    return command
