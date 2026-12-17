"""Shared by designer_run.py and lint_config.py: which designDocs entries of the config the
designer may read and edit. The sync run edits each one unattended, so an entry must be a
plain path inside the repository that names neither something that runs on the PC nor code.
read_milestones (tray.py, your_turn.py and present_brief.py) reads the current milestone from those docs.
"""
import generated_assets
import kit
import ps_compat

import json
import os
import re

# File types that make an entry code, not design docs (a project may hold PowerShell code).
DESIGN_DOC_CODE_EXTENSIONS = ['.ps1', '.psm1', '.sh', '.bash', '.bat', '.cmd', '.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx',
                              '.c', '.cc', '.cpp', '.cxx', '.h', '.hpp', '.cs', '.java', '.kt', '.go', '.rs', '.rb', '.php', '.lua', '.gd', '.swift',
                              '.glsl', '.hlsl', '.wgsl', '.shader', '.vert', '.frag', '.comp']

# PowerShell's -match ignores case, which for .NET also takes the Kelvin sign (U+212A) as a
# 'k' and the dotted capital I (U+0130) as an 'i'.
_PLAIN_PATH = re.compile('^[A-Za-z0-9 _./Kİ-]+$')


def _extension(path):
    """[IO.Path]::GetExtension: from the last dot of the name, '' when the name has none or
    ends with it. A name that starts with its only dot is all extension ('.py')."""
    name = path.replace('\\', '/').rsplit('/', 1)[-1]
    index = name.rfind('.')
    if index < 0 or index == len(name) - 1:
        return ''
    return name[index:]


def _is_code(path):
    return _extension(path).lower() in DESIGN_DOC_CODE_EXTENSIONS


def _normalize(text):
    return re.sub(r'^(\./)+', '', text.replace('\\', '/'))


def get_design_doc_entry(entry, root, config):
    """The entry as a plain relative path with forward slashes, the reason it is refused ('' for
    none), under 'path' and 'reason'. config is the project's config object."""
    path = _normalize(ps_compat.to_text(entry)).rstrip('/')
    reason = ''
    if not _PLAIN_PATH.search(path) or [part for part in path.split('/') if not part or part.startswith('.')]:
        reason = 'not a plain relative path'
    elif path != 'docs' and not path.startswith('docs/'):
        # Under docs/ the sync run may already edit everything.
        try:
            patterns = generated_assets.get_sensitive_pattern(json.dumps(config), root)
            # Matched as a folder: a toolchain word names a file or a folder, and the design
            # doc may not be inside either.
            hit = next((pattern for pattern in patterns
                        if generated_assets.test_sensitive_path(path, [re.sub(r'/\*\*$', '', pattern) + '/**'])), None)
            if hit is not None:
                reason = "overlaps the sensitive path '{}'".format(hit)
        except kit.KitError as error:
            reason = str(error)
        if not reason:
            full = os.path.join(root, path)
            code = False
            if os.path.isdir(full):
                # Hidden files count, links to folders are not followed.
                for _folder, _folders, files in os.walk(full):
                    if any(_is_code(name) for name in files):
                        code = True
                        break
            elif _is_code(path):
                code = True
            if code:
                reason = 'holds code'
    return {'path': path, 'reason': reason}


_MILESTONE = re.compile(r'^\s*(?:[-*]\s+)?(?:\*\*)?Current milestone(?::\*\*|\*\*:|:)\s*(.+?)\s*$', re.IGNORECASE | re.MULTILINE)


def read_milestones(project_dir):
    """The value of each `Current milestone:` line of the design docs (docs/design/, or the
    designDocs of the config), in the order of the files. The first one is the current milestone."""
    config = kit.read_config(project_dir)
    entries = config.get('designDocs')
    entries = [e for e in entries if isinstance(e, str)] if isinstance(entries, list) else []
    values = []
    for entry in entries or ['docs/design']:
        doc = get_design_doc_entry(entry, project_dir, config)
        if doc['reason']:
            continue
        root = os.path.join(project_dir, doc['path'])
        if os.path.isfile(root):
            found = [(os.path.dirname(root), [os.path.basename(root)])]
        else:
            found = [(folder, files) for folder, _names, files in sorted(os.walk(root))]
        for folder, files in found:
            for name in sorted(files):
                if not name.endswith('.md'):
                    continue
                try:
                    with open(os.path.join(folder, name), encoding='utf-8', errors='replace') as stream:
                        values += _MILESTONE.findall(stream.read())
                except OSError:
                    continue
    return values
