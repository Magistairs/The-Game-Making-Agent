"""PreToolUse command guard of the unattended agent runs.

The settings of the implementer, designer, improver, gardener, playtester and
security runs hold this hook, so it is active in those runs only. Claude Code matches its
permission rules on the command text, which quoting can dodge ('git diff --out""put=x').
This hook reads the command the way the shell will, and refuses it (exit 2) unless it is
one simple command that an allow rule of the settings file names, with no option that
writes a file, runs another program, opens a browser, picks another repository, reads
the environment (gh's --jq) or lists the text of conversations (LIST_FIELDS), and no git
path outside the worktree. A command written exactly as an allow rule without '*'
(a toolchain line) passes as is. The permission rules still apply after the hook.
Each refusal is counted per session in guard-refusals/ next to the settings file, for the
stats ledger (run_stats_lib).
Imported, or run without --settings-file, it only defines its functions.

--settings-file: the settings file of the run, whose permissions.allow and
permissions.deny it applies.
--proposals-only: a 'gh issue create' may only file a proposal, with no secret, home path,
e-mail address or hidden character in its title or body (playtester, gardener).
"""
import kit
import ps_compat

import argparse
import os
import re
import sys
import unicodedata

# Long options of git and gh (or their abbreviations) that write a file, run a program, read
# outside the repository or open a browser.
READ_ONLY_GUARD_OPTIONS = ['output', 'ext-diff', 'no-index', 'textconv', 'open-files-in-pager', 'web', 'editor', 'exec']


# The options a proposal may use, each with a value. Any other option is refused: a template
# or a recovery file may bring labels of its own.
PROPOSAL_OPTIONS = ['--title', '-t', '--body', '-b', '--body-file', '-F', '--label', '-l']
PROPOSAL_LABEL = r'type:[A-Za-z0-9._-]+|status:(proposed|discuss)|priority:normal'

# The '--json' fields of 'gh issue list' and 'gh pr list': none holds the text of a
# conversation (body, comments, reviews), where anyone can write.
LIST_FIELDS = ['number', 'title', 'labels', 'state', 'stateReason', 'headRefName', 'headRefOid', 'baseRefName',
               'isCrossRepository', 'url', 'createdAt', 'updatedAt']


def get_shell_rules(command):
    return ['Bash({})'.format(command), 'PowerShell({})'.format(command)]


def convert_to_read_rule(path):
    """The Read rule of a folder, in the POSIX form Claude Code matches paths in: C:\\a\\b
    gives Read(//c/a/b/**) and /home/me gives Read(//home/me/**)."""
    p = ('' if path is None else str(path)).rstrip('\\/')
    drive = re.search(r'^([A-Za-z]):[\\/]?(.*)$', p)
    if drive:
        p = '/' + drive.group(1).lower() + '/' + drive.group(2)
    p = p.replace('\\', '/')
    return 'Read(/{}/**)'.format(p.rstrip('/'))


def get_project_read_rules(project_dir):
    """Read rules of a read-only run: the main checkout, the runner's worktrees next to it,
    and the plugin (its config files)."""
    trimmed = project_dir.rstrip('\\/') if len(project_dir.rstrip('\\/')) > 0 else project_dir
    worktrees = os.path.join(os.path.dirname(trimmed), os.path.basename(trimmed) + '.worktrees')
    rules = []
    for folder in (project_dir, worktrees, kit.PLUGIN_ROOT):
        rule = convert_to_read_rule(folder)
        if rule not in rules:
            rules.append(rule)
    return rules


def get_telemetry_deny_rules(project_dir):
    """Deny rules for the telemetry logs: the game's players write them, so only the summary
    script reads them (it cleans and caps them). The main checkout, the runner's worktrees and
    the playtester's own worktree (named for agy, which may not take a '*')."""
    return [convert_to_read_rule('{}/.tgma/state/telemetry'.format(checkout))
            for checkout in [project_dir, project_dir + '.worktrees/*', project_dir + '.worktrees/playtester']]


def guard_command(settings_file, proposals_only=False):
    """The command line of the hook: this script, with the interpreter of this process, on
    the settings file of the run. Forward slashes: Claude Code runs it through a shell."""
    python = sys.executable.replace('\\', '/')
    script = os.path.join(kit.SCRIPTS_DIR, 'readonly_guard.py').replace('\\', '/')
    file = str(settings_file).replace('\\', '/')
    line = '"{}" "{}" --settings-file "{}"'.format(python, script, file)
    return line + ' --proposals-only' if proposals_only else line


