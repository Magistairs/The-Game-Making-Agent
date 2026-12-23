"""Finds mechanical problems in a project's agents, skills, rules and config, with no
Claude call. See docs/lint.md.

Prints one finding per line, "<file>: <check>: <message>", and writes the same list to
<project-dir>/.tgma/state/lint.json. A notice (something that works and could be better) is
printed as "notice: <file>: <check>: <message>" and has "level": "notice" in the list. It
changes nothing else. Exit code: 0 when clean or with notices only, 1 when there are
findings, 2 when the lint itself failed.

    python3 lint_config.py --project-dir <root of the project to check>
"""
import design_docs
import generated_assets
import kit
import ps_compat
import toolchain_line

import argparse
import json
import os
import re
import sys
import unicodedata

CONFIG_NAME = '.tgma/config.json'
# From the cheapest to the most expensive. A model is recognised by the family in its name.
MODEL_FAMILIES = ['haiku', 'sonnet', 'opus', 'fable']
EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max']
# Default model and effort of the analysis roles, as the schema sets them. They must not go
# below their model. Keys are in lower case.
ROLE_POLICY = {
    'securitysweep': {'model': 'opus', 'effort': 'high'},
    'improver': {'model': 'opus', 'effort': 'high'},
    'gardener': {'model': 'opus', 'effort': 'medium'},
    'designer': {'model': 'opus', 'effort': 'medium'},
}
PHASES = ['define', 'prototype', 'production', 'expansion', 'release', 'live']
WATCHED_SESSIONS = ['plugin', 'all']
READ_ONLY_TOOLS = ['Read', 'Grep', 'Glob']
# The agents that judge logic or code, with those of lint.implementationAgents.
JUDGING_AGENTS = ['reviewer', 'security', 'designer', 'gardener', 'improver', 'playtester']
HAIKU_RULE = ('An agent whose job involves judging logic or code (implementation, review, security, design) must not '
              'use haiku; haiku is allowed for agents that only read, search or summarise text.')
# The main design doc of a game or a tool, which every designer run reads whole.
MAIN_DESIGN_DOCS = ['docs/design/game.md', 'docs/design/product.md']
MAX_DESIGN_DOC_CHARS = 40000
# The settings of the toolchain block that hold a line the kit starts.
TOOLCHAIN_LINES = ['install', 'build', 'test', 'testChanged', 'headless', 'capture', 'serve', 'play', 'balance', 'metrics']
# The scripts that start a project, and the files that name them: file, key, program.
START_SCRIPTS = ['start', 'app', 'dev']
START_MANIFESTS = [('package.json', 'scripts', 'npm run'), ('deno.json', 'tasks', 'deno task')]
# Lines that a skill or an agent must repeat because it is read alone, lowercase with single
# spaces. A duplicate of one of these is not a finding. See docs/lint.md.
SHARED_LINES = frozenset([
    'in the language they write in, question, option labels and descriptions',
    'talk to the user in the language they write in, question, option labels and descriptions included. write the issue in',
    '`documentlanguage` from `.tgma/config.json` (default: english).',
    'first fix the projects you cover and what `<project>` means, as',
    'first run the *installed processes* step of the',
    'when a ticket gives both a constant value and a measured target (such as an average over',
    'simulated runs), the target is the acceptance criterion and the value is a starting point,',
    'written outside the criteria; the ticket names the commit the numbers were measured on. a',
    'ticket that only fixes a constant, with no measured target, keeps the value as its criterion.',
])
# Generic filler text, banned outside code blocks. See docs/lint.md.
# The apostrophe is straight or curly (U+2019).
GENERIC_TEXT = re.compile((
    r'\b(?:seamless(?:ly)?|robust(?:ly)?|delv(?:e|es|ing)|'
    r'in today[APOS]s fast-paced world|cutting-edge|state-of-the-art|game-chang(?:er|ing)|'
    r'unleash(?:es|ing)?|unlock the power|elevate your|embark on|tapestry|revolutioniz(?:e|es|ing)|'
    r'effortless(?:ly)?|it[APOS]s worth noting)\b').replace('[APOS]', "['’]"), re.IGNORECASE)

# The state of one run. main() sets them before any check: the functions below read them,
# as the PowerShell functions read the variables of their script.
FINDINGS = []
LINT = None
ROLES = None
ROOT_PREFIX = ''
MAX_EFFORT = 'medium'
MAX_TURNS_LIMIT = 150

# One JSON token. A string is one character or one escape at a time, so a string that is
# never closed is refused at once.
_TOKEN = re.compile(
    r'(?:(?P<ws>[ \t\r\n]+)'
    r'|(?P<str>"(?:[^"\\\x00-\x1F]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*")'
    r'|(?P<val>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null)'
    r'|(?P<punct>[{}\[\]:,]))')


