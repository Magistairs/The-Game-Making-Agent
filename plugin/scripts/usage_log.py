"""Appends one event to the local usage log .tgma/state/usage.jsonl. No Claude call.

Called by the surfaces of the kit (dashboard, tray) with --surface and --action, and by
two hooks (see ../hooks/hooks.json) with --hook: UserPromptSubmit for a typed skill, and
PostToolUse on the Skill tool for one the model starts. The hook reads its input from
stdin and keeps only the name of a tgma:* skill, never the prompt or the arguments.
Nothing is printed and nothing leaves the machine. The file keeps the last 90 days and
5,000 lines. Outside a tgma project, and in the runner's unattended sessions
(TGMA_UNATTENDED), nothing is written. Never fails.
"""
import sys

try:
    import kit
except SystemExit:
    # A Python that is too old: the session start says so, this hook stays silent.
    sys.exit(0)

import argparse
import json
import os
import re

import project_scope
import usage_lib


def _text(value):
    if value is None:
        return ''
    return value if isinstance(value, str) else str(value)


def _read_stdin():
    """The whole standard input as UTF-8 text, whatever the console code page."""
    stream = getattr(sys.stdin, 'buffer', None)
    if stream is None:
        return sys.stdin.read()
    return stream.read().decode('utf-8-sig', errors='replace')


def usage_log(project_dir=None, surface=None, action=None, hook=False):
    """Logs one event, or with 'hook' the tgma:* skill named by the hook input on stdin.
    Never raises."""
    try:
        if hook:
            if kit.getenv('UNATTENDED'):
                return
            if not project_dir:
                project_dir = os.environ.get('CLAUDE_PROJECT_DIR')
            if not project_dir:
                project_dir = os.getcwd()
            text = _read_stdin()
            data = json.loads(text) if text.strip() else None
            if not isinstance(data, dict):
                data = {}
            tool_input = data.get('tool_input')
            skill = isinstance(tool_input, dict) and tool_input.get('skill')
            prompt = '/' + _text(skill) if skill else _text(data.get('prompt'))
            match = re.match(r'\s*/(tgma:[a-z0-9-]+)', prompt, re.IGNORECASE)
            if not match:
                return
            surface = 'skill'
            action = match.group(1)
        if project_dir and os.path.isfile(kit.config_path(project_dir)):
            if hook:
                project_dir = project_scope.get_main_checkout(project_dir)
                if kit.disabled_markers(kit.state_dir(project_dir)):
                    return
            usage_lib.add_usage_event(project_dir, surface, action)
    except Exception:
        pass


class _Parser(argparse.ArgumentParser):
    """A wrong argument must not print or fail: a hook never fails a session."""

    def error(self, message):
        raise ValueError(message)


def main(argv=None):
    try:
        parser = _Parser(description=__doc__.splitlines()[0], add_help=False)
        parser.add_argument('--project-dir')
        parser.add_argument('--surface')
        parser.add_argument('--action')
        parser.add_argument('--hook', action='store_true')
        options = parser.parse_known_args(argv)[0]
        usage_log(options.project_dir, options.surface, options.action, options.hook)
    except Exception:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