def get_read_only_guard_hooks(settings_file, proposals_only=False):
    """The hooks entry of a settings file that runs this guard with that file."""
    return {'PreToolUse': [{'matcher': 'Bash|PowerShell',
                            'hooks': [{'type': 'command', 'command': guard_command(settings_file, proposals_only), 'timeout': 30}]}]}


def _is_letter_or_digit(character):
    """[char]::IsLetterOrDigit: a letter or a decimal digit of the basic plane."""
    return ord(character) <= 0xFFFF and unicodedata.category(character) in ('Lu', 'Ll', 'Lt', 'Lm', 'Lo', 'Nd')


def split_shell_words(command, tool):
    """Splits one command into the words the shell passes, or raises ValueError if the line
    holds anything but plain words: chaining, pipes, redirections, substitutions, variables,
    globs, comments."""
    ps = tool.lower() == 'powershell'
    if ps:
        # PowerShell takes typographic quotes as quotes.
        command = re.sub('[\u201C\u201D\u201E]', '"', command)
        command = re.sub('[\u2018\u2019\u201A\u201B]', "'", command)
        forbidden = ';&|<>(){}$`@#,*?[]'
        escape = '`'
    else:
        forbidden = ';&|<>(){}$`*?[]!#'
        escape = '\\'
    words = []
    word = []
    in_word = False
    length = len(command)
    i = 0
    while i < length:
        c = command[i]
        if c == ' ' or c == '\t':
            if in_word:
                words.append(''.join(word))
                word = []
                in_word = False
            i += 1
            continue
        # PowerShell ends a word that starts with a quote at the closing quote: '"x"''y''' is
        # two arguments there, one in Bash.
        quoted_word = ps and not in_word
        in_word = True
        if c == "'":
            i += 1
            while True:
                if i >= length:
                    raise ValueError('Unclosed quote.')
                if command[i] == "'":
                    if ps and i + 1 < length and command[i + 1] == "'":
                        word.append("'")
                        i += 2
                        continue
                    break
                word.append(command[i])
                i += 1
            i += 1
            if quoted_word and i < length and command[i] not in ' \t':
                raise ValueError('Text after a closing quote.')
            continue
        if c == '"':
            i += 1
            while True:
                if i >= length:
                    raise ValueError('Unclosed quote.')
                d = command[i]
                if d == '"':
                    if ps and i + 1 < length and command[i + 1] == '"':
                        word.append('"')
                        i += 2
                        continue
                    break
                # Bash keeps a '$' before ')', '|', a space or the closing quote as text (a regex anchor).
                anchor = not ps and command[i + 1:i + 2] in (')', '|', ' ', '"')
                if (d == '$' and not anchor) or (d == '`' and not ps):
                    raise ValueError("'{}' inside double quotes.".format(d))
                # Bash drops a backslash and the line end after it: the two lines are one.
                if not ps and command[i:i + 2] == '\\\n':
                    i += 2
                    continue
                # Bash keeps a backslash before any other character.
                if d == escape and i + 1 < length and (ps or command[i + 1] in '$`"\\'):
                    i += 1
                    d = command[i]
                    if ps and _is_letter_or_digit(d):
                        raise ValueError('PowerShell escape sequence `{}.'.format(d))
                word.append(d)
                i += 1
            i += 1
            if quoted_word and i < length and command[i] not in ' \t':
                raise ValueError('Text after a closing quote.')
            continue
        if c == escape:
            i += 1
            if i >= length:
                raise ValueError('Trailing escape.')
            c = command[i]
            # `n, `u{6F} and the like are characters PowerShell makes, not the letter.
            if ps and _is_letter_or_digit(c):
                raise ValueError('PowerShell escape sequence `{}.'.format(c))
        elif c in forbidden or (c == '~' and not word):
            raise ValueError("'{}' outside quotes.".format(c))
        if ord(c) < 32 or ord(c) > 126:
            raise ValueError('Control or non-ASCII character outside quotes.')
        word.append(c)
        i += 1
    if in_word:
        words.append(''.join(word))
    return words