def _text(value, nested=False):
    """A value in a message, as PowerShell writes it in a string."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, float):
        text = repr(value)
        if 'e' in text:
            return text.upper()
        if text.endswith('.0'):
            text = text[:-2]
            digits = text.lstrip('-')
            if len(digits) > 15:
                mantissa = digits.rstrip('0')
                text = ('-' if value < 0 else '') + mantissa[0] + \
                    ('.' + mantissa[1:] if len(mantissa) > 1 else '') + 'E+' + str(len(digits) - 1)
        return text
    if isinstance(value, list):
        if nested:
            return 'System.Object[]'
        return ' '.join(_text(item) for item in value)
    if isinstance(value, dict):
        if nested:
            return ''
        return '@{' + '; '.join('%s=%s' % (key, _text(item, True)) for key, item in value.items()) + '}'
    return str(value)


def _utf16_length(text):
    """The length PowerShell gives: a character outside the basic plane counts for two."""
    return len(text) + sum(1 for char in text if ord(char) > 0xFFFF)


def _read_all_text(path):
    """The text of a file as [IO.File]::ReadAllText gives it: the byte order mark tells the
    encoding, UTF-8 without one, and a wrong byte becomes U+FFFD."""
    with open(path, 'rb') as stream:
        data = stream.read()
    if data.startswith(b'\xff\xfe') or data.startswith(b'\xfe\xff'):
        return data.decode('utf-16', errors='replace')
    return data.decode('utf-8-sig', errors='replace')


def _unroll(value):
    """What a PowerShell function hands back: an empty list is nothing, a list of one item
    is that item."""
    if isinstance(value, list):
        if not value:
            return None
        if len(value) == 1:
            return value[0]
    return value


def _is_true(value):
    """PowerShell's '<value> -eq $true'."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() == 'true'
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, list):
        return any(_is_true(item) for item in value)
    return False


def _has_key(node, name):
    return isinstance(node, dict) and any(key.lower() == name.lower() for key in node)


def _object(pairs):
    """A JSON object, refused as ConvertFrom-Json refuses it: no empty name, no two names
    that differ only by their case."""
    result = {}
    lowered = {}
    for key, value in pairs:
        if key == '':
            raise ValueError('The provided JSON includes a property whose name is an empty string, '
                             'this is only supported using the -AsHashTable switch.')
        first = lowered.setdefault(key.lower(), key)
        if first != key:
            raise ValueError('Cannot convert the JSON string because it contains keys with different '
                             'casing. Please use the -AsHashTable switch instead. The key that was '
                             "attempted to be added to the existing key '%s' was '%s'." % (first, key))
        result[key] = value
    return result


def add_finding(file, check, message, notice=False):
    """Adds a finding. A notice ('level': 'notice') tells about something that works and
    could be better: it is listed, and never counts as a problem (exit code, settings edit)."""
    finding = {'file': file, 'check': check, 'message': re.sub(r'[\r\n]+', ' ', message)}
    if notice:
        finding['level'] = 'notice'
    FINDINGS.append(finding)


def get_opt(object, name, default):
    if isinstance(object, dict):
        for key, value in object.items():
            if key.lower() == name.lower():
                if value is not None:
                    return _unroll(value)
                break
    return default


def get_json_error(text):
    """Why the text is not strict JSON, or None."""
    open_ = []
    # What may come next: value, first-value, key, first-key, colon, next or end.
    expect = 'value'
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        line = text.count('\n', 0, position) + 1
        if not match:
            return 'unexpected character at line %d' % line
        position = match.end()
        if match.group('ws') is not None:
            continue
        value = match.group(0)
        is_value = expect in ('value', 'first-value')
        is_text = match.group('str') is not None
        ok = False
        if is_text and expect in ('key', 'first-key'):
            ok = True
            expect = 'colon'
        elif is_text or match.group('val') is not None:
            ok = is_value
            expect = 'next' if open_ else 'end'
        elif value in ('{', '['):
            ok = is_value
            open_.append(value)
            expect = 'first-key' if value == '{' else 'first-value'
        elif value in ('}', ']'):
            opening = '['
            empty = 'first-value'
            if value == '}':
                opening = '{'
                empty = 'first-key'
            ok = bool(open_) and open_[-1] == opening and expect in ('next', empty)
            if ok:
                open_.pop()
                expect = 'next' if open_ else 'end'
        elif value == ':':
            ok = expect == 'colon'
            expect = 'value'
        else:
            ok = expect == 'next'
            expect = 'key' if ok and open_[-1] == '{' else 'value'
        if not ok:
            return "unexpected '%s' at line %d" % (value, line)
    if expect != 'end':
        return 'unexpected end of file'
    return None


def read_config(path):
    """The project's config, or None if it is missing or invalid (the defaults then apply)."""
    if not os.path.isfile(path):
        return None
    text = _read_all_text(path)
    reason = get_json_error(text)
    if not reason and not text.lstrip().startswith('{'):
        reason = 'the top level is not an object'
    if not reason:
        try:
            return json.loads(text, object_pairs_hook=_object)
        except (ValueError, RecursionError) as error:
            reason = str(error)
    add_finding(CONFIG_NAME, 'config-json', 'Invalid JSON: %s. The default limits apply.' % reason)
    return None


