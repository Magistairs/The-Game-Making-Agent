"""The plugins enabled at user scope only: unattended runs do not load them (they read the
project and local settings alone, see docs/runner.md). Prints one line per such plugin, with
the command that installs it at project scope; nothing when there is none. Installs nothing.

--project-dir DIR  The project. Default: the current folder.
"""
import kit

import argparse
import os
import sys


def _enabled_plugins(folder, name):
    """`enabledPlugins` of <folder>/<name>, or {} when there is none."""
    document = kit.read_json(os.path.join(folder, name))
    plugins = document.get('enabledPlugins') if isinstance(document, dict) else None
    return plugins if isinstance(plugins, dict) else {}


def get_user_only_plugins(root):
    """The ids (<plugin>@<marketplace>) enabled in the user settings that the project and
    local settings of 'root' do not name. A plugin they set to false was turned off on
    purpose. The kit itself is left out: the runner passes it with --plugin-dir."""
    user_folder = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.join(os.path.expanduser('~'), '.claude')
    user = _enabled_plugins(user_folder, 'settings.json')
    project = os.path.join(root, '.claude')
    named = set(_enabled_plugins(project, 'settings.json')) | set(_enabled_plugins(project, 'settings.local.json'))
    return sorted(plugin for plugin, enabled in user.items()
                  if enabled and plugin not in named and plugin.split('@')[0] not in kit.names())


def get_lines(root):
    """One line per plugin of get_user_only_plugins, as the user reads it."""
    return [('- Plugin {0} is enabled only at user scope: unattended runs do not load it. To add it to '
             'the project, run `claude plugin install {0} --scope project` in the project folder, then '
             'merge the change of .claude/settings.json.').format(plugin)
            for plugin in get_user_only_plugins(root)]


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--project-dir', default='.')
    options = parser.parse_args(argv)
    for line in get_lines(os.path.abspath(options.project_dir)):
        print(line)
    return 0


if __name__ == '__main__':
    sys.exit(main())