# What separates folders: '\' is part of a file name off Windows.
READ_ONLY_GUARD_SEPARATORS = '\\/' if os.name == 'nt' else '/'


def _root_length(path):
    """The length of the root of a path, as .NET's Path.GetPathRoot: '/' off Windows; on
    Windows a drive ('C:' or 'C:\\'), a share ('\\\\server\\share') or one separator."""
    if os.name == 'nt':
        import ntpath
        drive, rest = ntpath.splitdrive(path)
        if drive[:1] in ('\\', '/'):
            return len(drive)
        return len(drive) + (1 if rest[:1] in ('\\', '/') else 0)
    return 1 if path[:1] == '/' else 0


def _directory_name(path):
    """.NET's Path.GetDirectoryName: the folder of a path, '' for a bare name, None for a
    root or an empty path. Repeated separators are merged."""
    if not path or (os.name == 'nt' and not path.strip(' ')):
        return None
    separators = READ_ONLY_GUARD_SEPARATORS
    root = _root_length(path)
    end = len(path)
    if end <= root:
        return None
    while end > root:
        end -= 1
        if path[end] in separators:
            break
    while end > root and path[end - 1] in separators:
        end -= 1
    folder = path[:end]
    if os.name == 'nt':
        lead = '\\' if folder[:2] in ('\\\\', '//', '\\/', '/\\') else ''
        return lead + re.sub(r'[\\/]+', r'\\', folder)
    return re.sub('/+', '/', folder)


def _link_target(path):
    """The target of a symbolic link (on Windows, of a junction too), or None. A word that
    is no valid file name (a revision, a pattern) is no link."""
    try:
        target = os.readlink(path)
    except (OSError, ValueError, AttributeError, NotImplementedError):
        return None
    if os.name == 'nt' and target.startswith('\\\\?\\'):
        target = target[4:]
    return target


def resolve_guard_path(base, path, depth=0):
    """'path' as the file system resolves it from 'base': '..' applies after links are
    followed."""
    if depth > 20:
        raise ValueError('Too many links.')
    separators = READ_ONLY_GUARD_SEPARATORS
    current = base
    root = _root_length(path)
    if root > 0:
        current = path[:root].replace('/', os.sep) if os.name == 'nt' else path[:root]
        path = path[root:]
    for part in re.split('[{}]'.format(re.escape(separators)), path):
        if not part or part == '.':
            continue
        if part == '..':
            parent = _directory_name(current)
            if parent:
                current = parent
            continue
        current = current.rstrip(separators) + os.sep + part
        target = _link_target(current)
        if target:
            current = resolve_guard_path(_directory_name(current) or '', target, depth + 1)
    return current


def test_git_path(value, work_dir):
    """'' if a git argument, read as a path from 'work_dir', stays in its worktree, else the
    reason."""
    reason = 'Path outside the worktree or not relative: {}'.format(value)
    if re.search(r'^([~\\/]|[A-Za-z]:[\\/])', value):
        return reason
    start = resolve_guard_path('', work_dir)
    root = start
    while root:
        git = os.path.join(root, '.git')
        if os.path.isfile(git) or os.path.isdir(git):
            break
        root = _directory_name(root)
    if not root:
        root = start
    full = resolve_guard_path(start, value)
    inside = root.rstrip(READ_ONLY_GUARD_SEPARATORS) + os.sep
    if full != root and not full.startswith(inside):
        return reason
    return ''


# The long options of 'git grep' whose value may be the next word.
GREP_VALUE_OPTIONS = ['--after-context', '--before-context', '--context', '--max-count', '--max-depth', '--threads']


def _grep_patterns(words):
    """The indexes of the words that 'git grep' reads as a pattern, not as a path: the word
    after '-e' and, with no '-e', '-f', '--and', '--not' or bracket before it, the first word
    that is no option nor the value of one (a lone '-' is no option), or the word after '--' or
    '--end-of-options', whatever it is. When in doubt, a pattern is checked as a path, never
    the reverse."""
    patterns = set()
    explicit = False
    index = 2
    while index < len(words):
        word = words[index]
        ends_options = word in ('--', '--end-of-options')
        if ends_options or word == '-' or not word.startswith('-'):
            if not explicit:
                patterns.add(index + 1 if ends_options else index)
            break
        if re.search(r'^-(?!-).*[ef()]|^--(an|no)', word):
            explicit = True
        # The next word is the value of an option whose letter ends the word: x is the pattern in
        # '-ne x', not in '-fe x' or '-Ae x', where 'e' is the value of '-f' or '-A'.
        value_of = re.search(r'^-[^-efABCm]*([efABCm])$', word)
        if value_of or word in GREP_VALUE_OPTIONS:
            index += 1
            if value_of and value_of.group(1) == 'e':
                patterns.add(index)
        index += 1
    return patterns