def get_model_rank(model):
    for index, family in enumerate(MODEL_FAMILIES):
        if family in model.lower():
            return index
    # An unknown model counts as above every limit.
    return len(MODEL_FAMILIES)


def get_effort_rank(effort):
    if effort.lower() in EFFORTS:
        return EFFORTS.index(effort.lower())
    return len(EFFORTS)


def get_setting(name, default, allowed=None):
    """A setting of the "lint" section, or its default if it is absent or unusable."""
    value = get_opt(LINT, name, None)
    if value is None:
        return default
    if allowed:
        if _text(value).lower() in allowed:
            return _text(value).lower()
        wanted = 'one of ' + ', '.join(allowed)
    else:
        number = kit.parse_int32(_text(value))
        if number is not None and number > 0:
            return number
        wanted = 'a positive integer'
    add_finding(CONFIG_NAME, 'lint-setting', "lint.%s '%s' is not %s. Using %s." % (name, _text(value), wanted, default))
    return default


def get_relative_path(path):
    if len(path) < len(ROOT_PREFIX):
        raise kit.KitError('%s is outside the project.' % path)
    return path[len(ROOT_PREFIX):].replace('\\', '/')


def get_markdown_files(folder):
    if not os.path.isdir(folder):
        return []
    found = []
    for parent, _folders, names in os.walk(folder):
        for name in names:
            if os.path.splitext(name)[1].lower() == '.md':
                found.append(os.path.join(parent, name))
    return sorted(found, key=ps_compat.sort_key)


def read_document(path):
    """A markdown file: its lines, the simple keys of its frontmatter (in lower case), and
    the index of the first line after the frontmatter."""
    lines = re.split(r'\r?\n', _read_all_text(path))
    meta = {}
    body = 0
    if lines[0].rstrip() == '---':
        end = 1
        while end < len(lines) and lines[end].rstrip() != '---':
            end += 1
        if end < len(lines):
            body = end + 1
            key = None
            for index in range(1, end):
                match = re.match(r'^([A-Za-z][\w-]*):(.*)$', lines[index])
                if match:
                    key = match.group(1).lower()
                    meta[key] = re.sub(r'\s+#.*$', '', match.group(2)).strip().strip('"\'')
                    continue
                match = re.match(r'^\s*-\s+(.+)$', lines[index])
                if key and match:
                    # A YAML list: joined as an inline one.
                    meta[key] = ', '.join(item for item in (meta[key], match.group(1).strip()) if item)
    return {'path': get_relative_path(path), 'lines': lines, 'meta': meta, 'body': body}


def test_effort(file, where, effort):
    if effort and get_effort_rank(effort) > get_effort_rank(MAX_EFFORT):
        add_finding(file, 'effort', "%seffort '%s' is above the policy (%s)." % (where, effort, MAX_EFFORT))


def test_max_turns(file, where, turns):
    if not turns:
        return
    number = kit.parse_int32(turns)
    if number is None:
        add_finding(file, 'max-turns', "%smaxTurns '%s' is not an integer." % (where, turns))
    elif number > MAX_TURNS_LIMIT:
        add_finding(file, 'max-turns', '%smaxTurns %d is above the policy (%s).' % (where, number, MAX_TURNS_LIMIT))


def test_model(file, check, subject, model, limit):
    if get_model_rank(model) > get_model_rank(limit):
        add_finding(file, check, "%s uses model '%s', above %s." % (subject, model, limit))


def test_agent_model(agent, name, check, kind, limit):
    """Checks the models of one agent: the one of its file, and the one of its role in config."""
    model = agent['meta'].get('model', '')
    role_model = _text(get_opt(get_opt(ROLES, name, None), 'model', ''))
    if model and model.lower() != 'inherit':
        test_model(agent['path'], check, "%s '%s'" % (kind, name), model, limit)
    elif not role_model:
        add_finding(agent['path'], check, "%s '%s' sets no model, so it inherits one that may be above %s." % (kind, name, limit))


def _unique(items):
    seen = set()
    return [item for item in items if not (item in seen or seen.add(item))]


