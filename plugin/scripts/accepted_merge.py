"""Imported by present_action.py, the runner and the present brief: the accept of a PR that only
conflicts with the base branch, while it or its issue has a label that asks to see the PR before it
merges (HELD_LABELS). The human saw it, so after a merge-only iteration the runner merges it like
a PR without the label (runner_merge.get_auto_merge_blocker).

state/accepted-merge/issue-<n>.json holds the PR and the head the human accepted. It counts for
that PR only, and any other verdict removes it. Only this file counts: nothing the implementer
writes.
"""
import os

import kit

HELD_LABELS = ('merge:present', 'feedback:play')


def _path(project_dir, issue):
    return kit.project_path(project_dir, 'state', 'accepted-merge', 'issue-{}.json'.format(issue))


def test_held(labels):
    """Whether one of these labels of a PR and its issue keeps the PR out of the auto lane."""
    return any(str(label).lower() in HELD_LABELS for label in labels)


def save(project_dir, issue, pr, head):
    path = _path(project_dir, issue)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='') as stream:
        stream.write(kit.to_json({'pr': int(pr), 'head': head}, None))


def get_head(project_dir, issue, pr):
    """The head the human accepted for this PR of the issue, or ''."""
    record = kit.read_json(_path(project_dir, issue))
    if not isinstance(record, dict) or str(record.get('pr')) != str(pr):
        return ''
    return str(record.get('head') or '')


def remove(project_dir, issue):
    try:
        os.remove(_path(project_dir, issue))
    except OSError:
        pass
