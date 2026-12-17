"""Lists the files the open tickets name, with those tickets, so that a new ticket on the
same file can be ordered when it is written (ticket skill and designer). A file counts as the
runner queue counts it (runner_queue.get_ticket_paths): in backticks, with an extension.
Only issues of trusted authors are listed. A ticket that is not accepted yet (proposed,
discussed or untriaged) is marked 'name only': a new ticket names it and never depends on it,
so that a ready ticket does not wait for triage.

    python3 ticket_overlap.py [--project-dir <dir>]
"""
import argparse
import json
import sys

import kit
import gh_lib
import runner_queue
import trust


DEPENDABLE_STATUSES = ('status:accepted', 'status:ready', 'status:in-progress', 'status:in-review',
                       'status:blocked')


def format_named_files(issues):
    """One line per named file: '`path`: #1 (labels) title; #2 (labels, name only) ...'.
    'issues' are dicts with 'number', 'title', 'labels' (names) and 'body'."""
    files = {}
    for issue in sorted(issues, key=lambda item: item['number']):
        notes = [str(name) for name in issue['labels'] if name]
        if not any(name in DEPENDABLE_STATUSES for name in notes):
            notes.append('name only')
        for path in dict.fromkeys(runner_queue.get_ticket_paths(issue['body'])):
            files.setdefault(path, []).append('#{} ({}) {}'.format(issue['number'], ', '.join(notes), issue['title']))
    if not files:
        return 'No open ticket names a file.'
    return '\n'.join('`{}`: {}'.format(path, '; '.join(files[path])) for path in sorted(files))


def get_open_issues(project_dir):
    """The open issues of trusted authors, pull requests left out."""
    issues = []
    for line in gh_lib.gh_lines(['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&per_page=100',
                                 '--jq', '.[] | @json'], cwd=project_dir):
        issue = json.loads(line)
        if issue.get('pull_request') is not None or not trust.test_trusted_association(issue):
            continue
        issues.append({'number': issue['number'], 'title': issue['title'],
                       'labels': [label['name'] for label in issue.get('labels') or []],
                       'body': (issue.get('body') or '') if trust.test_trusted_text(issue) else ''})
    return issues


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Lists the files the open tickets name.')
    parser.add_argument('--project-dir', default='.')
    arguments = parser.parse_args(argv)
    try:
        print(format_named_files(get_open_issues(arguments.project_dir)))
    except (OSError, kit.KitError) as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
