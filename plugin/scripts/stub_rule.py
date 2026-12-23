"""Shared by the runner and sensitive_changes.py: the stub rule. A folder stubs/<name>/
holds only a package.json with the fields name, version and private, because npm runs the
lifecycle scripts of a file: package on install."""
import kit
import ps_compat

import os
import stat

ALLOWED_FIELDS = ('name', 'version', 'private')


def _children(folder):
    """The entries of a folder as PowerShell lists them: folders first, then files, each
    group by name without regard to case. Hidden entries are included. Raises OSError when
    the folder cannot be listed."""
    names = os.listdir(folder)
    names.sort(key=lambda name: (name.lower(), name))
    paths = [os.path.join(folder, name) for name in names]
    return [p for p in paths if os.path.isdir(p)] + [p for p in paths if not os.path.isdir(p)]


def _descendants(folder):
    """Every file and folder below 'folder': its entries, then those of each of its
    folders. A link to a folder is listed and not followed."""
    entries = _children(folder)
    found = list(entries)
    for entry in entries:
        if os.path.isdir(entry) and not _is_reparse_point(entry):
            found.extend(_descendants(entry))
    return found


def _is_reparse_point(path):
    """A symbolic link, or on Windows a junction."""
    if os.path.islink(path):
        return True
    if os.name == 'nt':
        try:
            attributes = os.lstat(path).st_file_attributes
        except (OSError, AttributeError):
            return False
        return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return False


def _link_type(path):
    """Whether PowerShell gives the entry a LinkType: a symbolic link, a junction, or a
    file with more than one hard link."""
    if _is_reparse_point(path):
        return True
    try:
        status = os.stat(path)
    except OSError:
        return False
    return not stat.S_ISDIR(status.st_mode) and status.st_nlink > 1


# The members PowerShell shows for an array, in its order.
_ARRAY_MEMBERS = ['Length', 'LongLength', 'Rank', 'SyncRoot', 'IsReadOnly', 'IsFixedSize',
                  'IsSynchronized', 'Count']


def _field_names(data):
    """The field names the PowerShell version reads from a parsed manifest. It reads the
    members of whatever ConvertFrom-Json gives: an object without field gives one empty
    name (so {} is a violation), a text gives 'Length', a number or a boolean an empty
    name, and an array of one value stands for that value. Raises ValueError for what the
    PowerShell version cannot use: null, or an array of several values."""
    unrolled = False
    if isinstance(data, list):
        if not data:
            return ['']
        if len(data) != 1:
            raise ValueError('not an object')
        data = data[0]
        unrolled = True
    if data is None:
        raise ValueError('not an object')
    if isinstance(data, dict):
        return list(data) or ['']
    if isinstance(data, str):
        return ['Length']
    if isinstance(data, list) and unrolled:
        return list(_ARRAY_MEMBERS)
    return ['']


def get_stub_violation(root):
    """The violations of the stubs/ folder inside 'root', one message per problem. Nothing
    when 'root' has no stubs/ folder. Never raises on a bad stub: that is a violation. A
    stubs that is a link is never followed, so no name of its target is reported."""
    stubs = os.path.join(root, 'stubs')
    if not os.path.lexists(stubs):
        return []
    if _is_reparse_point(stubs) or not os.path.isdir(stubs):
        return ['stubs: must be a folder, not a link or a file']
    try:
        items = _children(stubs)
    except OSError:
        return ['stubs: cannot be listed']
    violations = []
    for item in items:
        name = os.path.basename(item)
        if not os.path.isdir(item):
            violations.append('stubs/{}: a stub is a folder holding only package.json'.format(name))
            continue
        base = 'stubs/' + name
        if _link_type(item):
            violations.append(base + ': a symbolic link is not allowed')
            continue
        try:
            files = _descendants(item)
        except OSError:
            violations.append(base + ': cannot be listed')
            continue
        for file in files:
            relative = file[len(item):].lstrip('\\/').replace('\\', '/')
            if relative != 'package.json':
                violations.append("{}: extra file or folder '{}'".format(base, relative))
            elif _link_type(file):
                violations.append(base + ': package.json is a symbolic link')
        manifest = os.path.join(item, 'package.json')
        if not os.path.lexists(manifest) or os.path.isdir(manifest):
            violations.append(base + ': no package.json')
            continue
        if _link_type(manifest):
            continue  # Reported above, and never opened: it would read the link's target.
        try:
            with open(manifest, 'r', encoding='utf-8-sig', errors='replace', newline='') as handle:
                text = handle.read().lstrip('﻿')
            fields = _field_names(ps_compat.parse_json(text))
        except (OSError, ValueError, RecursionError):
            violations.append(base + '/package.json: cannot be parsed')
            continue
        for field in fields:
            if field not in ALLOWED_FIELDS:
                violations.append("{}/package.json: field '{}' is not allowed (only name, version, private)".format(base, field))
    return violations
