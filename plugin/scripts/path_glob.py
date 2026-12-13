"""The globs that match paths of a repository, and the test paths of a project, shared by
diff_scan.py and health_metrics.py.

Globs: ** crosses folders, * and ? stay inside one. Case-insensitive.
"""
import kit
import ps_compat

import re

DEFAULT_TEST_PATHS = ['**/*.test.*', '**/*.tests.*', '**/*.spec.*', '**/tests/**', '**/test/**', '**/__tests__/**']


def convert_to_glob_regex(glob):
    g = ps_compat.utf16(glob.replace('\\', '/').lstrip('/'))
    parts = ['^']
    i = 0
    while i < len(g):
        c = g[i]
        if c == '*' and i + 1 < len(g) and g[i + 1] == '*':
            if i + 2 < len(g) and g[i + 2] == '/':
                parts.append('(?:.*/)?')
                i += 3
            else:
                parts.append('.*')
                i += 2
        elif c == '*':
            parts.append('[^/]*')
            i += 1
        elif c == '?':
            parts.append('[^/]')
            i += 1
        else:
            parts.append(re.escape(c))
            i += 1
    parts.append('$')
    # DOTALL: a file name may hold a newline.
    return re.compile(''.join(parts), re.IGNORECASE | re.DOTALL)


def test_glob(regexes, path):
    path = ps_compat.utf16(path)
    return any(regex.search(path) for regex in regexes)


def project_test_regexes(config):
    """The test paths of a parsed config.json: scan.testPaths, or the default ones when it is
    missing or empty."""
    paths = ps_compat.as_list(ps_compat.get_member(ps_compat.get_member(config, 'scan'), 'testPaths'))
    return [convert_to_glob_regex(ps_compat.to_text(glob)) for glob in paths or DEFAULT_TEST_PATHS]