def test_workflow_rule(file, prose, branch):
    """Finds an inline-fix or push rule, which only the kit's workflow-rules.md may give.
    'prose' holds the stripped lines of the file, empty for those that are not prose."""
    # Up to 40 characters of the same sentence and the same list item.
    gap = r'(?:[^.\n]|\n(?![-*+#\n])){0,40}?'
    name = r'[`*"\']*%s\b' % re.escape(branch)
    text = '\n'.join(prose)
    # The line that onboarding writes for the unattended agents, unless it gets an exception.
    allowed = r'\bnever\s+push\s+to\s+%s(?![`*"\']*,?\s*(?:except|unless|without)\b)' % name
    text = re.sub(allowed, lambda match: re.sub(r'\S', ' ', match.group(0)), text, flags=re.IGNORECASE)
    # 'main', 'local main', 'origin main', 'origin/main' or 'the main branch', but not 'the main hall'.
    remote = r'(?:[`*"\']*origin[`*"\']*(?:\s+|/))?' + name
    target = r'(?:(?:(?:the\s+)?local\s+)?' + remote + r'|the\s+(?:remote\s+)?' + remote + r'[`*"\']*\s+branch\b)'
    change = r'\b(?:fix(?:es)?|changes?|commits?)\b'
    rule = (r'\bcommit(?:s|ted|ting)?\b' + gap + r'\b(?:on|to|in)\s+' + target
            + r'|\bpush(?:es|ed|ing)?\s+(?:(?:\w+\s+){0,4}to\s+)?' + target
            + r'|\binline\s+fix(?:es)?\b|\binline\s+work\b' + gap + change + r'|\bfix(?:es)?\b' + gap + r'\binline\b'
            + r'|' + change + gap + r'\bwithout\s+an?\s+(?:PR|pull\s+request)\b')
    for match in re.finditer(rule, text, re.IGNORECASE):
        add_finding(file, 'workflow-rule', (
            "Line %d restates or changes an inline-fix or push rule of the kit ('%s'). Remove it: the kit's workflow-rules.md "
            "is its only source, and a different need is a kit proposal. Only 'Never push to `%s`.' may stay.") % (
                text.count('\n', 0, match.start()) + 1, match.group(0), branch))


def _visible_files(folder):
    """Every file under a folder, hidden files and folders left out."""
    found = []
    for parent, folders, names in os.walk(folder):
        folders[:] = [name for name in folders if not kit.is_hidden(os.path.join(parent, name))]
        found.extend(os.path.join(parent, name) for name in names if not kit.is_hidden(os.path.join(parent, name)))
    return found


def test_unmatched_paths(root, config):
    """Finds an entry of autoMerge.excludedPaths or sensitivePaths without a * that matches
    no tracked file. Nothing is checked when 'root' is not a git repository."""
    entries = []
    for key, value in (('autoMerge.excludedPaths', get_opt(get_opt(config, 'autoMerge', None), 'excludedPaths', None)),
                       ('sensitivePaths', get_opt(config, 'sensitivePaths', None))):
        entries += [(key, entry) for entry in (value if isinstance(value, list) else [value])
                    if isinstance(entry, str) and entry and '*' not in entry]
    if not entries:
        return
    try:
        listed = kit.git(['ls-files', '-z'], cwd=root, check=False)
    except OSError:
        return
    if not listed.ok:
        return
    tracked = [path for path in listed.out.split('\0') if path]
    for key, entry in entries:
        # sensitivePaths is normalised and covers what is under a folder (get_configured_path);
        # excludedPaths is read as it is written.
        sensitive = key == 'sensitivePaths'
        target = re.sub(r'^(\./)+', '', entry.replace('\\', '/')) if sensitive else entry
        if not any(generated_assets.match_path(path, target, sensitive) for path in tracked):
            add_finding(CONFIG_NAME, 'unmatched-path', (
                "%s entry '%s' matches no tracked file, so it protects nothing. Name the file the project has%s, "
                'or remove the entry.') % (key, entry, '' if sensitive else ' (a folder ends with /**)'))


def find_start_script(root):
    """(file, script name, command) of the first script that starts the project, or None."""
    for file, section, runner in START_MANIFESTS:
        manifest = kit.read_json(os.path.join(root, file))
        scripts = manifest.get(section) if isinstance(manifest, dict) else None
        for name in START_SCRIPTS:
            if isinstance(scripts, dict) and scripts.get(name):
                return file, name, '%s %s' % (runner, name)
    return None


def find_capture_script(root):
    """The relative path of the first tracked capture.* file under tools/ or scripts/, or None
    (also when 'root' is not a git repository)."""
    try:
        listed = kit.git(['ls-files', '-z', '--', 'tools', 'scripts'], cwd=root, check=False).out.split('\0')
    except OSError:
        return None
    found = [path for path in listed if os.path.basename(path).lower().startswith('capture.')]
    return sorted(found)[0] if found else None