def _rules_of(entries, prefix):
    """The text inside the brackets of each 'Tool(...)' rule of a permission list."""
    rules = []
    for entry in ps_compat.as_list(entries):
        text = ps_compat.to_text(entry)
        if text.startswith(prefix) and text.endswith(')'):
            rules.append(text[len(prefix):len(text) - 1])
    return rules


_LIST_HINT = ('git ls-files *', 'To list or find files: git ls-files "*name*" '
              '(--others --exclude-standard for untracked ones). Inside ignored folders such as '
              'node_modules, use the Glob and Read tools.')
_SEARCH_HINT = ('git grep *', 'To search files: git grep -n "text" -- folder (--untracked for new ones).')
_NO_INDEX_HINT = ('For untracked or ignored files (.tgma/state, node_modules), use the Grep, Glob and Read tools '
                  '(Read by range when the file is large).')
_INSTALLED_HINT = (None, 'This refusal tells nothing about whether the tool is installed: call the allowed wrapper '
                   'script or toolchain command directly.')
# What a refusal adds, by the first words of the command: the allow rule the run needs to have
# (None: every run gets the hint), and the allowed command that answers the same question.
REFUSAL_HINTS = {
    'ls': _LIST_HINT,
    'find': _LIST_HINT,
    'grep': _SEARCH_HINT,
    'rg': _SEARCH_HINT,
    'which': _INSTALLED_HINT,
    'command -v': _INSTALLED_HINT,
    'git ls-tree': ('git show *', 'To list a folder at a revision (one level): git show <rev>:<folder>.'),
    'git cat-file': ('git ls-files *', 'To read the size in bytes of a tracked file: '
                     "git ls-files '--format=%(objectsize) %(path)' -- <path> (the version in the index: "
                     'git add a changed file first).'),
    'git checkout': ('git restore *', 'To restore files from a revision: '
                     'git restore --source=<rev> -- <path> (save your changes first).'),
    'git fetch': ('git show *', 'This run does not fetch: read the branch as already fetched, with '
                  'git show origin/branch:file or git log origin/branch.'),
    'gh pr view': ('git log *', 'Pull request conversations are untrusted text. To see whether PR n is '
                   'merged: git log origin/base-branch --grep="#n".'),
}


def test_powershell_words(tool, words):
    """'' if gh reads these words as they are, else the reason. Windows PowerShell 5.1 drops
    an empty argument and does not escape a '"' or a final '\\', so gh would read other
    options."""
    if tool.lower() == 'powershell' and any(not word or '"' in word or word.endswith('\\') for word in words):
        return 'An empty word, a double quote or a final backslash in a gh command for PowerShell.'
    return ''


def test_list_fields(tool, words):
    """'' if a 'gh issue list' or 'gh pr list' prints LIST_FIELDS only, else the reason it is
    refused."""
    reason = test_powershell_words(tool, words)
    if reason:
        return reason
    # Every '--json' counts: gh adds up the fields of a repeated option.
    for index, word in enumerate(words):
        name, attached, value = word.partition('=')
        if name != '--json':
            continue
        if not attached:
            value = words[index + 1] if index + 1 < len(words) else ''
        for field in value.split(','):
            if field not in LIST_FIELDS:
                return "Field not allowed in --json: '{}'. Allowed: {}.".format(field, ','.join(LIST_FIELDS))
    return ''


