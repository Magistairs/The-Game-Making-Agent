"""Module of the runner: files the issues that the designer, the improver and the security sweep
propose, and keeps those that a temporary GitHub error stopped.

A kept proposal is a JSON file of .tgma/state/proposals/ ('source', 'title', 'labels', 'body').
The main run tries each one again at every pass of its loop (invoke_kept_proposals_step), until
GitHub takes it or refuses it for good.
"""
import json
import os
import uuid

import kit
import ps_compat
import runner_native
import runner_queue
import runner_state
import runner_status


def _folder():
    return os.path.join(runner_state.STATE_DIR, 'proposals')


def _answer(error):
    """What gh answered, not the message of the error: it quotes the command, so the title."""
    result = getattr(error, 'result', None)
    return '{} {}'.format(result.err, result.out) if result else str(error)


def _one_line(error):
    return ' '.join(_answer(error).split())[:300]


def _title_key(title):
    return ' '.join(ps_compat.to_text(title).split()).lower()


def test_temporary_error(error):
    """True if a failed gh call can succeed later: a server or network error, a timeout or the
    rate limit."""
    answer = _answer(error)
    return runner_native.test_gh_transient_error(answer) or runner_native.test_gh_rate_limit(answer)


def _create(title, labels, body_file):
    return ps_compat.to_text(runner_native.invoke_gh(
        ['issue', 'create', '--title', title, '--label', labels, '--body-file', body_file]).out)


class Batch:
    """The proposals of one agent run. A failed one does not stop the others: finish() raises
    the first lasting error once all had their turn."""

    def __init__(self, source):
        self.source = source
        self.kept = 0
        self.error = None

    def create(self, title, labels, body_file):
        """The URL of the new issue, '' when the proposal is kept for a later pass, None when it
        is given up."""
        try:
            return _create(title, labels, body_file)
        except kit.KitError as error:
            if test_temporary_error(error):
                return self.keep(title, labels, body_file, error)
            self.fail("proposal '{}'".format(title), error)
            return None

    def keep(self, title, labels, body_file, error):
        name = '{}-{}.json'.format(kit.utc_now().strftime('%Y%m%d-%H%M%S-%f'), uuid.uuid4().hex[:8])
        os.makedirs(_folder(), exist_ok=True)
        kit.write_json_atomic(os.path.join(_folder(), name), {
            'source': self.source, 'title': title, 'labels': labels, 'body': kit.read_text(body_file)})
        self.kept += 1
        runner_status.write_log("Warning: {}: proposal '{}' kept, tried again at a later pass: {}".format(
            self.source, title, _one_line(error)))
        return ''

    def fail(self, what, error):
        self.error = self.error or error
        runner_status.write_log('Warning: {}: {} given up: {}'.format(self.source, what, _one_line(error)))

    def finish(self):
        if self.error:
            raise self.error


def _get_open_titles():
    """The key of each open issue's title -> how the log names it. Trusted authors only: a match
    drops the proposal."""
    return {_title_key(issue['title']): '#{}'.format(issue['number'])
            for issue in runner_queue.get_issues_with_authors(open_only=True, use_memory=False)
            if runner_queue.test_trusted_author(issue)}


def _retry(path, known, body_file):
    """Tries one kept proposal again. Its file goes once it is filed, found open or given up."""
    try:
        proposal = json.loads(ps_compat.read_all_text(path))
        source, title, labels, body = (proposal[name] for name in ('source', 'title', 'labels', 'body'))
    except (ValueError, KeyError, TypeError) as error:
        runner_status.write_log('Warning: kept proposal {} given up, its file cannot be read: {}'.format(
            os.path.basename(path), _one_line(error)))
        os.remove(path)
        return
    key = _title_key(title)
    if key in known:
        # The first call may have succeeded despite its error.
        runner_status.write_log("{}: kept proposal '{}' is already open as {}, not filed again.".format(source, title, known[key]))
        os.remove(path)
        return
    runner_status.write_utf8_file(body_file, body)
    try:
        known[key] = _create(title, labels, body_file)
        runner_status.write_log("{}: kept proposal '{}' filed: {}".format(source, title, known[key]))
    except kit.KitError as error:
        if test_temporary_error(error):
            runner_status.write_log("Warning: {}: proposal '{}' still kept: {}".format(source, title, _one_line(error)))
            return
        runner_status.write_log("Warning: {}: kept proposal '{}' given up: {}".format(source, title, _one_line(error)))
    os.remove(path)


def invoke_kept_proposals_step():
    """Files the kept proposals. The main run only, so that no two runs file the same one. Never
    raises."""
    body_file = os.path.join(runner_state.STATE_DIR, 'kept-proposal-body.md')
    try:
        if not os.path.isdir(_folder()):
            return
        names = sorted(name for name in os.listdir(_folder()) if name.endswith('.json') and not name.startswith('.'))
        if not names:
            return
        known = _get_open_titles()
        for name in names:
            _retry(os.path.join(_folder(), name), known, body_file)
    except Exception as error:
        runner_status.write_log('Warning: could not try the kept proposals again, they stay kept: {}'.format(_one_line(error)))
    finally:
        if os.path.exists(body_file):
            os.remove(body_file)
