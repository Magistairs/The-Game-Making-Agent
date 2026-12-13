"""Shared redaction of untrusted output (a test log, a command's output) before it is
published. Import it. protect_log_text keeps the lines; get_safe_fence sizes a code fence
around text."""
import kit
import ps_compat

import os
import re

# The formats a secret is recognised by, each with the name of its kind.
SECRET_FORMATS = [
    ('API or GitHub token', r'\b(?:gh[pousr]_|github_pat_|sk-|xox[a-z]-)[\w-]{8,}'),
    ('AWS access key', r'\b(?:AKIA|ASIA)[0-9A-Z]{16}'),
    ('Google API key', r'\bAIza[\w-]{30,}'),
    ('JSON web token', r'\beyJ[\w-]+\.[\w-]+(?:\.[\w-]*)?'),
    ('private key', r'-----BEGIN [A-Z ]*PRIVATE KEY.*'),
]
URL_CREDENTIALS_PATTERN = r'(?<=://)[^/\s@]+(?=@)'
# Token formats, replaced one after the other with '[redacted]', case ignored: the secrets,
# then the credentials of a URL.
REDACT_PATTERNS = [pattern for _kind, pattern in SECRET_FORMATS] + [URL_CREDENTIALS_PATTERN]

# Two more formats, applied after those above: a value that follows a keyword. The
# PowerShell version wrote them with a lookbehind of variable length,
#   (?<=\bbearer |\bauthorization["']?\s*:\s*["']?(?:basic |token )?)[\w.~+/=-]{8,}
#   (?<=(?:token|secret|passw(?:or)?d|api[_-]?key)[\w-]*["']?\s*[:=]\s*["']?)[^\s"',;\[]{6,}
# which Python's re module does not have. Each entry gives the same matches in three parts:
# the places where a value may start (after the last character a keyword part can end
# with, and before the shortest value), the keyword part written backwards (it is matched
# on the reversed text, from the place where the value starts), and the value.
REDACT_AFTER_KEYWORD = [
    (r'(?<=[\s:"\'])(?=[\w.~+/=-]{8})',
     r' reraeb\b|(?: cisab| nekot)?["\']?\s*:\s*["\']?noitazirohtua\b',
     r'[\w.~+/=-]{8,}'),
    (r'(?<=[\s:="\'])(?=[^\s"\',;\[]{6})',
     r'["\']?\s*[:=]\s*["\']?[\w-]*(?:nekot|terces|d(?:ro)?wssap|yek[_-]?ipa)',
     r'[^\s"\',;\[]{6,}'),
]

SECRET_PATTERNS = [(kind, re.compile(ps_compat.regex(pattern), re.IGNORECASE))
                   for kind, pattern in SECRET_FORMATS]
URL_CREDENTIALS = re.compile(ps_compat.regex(URL_CREDENTIALS_PATTERN), re.IGNORECASE)
PLAIN_PATTERNS = [pattern for _kind, pattern in SECRET_PATTERNS] + [URL_CREDENTIALS]
AFTER_KEYWORD_PATTERNS = [tuple(re.compile(ps_compat.regex(part), re.IGNORECASE) for part in entry)
                          for entry in REDACT_AFTER_KEYWORD]
_HOME_PATH = re.compile(ps_compat.regex(
    r'(?<![\w.-])(?:[A-Z]:|(?:/mnt)?/[a-z](?=/))?[\\/]+(?:home|Users)[\\/]+'
    r'(?:[^\\/\s"\':]+(?: [^\\/\s"\':]+)?(?=[\\/])|[^\\/\s"\':]+)'), re.IGNORECASE)
_MENTION = re.compile(ps_compat.regex(r'@(?=\w)'))
_BACKTICKS = re.compile('`+')


def redact_after_keyword(text, starts, keyword_reversed, value, keep=None):
    """Replaces with '[redacted]' every value that follows the keyword part, as a regular
    expression with a lookbehind does: the leftmost place first, then on from its end, and
    the keyword part may reach into what was already replaced. When 'keep' is given,
    keep(text, start, raw) returning true leaves that value untouched."""
    reversed_text = None
    pieces = []
    position = 0
    for start in starts.finditer(text):
        at = start.start()
        if at < position:
            continue
        if reversed_text is None:
            reversed_text = text[::-1]
        if not keyword_reversed.match(reversed_text, len(text) - at):
            continue
        found = value.match(text, at)
        if not found:
            continue
        if keep and keep(text, at, found.group(0)):
            continue
        pieces.append(text[position:at])
        pieces.append('[redacted]')
        position = found.end()
    pieces.append(text[position:])
    return ''.join(pieces)


def home_dir():
    """The home folder of the current user, as PowerShell's $HOME."""
    return os.path.expanduser('~')


def protect_log_text(text, path=()):
    """Token formats out, the given paths (a worktree) and home folders replaced, no
    @mention (an '@' before a word character gets a space), no HTML comment opener."""
    t = '' if text is None else str(text)
    for pattern in PLAIN_PATTERNS:
        t = pattern.sub('[redacted]', t)
    for starts, keyword_reversed, value in AFTER_KEYWORD_PATTERNS:
        t = redact_after_keyword(t, starts, keyword_reversed, value)
    if isinstance(path, str):
        path = [path]
    paths = [p for p in (path or ()) if p and len(p) > 1]
    for p in sorted(paths, key=len, reverse=True):
        t = t.replace(p, '<worktree>').replace(p.replace('\\', '/'), '<worktree>')
    home = home_dir()
    if len(home) > 1:
        t = t.replace(home, '~')
    t = _HOME_PATH.sub('~', t)
    t = _MENTION.sub('@ ', t)
    return t.replace('<!--', '< !--')


def get_safe_fence(text):
    """A backtick fence longer than any backtick run in 'text' (at least 4), so the text
    cannot close it."""
    longest = 0
    for match in _BACKTICKS.finditer('' if text is None else str(text)):
        longest = max(longest, len(match.group()))
    return '`' * max(4, longest + 1)