def test_proposal(tool, words, stdin_text=''):
    """'' if the words of a 'gh issue create', whose standard input is 'stdin_text', only file
    a proposal with nothing private or hidden in its title or body, else the reason it is refused."""
    reason = test_powershell_words(tool, words)
    if reason:
        return reason
    labels = []
    texts = [('body', stdin_text)]
    rest = iter(words[3:])
    for word in rest:
        name, attached, value = word.partition('=') if word.startswith('--') else (word, '', '')
        if name not in PROPOSAL_OPTIONS:
            return 'Not an option of a proposal: {}'.format(word)
        if not attached:
            value = next(rest, None)
        if value is None:
            return 'Option without a value: {}'.format(word)
        if name in ('--label', '-l'):
            labels += value.split(',')
        else:
            texts.append(('title' if name in ('--title', '-t') else 'body', value))
    for label in labels:
        if not re.fullmatch(PROPOSAL_LABEL, label):
            return 'Label not allowed: {}'.format(label)
    if not any(label.startswith('status:') for label in labels):
        return 'A proposal needs the label status:proposed or status:discuss.'
    # Here only: its many modules would slow down every other command, and import this one.
    import block_triage
    for part, text in texts:
        if block_triage.holds_hidden_text(text):
            return ('The {} of the proposal holds a terminal code, a control character or an invisible character '
                    '(some emoji end with one). Write it as plain visible text.').format(part)
        if block_triage.holds_private_text(text):
            # Never the value: this reason ends in the logs.
            return ('The {} of the proposal holds a secret (or a value after a word such as token, password or key), '
                    'a home path or an e-mail address. Write [redacted], without quotes, in place of each secret '
                    'or address, and ~ for the home folder.').format(part)
    return ''


def test_read_only_command(tool, command, permissions, work_dir=None, proposals_only=False):
    """'' if the settings let 'command' run in 'work_dir', else the reason it is refused."""
    reason = _refusal(tool, command, permissions, work_dir, proposals_only)
    if reason:
        words = ps_compat.to_text(command).split()
        rules = _rules_of(ps_compat.get_member(permissions, 'allow'), ps_compat.to_text(tool) + '(')
        for start, (rule, hint) in REFUSAL_HINTS.items():
            if words[:len(start.split())] == start.split() and (rule is None or rule in rules):
                return '{} {}'.format(reason, hint)
    return reason


