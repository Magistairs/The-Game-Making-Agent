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


def get_pr_changed_paths(number, cwd=None):
    """All paths in a PR, including the old names of renamed files."""
    endpoint = 'repos/{{owner}}/{{repo}}/pulls/{}/files?per_page=100'.format(number)
    lines = gh_lines(['api', '--paginate', endpoint, '--jq', '.[] | @json'], cwd=cwd)
    paths = set()
    for page in map(json.loads, lines):
        for row in page if isinstance(page, list) else [page]:
            if not isinstance(row, dict) or not isinstance(row.get('filename'), str):
                raise ValueError('Invalid changed-file record for PR #{}'.format(number))
            paths.add(row['filename'])
            if isinstance(row.get('previous_filename'), str):
                paths.add(row['previous_filename'])
    return paths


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


def read_checks(rollup):
    """The checks of a PR's statusCheckRollup that count, then the failed and the pending ones
    among them, for the runner, the brief and Accept alike. Values are compared in any case.
    tgma/scan-size (a big diff or a deleted test) is no check: it only keeps a PR out of the
    auto lane, and deleted tests are gated from the diff itself (sensitive changes)."""
    def value(check, name):
        return str(ps_compat.get_member(check, name) or '').upper()
    checks = [check for check in ps_compat.as_list(rollup)
              if ps_compat.is_true(check) and not kit.is_check(ps_compat.get_member(check, 'context'), 'scan-size')]
    failed = [check for check in checks
              if value(check, 'conclusion') in ('FAILURE', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE')
              or value(check, 'state') in ('FAILURE', 'ERROR')]
    # GitHub sometimes leaves a finished job 'IN_PROGRESS': a conclusion and a completion time win.
    pending = [check for check in checks
               if (value(check, 'status') not in ('', 'COMPLETED')
                   and not (value(check, 'conclusion') and value(check, 'completedAt')))
               or value(check, 'state') in ('PENDING', 'EXPECTED')]
    return checks, failed, pending


def checks_state(rollup):
    """'failed', 'pending' or 'green' (read_checks). No check at all gives green: whether some
    are still to come is the caller's question (present_action.get_present_unstarted)."""
    _, failed, pending = read_checks(rollup)
    return 'failed' if failed else 'pending' if pending else 'green'


def set_your_turn_stale(project_dir):
    """Marks the Your turn counts stale after an action that changed what waits for the
    human. The tray watches this file's mtime and refetches from GitHub at
    its next local tick. Never raises: the action itself already succeeded."""
    try:
        kit.write_text_atomic(os.path.join(kit.state_dir(project_dir), 'your-turn-stale'),
                              kit.format_time())
    except Exception:
        pass