def lint(project_dir):
    """Checks one project and returns its findings, written to .tgma/state/lint.json too."""
    global FINDINGS, LINT, ROLES, ROOT_PREFIX, MAX_EFFORT, MAX_TURNS_LIMIT
    FINDINGS = []
    root = os.path.abspath(project_dir)
    if not os.path.exists(root):
        raise kit.KitError("Cannot find path '%s' because it does not exist." % root)
    # '\' on Windows, '/' on Linux.
    separator = os.sep
    ROOT_PREFIX = root.rstrip(separator) + separator
    config = read_config(kit.config_path(root))
    LINT = get_opt(config, 'lint', None)
    ROLES = get_opt(config, 'roles', None)

    implementation_agents = get_opt(LINT, 'implementationAgents', ['implementer'])
    if implementation_agents is None:
        implementation_agents = []
    elif not isinstance(implementation_agents, list):
        implementation_agents = [implementation_agents]
    implementation_agents = [_text(name) for name in implementation_agents]
    max_implementation_model = get_setting('maxImplementationModel', 'sonnet', MODEL_FAMILIES)
    MAX_EFFORT = get_setting('maxEffort', 'medium', EFFORTS)
    MAX_TURNS_LIMIT = get_setting('maxTurns', 150)
    max_chars = get_setting('maxAlwaysLoadedChars', 8000)
    min_duplicate_length = get_setting('minDuplicateLineLength', 40)

    # ambition has one representation: the level name (see docs/vision.md, Game designer).
    ambition = get_opt(config, 'ambition', None)
    if ambition is not None and _text(ambition) not in ('essential', 'beneficial', 'optional'):
        add_finding(CONFIG_NAME, 'ambition', "ambition '%s' is not one of essential, beneficial, optional." % _text(ambition))

    # The project's own .claude folder, and its plugin if it is inside the project.
    sources = [os.path.join(root, '.claude')]
    plugin = None
    plugin_dir = _text(get_opt(config, 'pluginDir', ''))
    if plugin_dir:
        plugin = os.path.abspath(os.path.join(root, plugin_dir)).rstrip(separator) + separator
        if plugin.lower().startswith(ROOT_PREFIX.lower()):
            sources.append(plugin)

    rule_files = []
    for name in ('CLAUDE.md', 'CLAUDE.local.md', os.path.join('.claude', 'CLAUDE.md')):
        path = os.path.join(root, name)
        if os.path.isfile(path):
            rule_files.append(path)
    rule_files += get_markdown_files(os.path.join(root, '.claude', 'rules'))
    rules = [read_document(path) for path in rule_files]
    agents = [read_document(path) for path in _unique(
        path for source in sources for path in get_markdown_files(os.path.join(source, 'agents')))]
    skills = [read_document(path) for path in _unique(
        path for source in sources for path in get_markdown_files(os.path.join(source, 'skills')))]

    # Models.
    lowered_agents = [name.lower() for name in implementation_agents]
    read_only_tools = [tool.lower() for tool in READ_ONLY_TOOLS]
    judging_agents = JUDGING_AGENTS + lowered_agents
    # Where haiku is refused: the roles of the judging agents, whose files may be the kit's,
    # and every agent of the project that does more than read and search.
    refused_haiku = list(judging_agents)
    for agent in agents:
        name = agent['meta'].get('name', '')
        if not name:
            name = os.path.splitext(agent['path'].split('/')[-1])[0]
        if name.lower() in lowered_agents:
            test_agent_model(agent, name, 'implementation-model', 'Implementation agent', max_implementation_model)
        tools = [tool.strip().strip('"\'') for tool in agent['meta'].get('tools', '').strip('[]').split(',')]
        tools = [tool for tool in tools if tool]
        # No tools list means every tool.
        only_reads = tools and not [tool for tool in tools if tool.lower() not in read_only_tools]
        if name.lower() in judging_agents or not only_reads:
            refused_haiku.append(name.lower())
            if 'haiku' in agent['meta'].get('model', '').lower():
                add_finding(agent['path'], 'haiku-model', "Agent '%s' uses haiku. %s" % (name, HAIKU_RULE))
    for name, role in (ROLES.items() if isinstance(ROLES, dict) else []):
        if name.lower() in refused_haiku and 'haiku' in _text(get_opt(role, 'model', '')).lower():
            add_finding(CONFIG_NAME, 'haiku-model', 'roles.%s uses haiku. %s' % (name, HAIKU_RULE))
    for name in implementation_agents:
        role_model = _text(get_opt(get_opt(ROLES, name, None), 'model', ''))
        if role_model:
            test_model(CONFIG_NAME, 'implementation-model', 'roles.%s: implementation agent' % name, role_model, max_implementation_model)

    # A key of a removed setting (removedKeys of the schema): the runner ignores it.
    kit_schema = json.loads(_read_all_text(os.path.join(kit.PLUGIN_ROOT, 'config', 'settings-schema.json')))
    for removed_key in kit_schema['removedKeys']:
        node = config
        found = True
        for part in removed_key.split('.'):
            if not _has_key(node, part):
                found = False
                break
            node = [value for key, value in node.items() if key.lower() == part.lower()][0]
        if found:
            add_finding(CONFIG_NAME, 'unknown-key', '%s is unknown: the setting was removed and the runner ignores it. Remove it.' % removed_key)

    # The project's phase. Missing (or null) means production for existing projects.
    phase = get_opt(config, 'phase', None)
    if phase is not None and (not isinstance(phase, str) or phase not in PHASES):
        add_finding(CONFIG_NAME, 'phase', "phase '%s' is not one of %s." % (_text(phase), ', '.join(PHASES)))

    watched = get_opt(config, 'watchedSessions', None)
    if watched is not None and (not isinstance(watched, str) or watched not in WATCHED_SESSIONS):
        add_finding(CONFIG_NAME, 'watched-sessions', "watchedSessions '%s' is not one of %s." % (_text(watched), ', '.join(WATCHED_SESSIONS)))

    # distribution 'none' (never published) stands alone: with a target it means nothing.
    distribution = get_opt(config, 'distribution', None)
    targets = [_text(target).lower() for target in (distribution if isinstance(distribution, list) else [distribution]) if target is not None]
    if 'none' in targets and len(targets) > 1:
        add_finding(CONFIG_NAME, 'distribution', "distribution 'none' (never published) is not alone: the runner treats the project as published. Keep 'none' alone or remove it.")

    # designDocs: an entry the designer refuses (not a plain path, sensitive, or code) is ignored.
    entries = get_opt(config, 'designDocs', None)
    entries = [entry for entry in (entries if isinstance(entries, list) else [entries]) if entry is not None]
    for entry in entries:
        doc = design_docs.get_design_doc_entry(_text(entry), root, config)
        if not isinstance(entry, str) or doc['reason']:
            add_finding(CONFIG_NAME, 'design-docs', "designDocs entry '%s' is refused (%s): the designer ignores it." % (_text(entry), doc['reason']))

    # toolchain.play is one command (a string), or null for none.
    play = get_opt(get_opt(config, 'toolchain', None), 'play', None)
    if play is not None and not isinstance(play, str):
        add_finding(CONFIG_NAME, 'toolchain-play', "toolchain.play '%s' is not a command string or null." % _text(play))

    toolchain = get_opt(config, 'toolchain', None)
    # A project that can be started says how, so that the human is offered to try it.
    if config is not None and not [key for key in ('play', 'serve') if get_opt(toolchain, key, '') != '']:
        start = find_start_script(root)
        if start:
            add_finding(CONFIG_NAME, 'toolchain-no-play', (
                "toolchain.play and toolchain.serve are null while %s defines '%s'. Set toolchain.play to '%s' (toolchain.serve "
                'when it serves a page), so that the human has one command to try the project.') % start)

    # The visual review runs only with toolchain.capture: a capture script next to a null
    # setting leaves it off silently. Advice only, nothing is changed.
    capture = get_opt(toolchain, 'capture', None)
    if config is not None and (not isinstance(capture, str) or not capture.strip()):
        script = find_capture_script(root)
        if script:
            add_finding(CONFIG_NAME, 'toolchain-no-capture', (
                'toolchain.capture is null while %s is tracked, so the visual review is off. Set toolchain.capture to the '
                'command that runs it (and add it to toolchain.allow).') % script)

    # A toolchain line is one program and its arguments, which the kit starts without a
    # shell (toolchain_line.py); an entry of toolchain.allow is the start of such a line.
    telemetry = get_opt(config, 'telemetry', None)
    report = get_opt(telemetry, 'report', None)
    for key, line in [('toolchain.' + key, get_opt(toolchain, key, None)) for key in TOOLCHAIN_LINES] + [('telemetry.report', report)]:
        if not isinstance(line, str) or not line.strip():
            continue
        try:
            words = toolchain_line.split(line)
        except kit.KitError as error:
            add_finding(CONFIG_NAME, 'toolchain-line', '%s: %s' % (key, error))
            continue
        if toolchain_line.test_powershell(words[0]):
            add_finding(CONFIG_NAME, 'toolchain-powershell', (
                "%s '%s' needs PowerShell on every machine that runs it. It still works; a program or a "
                'Python script (python3 tools/test.py) needs none.') % (key, line), notice=True)
    allowed = get_opt(toolchain, 'allow', None)
    for entry in (allowed if isinstance(allowed, list) else [allowed]):
        if not isinstance(entry, str):
            continue
        try:
            toolchain_line.split(entry, prefix=True)
        except kit.KitError as error:
            add_finding(CONFIG_NAME, 'toolchain-line', 'toolchain.allow: %s' % error)

    # telemetry (docs/telemetry.md): an endpoint the fetch accepts, the name of the token's environment
    # variable, a trigger, an optional project name and an optional report command (its line is
    # checked above). No key means no fetch.
    if telemetry is not None:
        import runner_telemetry_fetch
        import telemetry_validate
        endpoint = get_opt(telemetry, 'endpoint', None)
        key_env = get_opt(telemetry, 'keyEnv', None)
        trigger = get_opt(telemetry, 'trigger', 'daily')
        if not isinstance(telemetry, dict):
            add_finding(CONFIG_NAME, 'telemetry', 'telemetry is not an object { endpoint, keyEnv, trigger }.')
        else:
            if not isinstance(endpoint, str) or not runner_telemetry_fetch.test_endpoint(endpoint):
                add_finding(CONFIG_NAME, 'telemetry', 'telemetry.endpoint is not an https URL.')
            if not isinstance(key_env, str) or not re.search(r'^[A-Za-z_][A-Za-z0-9_]*$', key_env):
                add_finding(CONFIG_NAME, 'telemetry', 'telemetry.keyEnv is not the name of an environment variable (never put the token here).')
            if not isinstance(trigger, str) or trigger not in ('start', 'daily'):
                add_finding(CONFIG_NAME, 'telemetry', "telemetry.trigger '%s' is not start or daily." % _text(trigger))
            project = get_opt(telemetry, 'project', None)
            if project is not None and not telemetry_validate.test_telemetry_project(project):
                add_finding(CONFIG_NAME, 'telemetry', "telemetry.project '%s' is not a project name of the envelope "
                            '(lowercase letters, digits, . _ -, at most 64).' % _text(project))
            if report is not None and not isinstance(report, str):
                add_finding(CONFIG_NAME, 'telemetry', "telemetry.report '%s' is not a command string or null." % _text(report))

    sensitive = get_opt(get_opt(config, 'autoMerge', None), 'sensitive', None)
    if sensitive is not None and not isinstance(sensitive, bool):
        add_finding(CONFIG_NAME, 'auto-merge-sensitive', "autoMerge.sensitive '%s' is not true or false. It counts as false." % _text(sensitive))

    test_unmatched_paths(root, config)

    # The self update: a boolean, and when on while an auto lane is on, what that lane merges
    # runs on the PC with no human step (see runner.md, Self update).
    self_update = get_opt(config, 'selfUpdate', None)
    if self_update is not None and not isinstance(self_update, bool):
        add_finding(CONFIG_NAME, 'self-update', "selfUpdate '%s' is not true or false. The runner does not update." % _text(self_update))
    elif self_update is True:
        auto_merge = get_opt(config, 'autoMerge', None)
        lanes = ['autoMerge.' + lane for lane in ('fixes', 'featureChanges', 'newFeatures')
                 if _is_true(get_opt(auto_merge, lane, True))]
        if lanes:
            add_finding(CONFIG_NAME, 'self-update', 'selfUpdate is on while %s is on: what the auto lane merges runs on this PC with no human step.' % ', '.join(lanes))

    # Effort and turn budget.
    for document in agents + skills:
        test_effort(document['path'], '', document['meta'].get('effort', ''))
        test_max_turns(document['path'], '', document['meta'].get('maxturns', ''))
    if isinstance(ROLES, dict):
        for role_name, role in ROLES.items():
            role_effort = _text(get_opt(role, 'effort', ''))
            role_model = _text(get_opt(role, 'model', ''))
            # Models follow the kind of work, never the plan: an analysis role stays on its
            # default model or above, and no role runs at low effort (see docs/runner.md).
            policy = ROLE_POLICY.get(role_name.lower())
            if role_effort and role_effort.lower() == 'low':
                add_finding(CONFIG_NAME, 'role-policy', "roles.%s: effort 'low' is not allowed. Use medium or higher." % role_name)
            if policy and role_model and get_model_rank(role_model) < get_model_rank(policy['model']):
                add_finding(CONFIG_NAME, 'role-policy', "roles.%s: model '%s' is below the default %s of an analysis role." % (role_name, role_model, policy['model']))
            # The default effort of a role is policy, whatever lint.maxEffort says.
            if not (policy and role_effort.lower() == policy['effort']):
                test_effort(CONFIG_NAME, 'roles.%s: ' % role_name, role_effort)
            test_max_turns(CONFIG_NAME, 'roles.%s: ' % role_name, _text(get_opt(role, 'maxTurns', '')))

    # Size of what every session loads. A rule with "paths" is only loaded for those files.
    for rule in rules:
        if 'paths' in rule['meta']:
            continue
        size = _utf16_length('\n'.join(rule['lines']))
        if size > max_chars:
            add_finding(rule['path'], 'file-size', 'Always loaded and %d characters long, above the limit of %s.' % (size, max_chars))

    for name in MAIN_DESIGN_DOCS:
        path = os.path.join(root, *name.split('/'))
        size = _utf16_length('\n'.join(read_document(path)['lines'])) if os.path.isfile(path) else 0
        if size > MAX_DESIGN_DOC_CHARS:
            add_finding(name, 'design-doc-size', (
                '%d characters long, above %d. Every designer run reads it whole: keep what the player or user '
                'notices and why, and leave how it works to the reference docs.') % (size, MAX_DESIGN_DOC_CHARS), notice=True)

    # Generic text and duplicated lines, outside frontmatter and code blocks. List markers and
    # spacing are ignored. The shared shell rules of the unattended agents count as a document,
    # so that no agent file repeats them. Each agent runs with its own file only, so a line two
    # agents share costs no context. Agents come last, so a finding names a rule or a skill
    # rather than an agent.
    shell_rules = [read_document(path) for path in (
        os.path.join(source, 'config', 'shell-rules.md') for source in sources) if os.path.isfile(path)]
    agent_paths = {agent['path'].lower() for agent in agents}
    seen = {}
    for document in shell_rules + rules + skills + agents:
        fence = None
        prose = [''] * len(document['lines'])
        for index in range(document['body'], len(document['lines'])):
            line = document['lines'][index].strip()
            if fence:
                if line.startswith(fence) and not line.strip(fence[0]):
                    fence = None
                continue
            match = re.match(r'^(`{3,}|~{3,})', line)
            if match:
                fence = match.group(1)
                continue
            prose[index] = line
            generic = GENERIC_TEXT.search(re.sub(r'`[^`]*`', '', line))
            if generic:
                add_finding(document['path'], 'generic-text', "Line %d uses generic text '%s'. Say what it does instead." % (index + 1, generic.group(0)))
            text = re.sub(r'\s+', ' ', re.sub(r'^(?:(?:[-*+>]|\d+[.)])\s+)+', '', line))
            if text.lower() in SHARED_LINES or _utf16_length(text) < min_duplicate_length or not any(unicodedata.category(char).startswith('L') for char in text):
                continue
            first = seen.get(text.lower())
            if first is None:
                seen[text.lower()] = {'path': document['path'], 'line': index + 1, 'reported': set()}
            elif (first['path'].lower() not in agent_paths and first['path'].lower() != document['path'].lower()
                    and document['path'].lower() not in first['reported']):
                first['reported'].add(document['path'].lower())
                excerpt = text
                if _utf16_length(excerpt) > 80:
                    excerpt = excerpt.encode('utf-16-le')[:154].decode('utf-16-le', errors='replace') + '...'
                add_finding(document['path'], 'duplicate-line', 'Line %d duplicates %s line %d: %s' % (index + 1, first['path'], first['line'], excerpt))
        if document in rules:
            test_workflow_rule(document['path'], prose, _text(get_opt(config, 'baseBranch', 'main')))

    # Skills and agents run on every OS: no hard-coded Windows PowerShell line.
    for document in agents + skills:
        for index in range(document['body'], len(document['lines'])):
            if re.search(r'\bpowershell(\.exe)?\s+(-\w+\s+)*-ExecutionPolicy\b', document['lines'][index], re.IGNORECASE):
                add_finding(document['path'], 'hardcoded-powershell', "Line %d hard-codes 'powershell -ExecutionPolicy', which runs on Windows only. Give a command that runs on every OS." % (index + 1))

    # Settings of the schema: one that no script reads, or one documented as ignored, is a
    # dead option. The name searched is the last part of the key.
    schema_path = None
    if plugin:
        schema_path = os.path.join(plugin, 'config', 'settings-schema.json')
    if schema_path and os.path.isfile(schema_path):
        schema = json.loads(_read_all_text(schema_path))
        script_text = '\n'.join(
            _read_all_text(path)
            for folder in ('scripts', 'skills', 'agents', 'config')
            for path in _visible_files(os.path.join(plugin, folder))
            if path.lower() != schema_path.lower())
        for setting in schema.get('settings') or []:
            key = _text(setting.get('key'))
            name = key.split('.')[-1]
            if not re.search(r'\b%s\b' % re.escape(name), script_text, re.IGNORECASE):
                add_finding(get_relative_path(schema_path), 'unread-setting', "Setting '%s' is read by no script, skill or agent. Remove it." % key)
            elif re.search(r'\bignored\b|does not read|not read\b', _text(setting.get('description')), re.IGNORECASE):
                add_finding(get_relative_path(schema_path), 'unread-setting', "Setting '%s' is documented as ignored. Remove it." % key)

    state = kit.state_dir(root)
    os.makedirs(state, exist_ok=True)
    text = kit.to_json(FINDINGS).replace('\n', os.linesep)
    # ConvertTo-Json escaped these three line separators: the file stays the same.
    for char in '\u0085\u2028\u2029':
        text = text.replace(char, '\\u%04x' % ord(char))
    with open(os.path.join(state, 'lint.json'), 'w', encoding='utf-8', newline='') as stream:
        stream.write(text)
    return FINDINGS


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Finds mechanical problems in a project\'s agents, skills, rules and config.')
    parser.add_argument('--project-dir', default='.', help='Root of the project to check.')
    arguments = parser.parse_args(argv)
    try:
        findings = lint(arguments.project_dir)
    except Exception as error:  # A failure of the lint is never mistaken for findings.
        print('lint-config failed: %s' % error, file=sys.stderr)
        return 2
    for finding in findings:
        notice = 'notice: ' if finding.get('level') == 'notice' else ''
        print('%s%s: %s: %s' % (notice, finding['file'], finding['check'], finding['message']))
    return 1 if [finding for finding in findings if finding.get('level') != 'notice'] else 0


if __name__ == '__main__':
    sys.exit(main())
