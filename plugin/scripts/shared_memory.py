"""Removals from the shared Claude memory folder (an autoMemoryDirectory of the user
settings, read by every project's improver). Used by improver.py.

Any improver may turn shared entries into its own project's rules, but a removal waits in
.tgma/state/memory-pending.json until every other registered project whose improver reads
that folder has its transcript cursor past the file's change time (an improver idle for
SHARED_MEMORY_IDLE_DAYS days, or a disabled project, does not block). The improver run that
finds it true applies it. A project's own memory folder is not handled here. See
docs/improver.md.
"""
import kit

import datetime
import os
import re
import shutil

import memory_dirs
import project_registry
import ps_compat
import runner_state
import runner_status


SHARED_MEMORY_IDLE_DAYS = 7


def pending_path():
    return os.path.join(runner_state.STATE_DIR, 'memory-pending.json')


def _read_pending():
    pending = kit.read_json(pending_path(), [])
    return [item for item in pending if isinstance(item, dict) and item.get('source')] if isinstance(pending, list) else []


def add_pending(file, new):
    """Keeps the removal of one copied memory file ('new' is the agent's version) for later."""
    pending = _read_pending()
    pending.append({'source': file['source'], 'relative': file['relative'], 'text': file['text'], 'new': new})
    kit.write_json_atomic(pending_path(), pending)


def test_read_by_all(path=''):
    """True when every other registered project whose improver reads the shared memory
    folder of 'path' has its improver's transcript cursor past the file's change time. A
    project whose improver has not run for SHARED_MEMORY_IDLE_DAYS days, or is disabled,
    does not block."""
    folder = memory_dirs.get_auto_memory_directory(runner_state.PROJECT_DIR, memory_dirs.get_claude_home())
    if not folder or not os.path.isfile(path):
        return True
    changed = datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc)
    idle = kit.utc_now() - datetime.timedelta(days=SHARED_MEMORY_IDLE_DAYS)
    for project in project_registry.read_tgma_registry():
        if not os.path.isdir(project) or kit.same_path(project, runner_state.PROJECT_DIR):
            continue
        state = kit.state_dir(project)
        if kit.disabled_markers(state):
            continue
        home = project_registry.get_project_profile(project) or memory_dirs.get_claude_home()
        theirs = memory_dirs.get_auto_memory_directory(project, home)
        if not theirs or not kit.same_path(theirs, folder):
            continue
        counters = kit.read_json(os.path.join(state, 'counters.json'), {})
        entry = ((counters.get('agents') or {}).get('improver') if isinstance(counters, dict) else None) or {}
        cursor = entry.get('cursor') or {}
        last_run = kit.parse_time(cursor.get('lastRunAt')) if isinstance(cursor.get('lastRunAt'), str) else None
        if not last_run or last_run < idle:
            continue
        read_until = kit.parse_time(cursor.get('transcriptTime')) if isinstance(cursor.get('transcriptTime'), str) else None
        if not read_until or read_until < changed:
            return False
    return True


def _without_lines(text, removed):
    """'text' without one occurrence of each line of 'removed' (blank lines kept)."""
    left = {}
    for line in removed:
        if ps_compat.trim(line):
            left[line] = left.get(line, 0) + 1
    kept = []
    for line in re.split(r'(?<=\n)', text):
        bare = line.rstrip('\r\n')
        if left.get(bare, 0) > 0:
            left[bare] -= 1
            continue
        kept.append(line)
    return ''.join(kept)


def apply_pending(test_memory_path, test_through_link):
    """Applies the removals from shared memory that waited (update_improver_memory) once
    the other improvers have read the file. Only lines go: a line added since stays.
    'test_memory_path' and 'test_through_link' are improver.py's guards."""
    if not os.path.isfile(pending_path()):
        return
    pending = _read_pending()
    backup = os.path.join(runner_state.STATE_DIR, 'memory-backup', kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S'))
    waiting = []
    for item in pending:
        source = item['source']
        if not os.path.isfile(source) or not test_memory_path(source) or test_through_link(source):
            continue
        if not test_read_by_all(source):
            waiting.append(item)
            continue
        current = ps_compat.read_all_text(source)
        new = item.get('new') or ''
        if ps_compat.trim(new) == 'TGMA-DELETE':
            result = '' if current == item.get('text') else _without_lines(current, re.split(r'\r?\n', item.get('text') or ''))
        else:
            old_lines = re.split(r'\r?\n', item.get('text') or '')
            left = {}
            for line in re.split(r'\r?\n', new):
                left[line] = left.get(line, 0) + 1
            removed = []
            for line in old_lines:
                if left.get(line, 0) > 0:
                    left[line] -= 1
                else:
                    removed.append(line)
            result = _without_lines(current, removed)
        if result == current:
            continue
        kept = os.path.join(backup, item.get('relative') or os.path.basename(source))
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        shutil.copy2(source, kept)
        if not ps_compat.trim(result) and ps_compat.trim(new) == 'TGMA-DELETE':
            os.remove(source)
        else:
            runner_status.write_utf8_file(source, result)
        runner_status.write_log('Improver: removed memory from {} (old version in {}).'.format(source, kept))
    kit.write_json_atomic(pending_path(), waiting)
