"""Live progress of a headless Claude run, read from its stream-json output (one JSON event
per line). Imported by the runner, which writes the result to status.json (docs/runner.md).
"""
import datetime
import json
import re

import kit


def _opt(obj, name, default=None):
    """Get-Opt of the runner: the value of a key, or 'default' when 'obj' is no JSON
    object, has no such key or holds null there."""
    value = obj.get(name) if isinstance(obj, dict) else None
    return default if value is None else value


def new_run_progress(ticket, max_turns, test_command=''):
    """The state of one run, fed line by line to update_run_progress."""
    return {
        'ticket': ticket, 'max_turns': max_turns, 'started_at': kit.format_time(),
        'test_command': test_command, 'turns': 0, 'messages': {}, 'last_tool': None,
        'phase': 'implementing', 'subagents': {},
        'last_write': datetime.datetime.min.replace(tzinfo=datetime.timezone.utc),
    }


def limit_progress_text(text, max):
    line = re.split(r'\r?\n', str(text or ''))[0].strip()
    if len(line) > max:
        return line[:max - 3] + '...'
    return line


def get_tool_target(name, tool_input):
    """The short target of a tool call: a path, the first line of a command, a pattern.
    Never contents."""
    for key in ('file_path', 'notebook_path', 'path', 'pattern', 'url', 'command', 'description'):
        value = _opt(tool_input, key, None)
        if not isinstance(value, str) or not value:
            continue
        if name == 'Bash' and key != 'command':
            continue
        return limit_progress_text(value, 80)
    return ''


_TEST_COMMAND = re.compile(r'\btest\.\w+\b|\bpester\b|\bpytest\b|'
                           r'\b(npm|yarn|pnpm|dotnet|cargo|go|make)\s+(run\s+)?test\b', re.IGNORECASE)


def update_run_progress(progress, line):
    """Feeds one line of the stream. A line that is not JSON, and an unknown event, change
    nothing."""
    if not line or not line.startswith('{'):
        return
    try:
        event = json.loads(line)
    except ValueError:
        return
    message = _opt(event, 'message', None)
    content = _opt(message, 'content', [])
    if not isinstance(content, list):
        content = [content]
    # Events of a subagent carry the id of the call that started it. They are not turns.
    nested = _opt(event, 'parent_tool_use_id', None) is not None
    kind = _opt(event, 'type', None)
    if kind == 'assistant':
        id = str(_opt(message, 'id', ''))
        if not nested and id and id not in progress['messages']:
            progress['messages'][id] = True
            progress['turns'] += 1
        for block in content:
            if _opt(block, 'type', '') != 'tool_use':
                continue
            name = str(_opt(block, 'name', ''))
            tool_input = _opt(block, 'input', None)
            progress['last_tool'] = {'name': name, 'target': get_tool_target(name, tool_input)}
            if nested:
                continue
            if name in ('Task', 'Agent'):
                progress['subagents'][str(_opt(block, 'id', ''))] = str(_opt(tool_input, 'subagent_type', 'subagent'))
            phase = 'implementing'
            if progress['subagents']:
                if [agent for agent in progress["subagents"].values() if re.search("reviewer", agent, re.IGNORECASE)]:
                    phase = 'reviewing'
            elif name == 'Bash':
                command = str(_opt(tool_input, 'command', ''))
                if (progress['test_command'] and progress['test_command'] in command) or _TEST_COMMAND.search(command):
                    phase = 'testing'
            progress['phase'] = phase
    elif kind == 'user':
        for block in content:
            if _opt(block, 'type', '') == 'tool_result':
                progress['subagents'].pop(str(_opt(block, 'tool_use_id', '')), None)


def get_stream_result(text):
    """The result event of a stream-json output; else the whole text as one JSON document
    (the old output format); else None."""
    text = str(text or '')
    for line in reversed(re.split(r'\r?\n', text)):
        if line.startswith('{') and re.search(r'"type"\s*:\s*"result"', line, re.IGNORECASE):
            try:
                return json.loads(line)
            except ValueError:
                pass
    try:
        return json.loads(text)
    except ValueError:
        return None
