"""The clean marker of a project. The runner writes it, and the session start and the tray
read it: the project is clean when the backlog is truly empty and no agent of the
maintenance sweep has unseen commits (docs/runner.md, Maintenance sweep).
"""
import kit

import os

CLEAN_PROJECT_LINE = 'The project is clean: give the next instructions or run /tgma:phase.'


def get_clean_project_path(project_dir):
    return kit.project_path(project_dir, 'state', 'clean')


def set_clean_project(project_dir, clean):
    path = get_clean_project_path(project_dir)
    if clean:
        with open(path, 'w', encoding='utf-8', newline=''):
            pass
    elif os.path.lexists(path):
        os.remove(path)


def test_clean_project(project_dir, issue_labels):
    """The marker, unless an open issue (label names of each in issue_labels) got work
    since."""
    for labels in issue_labels or []:
        if labels is None or isinstance(labels, str):
            labels = [labels]
        for label in labels:
            if isinstance(label, str) and label.lower() in ('status:ready', 'status:in-progress'):
                return False
    return os.path.lexists(get_clean_project_path(project_dir))