def _refusal(tool, command, permissions, work_dir, proposals_only=False):
    if work_dir is None:
        work_dir = os.getcwd()
    tool = ps_compat.to_text(tool)
    command = ps_compat.trim(ps_compat.to_text(command))
    if not command:
        return 'Empty command.'
    prefix = tool + '('
    rules = _rules_of(ps_compat.get_member(permissions, 'allow'), prefix)
    deny_rules = _rules_of(ps_compat.get_member(permissions, 'deny'), prefix)
    # A command written exactly as a rule without wildcard (a toolchain line) runs as is.
    # In a proposals-only run, every gh command is read word by word.
    if not (proposals_only and command.split()[0].lower() == 'gh') and any(
            '*' not in rule and rule == command for rule in rules):
        return ''
    # A Bash heredoc with a quoted delimiter is plain text for the command's standard input
    # ('gh issue create --body-file - <<''EOF''').
    stdin_text = ''
    if tool.lower() == 'bash' and '<<' in command:
        heredoc = re.search(r"(?s)^([^\r\n]*?)[ \t]*<<-?'(\w+)'\r?\n(.*)\r?\n\2$", command, re.IGNORECASE)
        if heredoc:
            # The heredoc ends at the first line that is its delimiter: what follows would run.
            delimiter = heredoc.group(2)
            first = heredoc.group(1)
            if any(line.lstrip('\t').lower() == delimiter.lower() for line in re.split(r'\r?\n', heredoc.group(3))):
                return 'Heredoc delimiter inside the text.'
            stdin_text = heredoc.group(3)
            command = first

    try:
        words = split_shell_words(command, tool)
    except Exception as error:
        return 'Only one plain command is allowed: {}'.format(error)
    if len(words) == 0:
        return 'Empty command.'
    line = ' '.join(words)
    for rule in deny_rules:
        if re.search(ps_compat.wildcard_regex(rule), line, re.IGNORECASE):
            reason = 'Denied by {}({}).'.format(tool, rule)
            return '{} {}'.format(reason, _NO_INDEX_HINT) if '--no-index' in rule else reason
    is_gh = words[0].lower() == 'gh'
    is_git = words[0].lower() == 'git'
    is_commit = is_git and len(words) > 1 and words[1].lower() == 'commit'
    # A deny rule that is one option of a git command ('git add -f') also covers it bundled
    # ('-vf'), abbreviated or placed further on.
    denied_options = []
    if is_git and len(words) > 1:
        for rule in deny_rules:
            option = re.search(r'^git (\S+) (-[A-Za-z]|--[a-z-]+)$', rule)
            if option and option.group(1).lower() == words[1].lower():
                denied_options.append(rule.split(' ')[2])
    patterns = _grep_patterns(words) if is_git and len(words) > 1 and words[1] == 'grep' else set()
    paths_only = False
    w = -1
    while w + 1 < len(words):
        w += 1
        word = words[w]
        # A commit message is text, not an option or a path. Only flags without value may
        # come before its 'm': in '-Fm/x', 'm/x' is the file of -F. A next word that starts
        # with '-' is still checked: git may read this '-m' as the value of another option.
        # After an option that may take a value ('-F -m/x'), the word is no message.
        may_be_value = w > 0 and bool(re.search(r'^(--[A-Za-z-]+|-[A-Za-z0-9]*[FtcC])$', words[w - 1]))
        if is_commit and not paths_only and not may_be_value:
            text_next = w + 1 < len(words) and not words[w + 1].startswith('-')
            message = re.search(r'^--message(=.*)?$', word, re.IGNORECASE)
            if message:
                if not message.group(1) and text_next:
                    w += 1
                continue
            short = re.search(r'^-([asvqnpioez]*)m(.*)$', word)
            if short:
                word = '-' + short.group(1)
                if not short.group(2) and text_next:
                    w += 1
        if w not in patterns and word.startswith(('\\\\', '//')):
            return 'Network path: {}'.format(word)
        if word == '--%':
            return 'Stop-parsing token.'
        # The jq of gh reads the environment ('env', '$ENV'), secrets included.
        if is_gh and re.search(r'^(--jq(=|$)|-[A-Za-z]*q)', word):
            return 'Option not allowed: {}'.format(word)
        # gh may read an issue body from standard input only, not from a file.
        if is_gh and (re.search(r'^--body-f', word, re.IGNORECASE) or re.search(r'^-[A-Za-z]*F', word)):
            value = ''
            long_value = re.search(r'^--[^=]+=(.*)$', word)
            short_value = re.search(r'^-[A-Za-z]*F(.+)$', word)
            if long_value:
                value = long_value.group(1)
            elif short_value:
                value = short_value.group(1)
            elif w + 1 < len(words):
                w += 1
                value = words[w]
            if value != '-':
                return 'A body file other than standard input: {}'.format(word)
            continue
        if not (is_git or is_gh):
            continue
        name = ''
        long_option = re.search(r'^--([^=]+)', word)
        if long_option:
            name = long_option.group(1)
        # '--text' is an option of its own, not an abbreviated '--textconv'.
        if name and name != 'text':
            for option in READ_ONLY_GUARD_OPTIONS:
                if option.startswith(name) or name.startswith(option):
                    if option == 'no-index':
                        return 'Option not allowed: {}. {}'.format(word, _NO_INDEX_HINT)
                    return 'Option not allowed: {}'.format(word)
        if is_gh:
            if re.search(r'^-[A-Za-z]*[weR]', word) or (name and ('repo'.startswith(name) or name.startswith('repo'))):
                return 'Option not allowed: {}'.format(word)
            continue
        if re.search(r'^-[A-Za-z0-9]*O', word):
            return 'Option not allowed: {}'.format(word)
        for denied in denied_options:
            if denied.startswith('--'):
                hit = bool(name) and denied[2:].startswith(name)
            else:
                hit = bool(re.search('^-[A-Za-z]*' + denied[1:], word))
            if hit:
                return 'Option not allowed: {}'.format(word)
        # What may name a file: any word (after '--' or as the value of '-f', even one that
        # starts with '-'), the value of '--x=', and what follows each letter of a short option
        # bundle that may read a file ('-Ff/x' is '-F -f /x' for git grep).
        paths = [] if w in patterns else [word]
        long_value = re.search(r'^--[^=]+=(.*)$', word)
        bundle = re.search(r'^-([A-Za-z0-9]+)', word)
        if long_value:
            paths.append(long_value.group(1))
        elif bundle:
            for letter in re.finditer('[FtfX]', bundle.group(1)):
                paths.append(word[letter.start() + 2:])
        for path in paths:
            if not path:
                continue
            reason = test_git_path(path, work_dir)
            if reason:
                return reason
        if word == '--' or word.lower() == '--end-of-options':
            paths_only = True
    # 'git update-index' only changes a mode: '--chmod=+x' or '--chmod=-x', then paths (checked above).
    if is_git and len(words) > 1 and words[1] == 'update-index':
        if len(words) < 4 or not re.search(r'^--chmod=[+-]x$', words[2]) or any(word.startswith('-') for word in words[3:]):
            return 'Only git update-index --chmod=+x or --chmod=-x with paths is allowed.'
    start = [word.lower() for word in words[:3]]
    if start in (['gh', 'issue', 'list'], ['gh', 'pr', 'list']):
        reason = test_list_fields(tool, words)
        if reason:
            return reason
    if proposals_only and start == ['gh', 'issue', 'create']:
        reason = test_proposal(tool, words, stdin_text)
        if reason:
            return reason
    for rule in rules:
        # A wildcard inside a rule ('git add docs/*') is matched on the whole line.
        if not rule.endswith(' *') and '*' in rule:
            if re.search(ps_compat.wildcard_regex(rule), line):
                return ''
            continue
        rule_words = [part for part in re.sub(r' \*$', '', rule).split(' ') if part]
        if len(rule_words) == 0 or len(rule_words) > len(words):
            continue
        if not rule.endswith(' *') and len(rule_words) != len(words):
            continue
        if tool.lower() == 'powershell':
            same = all(words[k].lower() == rule_words[k].lower() for k in range(len(rule_words)))
        else:
            same = all(words[k] == rule_words[k] for k in range(len(rule_words)))
        if same:
            return ''
    return 'No allow rule of this run names this command.'


