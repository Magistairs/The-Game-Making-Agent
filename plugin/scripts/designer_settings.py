"""Writes the permission settings of an unattended tgma:designer run.

Pass the file to 'claude --settings', with '--permission-mode dontAsk'.
Mode propose: read commands, and writes under .tgma/state/designer/proposals/ only (the
runner files the issues from these files). No gh command.
Mode ux: the rights of propose, plus reading the captures of the project and selected project guidance.
Mode sync: read commands, 'git add docs/*', 'git add docs', 'git commit', and edits of
docs/** only, plus the same for each design doc outside docs/ (--design-docs) and for the
project's README.md when it has one. No gh command.
Read also covers the Markdown files of project-enabled guidance skills.
No mode can push, merge or open a pull request. Prints the path of the file.

--project-dir: root of the project's main checkout.
--mode: 'propose', 'ux' or 'sync'.
--out-file: default <project-dir>/.tgma/state/designer-<mode>-settings.json.
--design-docs: the design docs, as designer_run.get_design_docs returns them.
"""
import kit
import ps_compat
import process_plugins
import readonly_guard

import argparse
import os
import sys

MODES = ['propose', 'ux', 'sync']


def get_shell_rules(command):
    return ['Bash({})'.format(command), 'PowerShell({})'.format(command)]


def get_readme(project_dir):
    """['README.md'] when the project has this file at its root, else []: a sync run may correct
    it, never create it. The exact name, also on a file system that ignores the case."""
    return [name for name in os.listdir(project_dir) if name == 'README.md']


def write_designer_settings(project_dir, mode, out_file=None, design_docs=(), plugin_dir=kit.PLUGIN_ROOT, guidance=None):
    """Writes the settings file and returns its path. plugin_dir: the plugin the agent runs."""
    if mode.lower() not in MODES:
        raise ValueError("Cannot validate argument on parameter 'Mode'. The argument \"{}\" does not belong "
                         'to the set "{}".'.format(mode, ','.join(MODES)))
    project_dir = ps_compat.resolve_path(project_dir)
    if not out_file:
        out_file = kit.project_path(project_dir, 'state', 'designer-{}-settings.json'.format(mode))

    # The only external material besides captures is project-enabled Markdown guidance.
    # Grep and Glob follow the Read rules. The run starts in a detached worktree (designer_run.py),
    # which holds none of the main checkout's git-ignored state: no telemetry logs to deny.
    allow = ['Read(./**)']
    if mode.lower() == 'ux':
        # .tgma/state is not in a worktree, and a project's worktree has no plugin files.
        allow.append(readonly_guard.convert_to_read_rule(kit.project_path(project_dir, 'state', 'captures')))
    if guidance is None:
        guidance = process_plugins.guidance_files(project_dir, plugin_dir)
    for _, _, files in guidance:
        for guide in files:
            allow.append(readonly_guard.convert_to_read_rule(guide).replace('/**)', ')'))
    prefixes = ['git status', 'git log', 'git diff', 'git show', 'git ls-files', 'git rev-parse', 'git grep']
    deny = ['NotebookEdit']
    denied = ['gh', 'git push', 'git fetch', 'git merge', 'git rebase']

    if mode.lower() != 'sync':
        # The runner turns these files into status:proposed issues after the run.
        allow += ['Edit(./.tgma/state/designer/proposals/**)', 'Write(./.tgma/state/designer/proposals/**)']
        denied += ['git add', 'git commit']
    else:
        prefixes += ['git commit']
        # 'git add docs/design' must match. The runner also refuses any other path (designer_run.py).
        allow += get_shell_rules('git add docs')
        allow += get_shell_rules('git add docs/*')
        allow += ['Edit(./docs/**)', 'Write(./docs/**)']
        for doc in list(design_docs) + get_readme(project_dir):
            if doc == 'docs' or doc.startswith('docs/'):
                continue
            target = doc
            if not os.path.isfile(os.path.join(project_dir, doc)):
                target = doc + '/**'
                allow += get_shell_rules('git add {}/*'.format(doc))
            allow += ['Edit(./{})'.format(target), 'Write(./{})'.format(target)]
            allow += get_shell_rules('git add {}'.format(doc))
            if ' ' in doc:
                allow += get_shell_rules('git add "{}"'.format(doc))
        denied += ['git add -A', 'git add .', 'git add --all', 'git commit -a', 'git commit --all']
    for prefix in prefixes:
        allow += get_shell_rules(prefix)
        allow += get_shell_rules(prefix + ' *')

    # Deny wins over any allow rule of the user's own settings.
    for prefix in denied:
        deny += get_shell_rules(prefix)
        deny += get_shell_rules(prefix + ' *')
    # 'git diff --output=<file>' writes a file; '--no-index' reads any file of the PC;
    # 'git grep -O' and '--open-files-in-pager' run a program.
    for pattern in ['git *--output*', 'git *--ext-diff*', 'git *--no-index*',
                    'git grep -O*', 'git grep * -O*', 'git grep *--open-files-in-pager*']:
        deny += get_shell_rules(pattern)

    # The hook reads each command as the shell will, which the rules above cannot.
    settings = {'permissions': {'allow': ps_compat.unique(allow), 'deny': ps_compat.unique(deny)},
                'hooks': readonly_guard.get_read_only_guard_hooks(out_file)}
    kit.write_text_atomic(out_file, kit.to_json(settings))
    return out_file


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Writes the permission settings of an unattended tgma:designer run.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--mode', required=True)
    parser.add_argument('--out-file', default='')
    parser.add_argument('--design-docs', nargs='*', default=[])
    arguments = parser.parse_args(argv)
    try:
        print(write_designer_settings(arguments.project_dir, arguments.mode, arguments.out_file, arguments.design_docs))
    except (OSError, ValueError) as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
