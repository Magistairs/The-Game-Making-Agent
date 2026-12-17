"""Shared gh runner for the kit scripts that call gh themselves.

gh 2.106+ prints "hint: ..." blocks on stderr: stderr never reaches the output or a JSON
parser, and is only reported when gh exits non-zero.
"""
import json
import os

import kit
import ps_compat


def gh_lines(arguments, cwd=None):
    """Runs gh. Returns its stdout lines. Raises kit.CommandError on a non-zero exit, with
    gh's stderr in the message. kit.run kills a call past kit.GH_TIMEOUT: it fails with
    'timed out'."""
    return ps_compat.output_lines(kit.run(['gh'] + list(arguments), cwd=cwd, check=True).out)


def gh_text(arguments, cwd=None):
    """The same, as one trimmed text."""
    return '\n'.join(gh_lines(arguments, cwd=cwd)).strip()


def gh_json(arguments, cwd=None):
    """The same, parsed as JSON. Empty output gives None."""
    text = gh_text(arguments, cwd=cwd)
    return json.loads(text) if text else None


def read_list(arguments, cwd=None, parse=json.loads):
    """The issues or PRs of a list that must never read as empty by mistake. Each output line
    is a JSON array (`gh ... list --json`, or one per page with `gh api --paginate`) or one
    item of it. An empty list is '[]': no output at all, or anything but numbered items, is a
    failure. A failed read is tried once more, then its error is raised."""
    for last in (False, True):
        try:
            pages = [parse(line) for line in gh_lines(arguments, cwd=cwd) if line.strip()]
            items = [item for page in pages for item in (page if isinstance(page, list) else [page])]
            if not pages or not all(isinstance(item, dict) and 'number' in item for item in items):
                raise ValueError('gh {} gave no JSON list'.format(' '.join(arguments[:2])))
            return items
        except Exception:
            if last:
                raise


def issue_state_arguments(reference):
    """The gh arguments that print the state ('open' or 'closed') of 'owner/repo#n', an issue
    or a PR of another repository."""
    repo, number = reference.split('#')
    return ['api', 'repos/{}/issues/{}'.format(repo, number), '--jq', '.state']


def read_issue_state(reference, cwd=None):
    """That state, or '' when it cannot be read (no access, missing): it then counts as open."""
    try:
        return gh_text(issue_state_arguments(reference), cwd=cwd).lower()
    except kit.KitError:
        return ''


def set_your_turn_stale(project_dir):
    """Marks the Your turn counts stale after an action that changed what waits for the
    human. The tray and the dashboards watch this file's mtime and refetch from GitHub at
    their next local tick. Never raises: the action itself already succeeded."""
    try:
        kit.write_text_atomic(os.path.join(kit.state_dir(project_dir), 'your-turn-stale'),
                              kit.format_time())
    except Exception:
        pass