def _refusals_file(state_dir, session_id):
    """The file that counts the refusals of one session, or None for what is no plain id."""
    if not re.fullmatch('[A-Za-z0-9-]+', session_id):
        return None
    return os.path.join(state_dir, 'guard-refusals', session_id)


def record_refusal(state_dir, session_id):
    """Counts one refusal of a session. Never raises: the refusal itself must stand."""
    path = _refusals_file(state_dir, session_id)
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='ascii') as handle:
            handle.write('1\n')
    except OSError:
        pass


def take_refusal_count(state_dir, session_id):
    """The number of refusals of a session, which are then forgotten; None if the count
    cannot be read. Never raises: it must not cost the run its line in the ledger."""
    path = _refusals_file(state_dir, session_id)
    if not path or not os.path.exists(path):
        return 0
    try:
        with open(path, 'rb') as handle:
            count = len(handle.readlines())
    except OSError:
        return None
    try:
        os.remove(path)
    except OSError:
        pass
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(description='PreToolUse command guard of the unattended agent runs.')
    parser.add_argument('--settings-file', default='')
    parser.add_argument('--proposals-only', action='store_true')
    arguments = parser.parse_args(argv)
    if not arguments.settings_file:
        return 0
    session_id = ''
    try:
        hook_input = ps_compat.parse_json(sys.stdin.buffer.read().decode('utf-8-sig', errors='replace'))
        session_id = ps_compat.to_text(ps_compat.get_member(hook_input, 'session_id'))
        tool = ps_compat.to_text(ps_compat.get_member(hook_input, 'tool_name'))
        if tool.lower() not in ('bash', 'powershell'):
            return 0
        with open(arguments.settings_file, 'r', encoding='utf-8-sig', errors='replace', newline='') as handle:
            permissions = ps_compat.get_member(ps_compat.parse_json(handle.read()), 'permissions')
        work_dir = ps_compat.to_text(ps_compat.get_member(hook_input, 'cwd'))
        if not work_dir:
            work_dir = os.getcwd()
        command = ps_compat.get_member(ps_compat.get_member(hook_input, 'tool_input'), 'command')
        reason = test_read_only_command(tool, ps_compat.to_text(command), permissions, work_dir,
                                        arguments.proposals_only)
    except Exception as error:
        reason = 'Command guard failed: {}'.format(error)
    if reason:
        record_refusal(os.path.dirname(arguments.settings_file), session_id)
        sys.stderr.write('tgma command guard: {}\n'.format(reason))
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
