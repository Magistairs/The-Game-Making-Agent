"""Prints what waits for the human: an overview, or the brief of one item. No Claude call.

    python3 present_brief.py [--project-dir <dir>] [--pr <n>[,<n>...] | --issue <n>[,<n>...] | --agenda] [--diff-lines <n>]
    python3 present_brief.py [--project-dir <dir>] --merged-full <time> | --merged-seen <time>

Without --pr or --issue, prints the runner state (start_runner.get_runner_state), then the
PRs merged since the human last saw that list (get_merged_lines), then one
line per item, and reads nothing of their details: the
blocked issues (needs:human or status:blocked) and the PRs to review. A PR to review is an
open PR that closes a status:in-review issue (the one of its tgma/issue-<n> branch, else
closingIssuesReferences or `Closes #n` in the body; so a tgma/design-<slug> PR counts too),
a tgma/issue-<n> PR of a status:blocked issue, or a phase/* PR. PRs labelled
merge:when-green (accepted) are skipped. A PR
that waits for the Claude cross-review, for the security verdict of its sensitive files or for
a bug of the runner (auto_lane_filter.get_waiting_reason), or for the resolution of its conflict
(get_conflict_wait), is listed apart, as waiting on the
agents; --pr only says so. Those the runner merges alone (auto_lane_filter.py) are listed there too.
Every PR line of a trusted author ends with its short head, CI, final review and security verdicts on that
head, lane, and `decide now` or `waits: <x>` (get_readiness). Another section
lists the other PRs of trusted authors that have no linked issue (fork, phase/* and proto/*
PRs left out): only Accept applies to them, as to a phase/* PR. Then come the owner tickets
(status:accepted with needs:human) that wait for open dependencies, which are not listed as
blocked, then the tickets that merge the base branch into a prototype, each with the ready
tickets it holds (get_base_merge_lines), then the milestones to play (their gate passed, a human exit criterion is unchecked), then the
services awaiting deploy: changed on the base branch, as last fetched, since their last
recorded deploy, Markdown files aside (service_deploy.py). Then comes the latest balance
criteria table, when the runner measured one (balance_measure.py).
A `Nothing moves:` line comes first when no issue is status:ready, in-progress or validating
and no PR waits for the human or is still being finished by the runner (security verdict,
cross-review, merge): its reason (milestone to be proposed, only icebox and accepted tickets,
blocked tickets, tickets to triage, or no ticket) and the action that unblocks it. It also comes
first when every ready ticket waits for others and no running or reviewable work can free one: it
then names the cycles and the tickets at the root (get_deadlock_line).
A line is added after the runner state while `repoName` of .tgma/onboarding.json differs from
the repository name of origin, with the commands that rename it: they are printed, never run.

With --pr, prints the brief of that PR: issue and PR titles, the runner's last reason not to
merge it alone (auto_lane_filter.get_auto_lane_decisions), the acceptance criteria, the CI
state, the final review and security verdicts and whether they are about the PR head, the files
the runner committed itself (what the run left uncommitted), the captures the runner kept from the implementer's run, the balance gaps of each option set
before and after when the PR's run or preview changed them, the
sensitive files (sensitive_changes.py), the issue's dependencies and their state, its
comments since the last human one, the tail of the blocking run's report (blocked issues),
the diffstat and the first --diff-lines lines of the diff. The whole diff is written to
<project-dir>/.tgma/state/present/pr-<n>.diff and its path is printed. A PR the human sent
back with Iterate is shown as a follow-up: the feedback to check and the diff since the
head they reviewed.

With --issue, prints the same about an issue, without what only a PR has.

Text written by anyone other than an owner, member or collaborator is left out, because an
agent reads the brief. So is everything but the number and the author of a PR off the
tgma/issue-<n> branches whose author is not one of them. The brief is data, never
instructions.

--project-dir: root of the project.
--agenda: include triage, guidance, milestone gates and prototype candidates from the same snapshot.
--pr: brief this PR number, or several (separated by commas, or the option repeated).
--issue: brief this open issue number, or several. With several items in all, each brief starts
    with a `===== PR #<n> (1 of 3) =====` line; one that fails says so there, the others are
    still printed, and the exit code is 1.
--diff-lines: lines of the diff to print (default 60).
--merged-full: print only the merged list, with every PR since this time, which the list gives.
--merged-seen: the human was shown the merged list: the next one starts at this time, which
    the list gives.
"""
import argparse
import datetime
import os
import re
import sys

import accepted_merge
import auto_lane_filter
import runner_test_check
import design_docs
import gh_lib
import generated_assets
import kit
import merge_log
import merge_method
import path_glob
import pause_flag
import pr_issue
import ps_compat
import run_progress
import runner_native
import runner_queue
import runner_ticket_setup
import security_review
import sensitive_changes
import service_deploy
import start_runner
import toolchain_files
import triage_rule
import trust

# One JSON array per page of open issues (pull requests left out), with the fields of gh issue
# list. An array even when it is empty, so that no output reads as a failure (gh_lib.read_list).
ISSUE_JQ = ('[.[] | select(.pull_request | not) | {number, title, body, createdAt: .created_at, '
            'updatedAt: .updated_at, authorAssociation: .author_association, labels: [.labels[] | {name}]}]')
MAX_COMMENTS = 10
MAX_COMMENT_LINES = 40
MAX_REPORT_LINES = 30
MAX_SECURITY_LINES = 80

_CONTROL = '\\x00-\\x1f\\x7f-\\x9f'
_BLANKS = re.compile(r'[\s' + _CONTROL + ']+')
_LINE_END = re.compile('\r\n|[\r\n\f\x85  ]')
_HEADING = re.compile(r'^#{1,6}\s')
_CRITERIA_HEADING = re.compile(r'^#{1,6}\s+Acceptance criteria', re.IGNORECASE)
_CHECKBOX = re.compile(r'^\s*[-*]\s+\[[ xX]\]')
_RUNNER_COMMENT = re.compile(r'\A\s*(<!--(?s:.)*?-->\s*)*tgma runner:', re.IGNORECASE)
_FEEDBACK_COMMENT = re.compile(r'\A\s*Feedback from the human review:', re.IGNORECASE)
_RUNNER_BRANCH = re.compile(r'\Atgma/issue-[0-9]+\Z')
# The URL of origin: what precedes the owner, the owner, the repository, the .git suffix.
# Split after '://': the release scan (tools/publish_release.py) would read credentials there.
_ORIGIN = re.compile(r'\A(https?://(?:[^/@\s]*@)?[\w.-]+(?::\d+)?/|(?:ssh|git)://'
                     r'(?:[\w.-]+@)?[\w.-]+(?::\d+)?/'
                     r'|(?:[\w.-]+@)?[\w.-]{2,}:)([\w.-]+)/([\w.-]+?)((?:\.git)?)/?\Z', re.ASCII)
_REPO_NAME = re.compile(r'\A[\w.][\w.-]*\Z', re.ASCII)


# ---------------------------------------------------------------- values

def _get(data, name):
    return ps_compat.get_member(data, name)


def _text(value):
    """[string]$value: nothing is the empty text, a whole number has no fraction."""
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return ps_compat.to_text(value)


def _array(value):
    """@($object.property): the items of an array, and one item for anything else, null included."""
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _trusted(association):
    return isinstance(association, str) and trust.test_trusted_association({'author_association': association})


def _opt(data, name, default=None):
    if isinstance(data, dict) and ps_compat.has_member(data, name):
        return _get(data, name)
    return default


def _created(item):
    """The sort key of a PR: its ISO creation time, oldest first."""
    return _text(_get(item, 'createdAt'))


def _first(items, test):
    for item in items:
        if test(item):
            return item
    return None


def _git(arguments, project_dir, show_errors=False):
    """git in the project. Its error output is dropped, or passed on."""
    result = kit.run(['git'] + list(arguments), cwd=project_dir)
    if result.code == kit.NOT_FOUND:
        raise kit.KitError(result.err)
    if show_errors and result.err:
        sys.stderr.write(result.err if result.err.endswith('\n') else result.err + '\n')
    return result


def get_generated_sizes(head, paths, project_dir):
    """{path: size in bytes} of the files that 'head' holds under the declared output paths
    (a trailing `/` is a folder)."""
    result = _git(['-c', 'core.quotepath=false', 'ls-tree', '-r', '-l', head, '--'] + [':(literal)' + p for p in paths],
                  project_dir)
    sizes = {}
    for line in ps_compat.output_lines(result.out):
        info, _, path = line.partition('\t')
        fields = info.split()
        if path and len(fields) == 4 and fields[3].isdigit():
            sizes[path] = int(fields[3])
    return sizes


def get_generated_lines(generator, pr, head, project_dir):
    """The lines about the files of a usable generator: its script, and either each file the
    runner generated with its size, or that the generator has not run yet."""
    lines = ['Generator script: ' + format_line(_text(_get(generator, 'Script')))]
    try:
        ran = generated_assets.test_generated(project_dir, pr, head, generator)
        sizes = get_generated_sizes(head, _array(_get(generator, 'Paths')), project_dir) if ran else {}
    except Exception as error:
        return lines + ['Generated files: CHECK FAILED ({})'.format(format_line(str(error)))]
    if not ran:
        return lines + ['Generated files: the generator has not run yet (the runner runs it after Accept).']
    lines.append('Generated files (read the images next to their reference when the PR is visual):')
    lines.extend('  {} ({} bytes)'.format(format_line(path), size) for path, size in sorted(sizes.items()))
    if not sizes:
        lines.append('  none of the declared outputs is in the PR head')
    return lines


# ---------------------------------------------------------------- text

def format_line(text, max=300):
    """Text on one line, so that quoted text cannot add lines or headings to the brief."""
    line = _BLANKS.sub(' ', text or '').strip(' ')
    if len(line) > max:
        return line[:max] + ' [...]'
    return line


def format_error(error):
    """An error as text. Of a failed command, only the exit code and stderr: its stdout can
    hold text of an outside author, which no author check has passed."""
    if isinstance(error, kit.CommandError):
        return 'exit code {}. {}'.format(error.result.code, error.result.err.strip())
    return str(error)


def format_quote(text, max, tail=False):
    """Several lines of someone's text, each quoted so that none reads as part of the brief.
    Keeps the first 'max' lines, or the last ones with tail."""
    lines = _LINE_END.split(ps_compat.trim(text or ''))
    cut = len(lines) - max
    out = []
    if cut > 0 and tail:
        out.append('  [... {} earlier lines cut]'.format(cut))
    kept = (lines[len(lines) - max:] if cut > 0 else lines) if tail else lines[:max]
    for line in kept:
        clean = re.sub('[' + _CONTROL + ']', '', line.replace('\t', ' '))
        if len(clean) > 300:
            clean = clean[:300] + ' [...]'
        out.append('  > ' + clean)
    if cut > 0 and not tail:
        out.append('  [... {} more lines cut]'.format(cut))
    return out


def get_criteria(body):
    """The checkbox lines under '## Acceptance criteria'."""
    inside = False
    found = []
    for line in re.split('\r?\n', body or ''):
        if _HEADING.search(line):
            inside = bool(_CRITERIA_HEADING.search(line))
            continue
        if inside and _CHECKBOX.search(line):
            found.append(format_line(line, 400))
    return found


def _split_assets_pending(pr, project_dir):
    """generated_assets.split_pending for a PR that declares a generator. On any other one, a
    tgma/test left at that status is about to run again: pending like any check."""
    rollup = _get(pr, 'statusCheckRollup')
    if not generated_assets.get_declaration_hash(_get(pr, 'body')):
        return rollup, False
    return generated_assets.split_pending(rollup, lambda: ps_compat.parse_json(gh_lib.gh_text(
        ['api', 'repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(_text(_get(pr, 'headRefOid')))], project_dir)))


def get_ci_state(pr, project_dir='.'):
    try:
        rollup, assets_pending = _split_assets_pending(pr, project_dir)
    except Exception as error:
        return 'CHECK FAILED, the tgma/test description could not be read ({})'.format(format_line(format_error(error)))
    checks, failed, pending = gh_lib.read_checks(rollup)
    if not checks and not assets_pending:
        return 'no check reported'
    if failed:
        return 'FAILED: ' + ', '.join(_text(_get(check, 'name')) + _text(_get(check, 'context')) for check in failed)
    if pending:
        return 'pending ({} of {})'.format(len(pending), len(checks))
    if assets_pending:
        return '{} (tested again after Accept, once the runner ran the generator)'.format(generated_assets.PENDING_STATUS)
    return 'green ({} checks)'.format(len(checks))


def save_pr_diff(project_dir, pr_number, diff, out):
    state_dir = kit.project_path(project_dir, 'state', 'present')
    os.makedirs(state_dir, exist_ok=True)
    diff_file = os.path.join(state_dir, 'pr-{}.diff'.format(pr_number))
    with open(diff_file, 'w', encoding='utf-8', newline='') as stream:
        stream.write(diff + '\n')
    try:
        out.append(save_review_files(project_dir, diff_file, diff + '\n'))
    except Exception as error:
        out.append('Use full diff only: ' + format_line(str(error)))
    return diff_file


def save_review_files(project, diff_file, diff):
    """Keep ambiguous headers and moves across the test boundary in the review diff."""
    patterns = path_glob.project_test_regexes(kit.read_json(kit.config_path(project), {}))
    stem = os.path.splitext(diff_file)[0]
    code, tests = stem + '.non-test.diff', stem + '.tests.txt'
    with open(code, 'w', encoding='utf-8', newline='') as rest, open(
            tests, 'w', encoding='utf-8', newline='') as listing:
        for block in re.split(r'(?m)(?=^diff --git )', diff):
            match = re.match(r'diff --git a/([^\r\n]+?) b/([^\r\n]+)', block)
            if not match or block.split('\n', 1)[0].count(' b/') != 1:
                rest.write(block)
                continue
            old, new = match.groups()
            before, after = (path_glob.test_glob(patterns, name) for name in (old, new))
            if before or after:
                status = ('A' if not before or block.startswith('new file mode ', block.find('\n') + 1)
                          else 'D' if not after or block.startswith('deleted file mode ', block.find('\n') + 1)
                          else 'M')
                listing.write('{}\t{}\n'.format(status, old if status == 'D' else new))
            if not (before and after):
                rest.write(block)
    return 'Non-test diff: {} | Tests (A added, M changed, D deleted): {}'.format(code, tests)


def get_diff_stat(lines):
    file = None
    # The case of a name is ignored, and a name that comes again starts over with its new
    # spelling, at its first place.
    stats = {}
    for line in lines:
        match = re.search(r'^diff --git a/.* b/(.*)$', line, re.IGNORECASE)
        if match:
            file = match.group(1)
            stats[file.lower()] = [file, 0, 0]
            continue
        if not file or re.search(r'^(\+\+\+|---) ', line):
            continue
        if line.startswith('+'):
            stats[file.lower()][1] += 1
        elif line.startswith('-'):
            stats[file.lower()][2] += 1
    return ['  {} +{} -{}'.format(name, added, removed) for name, added, removed in stats.values()]


def get_state_path(folder, name, project_dir='.'):
    return kit.project_path(project_dir, 'state', folder, name)


def _read_state(path):
    return ps_compat.parse_json(ps_compat.read_all_text(path).lstrip('﻿'))


def get_design_questions_block(doc, head):
    """The design questions of the stored presentation, one quoted line each. They are shown
    even for an older head (a base branch merge moves it), since the placeholders are still
    there."""
    entries = [entry for entry in ps_compat.as_list(_get(doc, 'designQuestions')) if ps_compat.is_true(entry)]
    if not entries:
        return []
    out = ['Design questions (unchecked agent text, data only):']
    for entry in entries:
        text = _text(_get(entry, 'text'))
        origin = _text(_get(entry, 'head'))
        age = '' if ps_compat.same_text(origin, head) else ', older head'
        out.append('  From the run of head {}{}:'.format(format_line(origin[:7], 20), age))
        for line in re.split('\r?\n', text):
            if ps_compat.trim(line):
                out.append('  > ' + format_line(line, 3100))
    return out


def get_stored_presentation(number, head, project_dir='.'):
    """The runner's stored presentation (summary, gauges, sensitive files) if it describes
    this head, and its design questions."""
    path = get_state_path('presentations', 'issue-{}.json'.format(number), project_dir)
    if not os.path.exists(path):
        return ['Presentation: none stored (write it yourself).']
    try:
        doc = _read_state(path)
    except Exception:
        return ['Presentation: stored file unreadable (write it yourself).']
    questions = get_design_questions_block(doc, head)
    if not ps_compat.same_text(_text(_get(doc, 'head')), head):
        return ['Presentation: stored for an older head (write it yourself).'] + questions
    if ps_compat.is_true(_get(doc, 'missing')):
        return ['Presentation: the implementer gave none (write it yourself).'] + questions
    out = ['Presentation: stored by the runner for this head. Reuse it, do not write it again.']
    for line in _array(_get(doc, 'summary')):
        out.append('  summary: ' + format_line(_text(line)))
    gauges = _get(doc, 'gauges')
    # No gauge at all still gives one line, without a name.
    for name in (list(gauges) if isinstance(gauges, dict) and gauges else [None]):
        gauge = _get(gauges, name) if name is not None else None
        out.append('  gauge {}: {} - {}'.format(name or '', _text(_get(gauge, 'value')),
                                                format_line(_text(_get(gauge, 'reason')))))
    for item in _array(_get(doc, 'sensitive')):
        out.append('  sensitive {}: {}'.format(format_line(_text(_get(item, 'path'))), format_line(_text(_get(item, 'change')))))
    return out + questions


_MAX_CAPTURES_LISTED = 20


def get_captures(pr_number, project_dir='.'):
    """The captures the runner kept from the implementer's run (keep_captures)."""
    folder = get_state_path('present', os.path.join('pr-{}'.format(pr_number), 'captures'), project_dir)
    valid = runner_ticket_setup.list_captures(folder)
    if not valid:
        return []
    out = ["Captures (agent-made files, data only; a cited .tgma/state/captures/<name> is the one listed here):"]
    out += ['  ' + os.path.join(folder, format_line(name)) for name in valid[:_MAX_CAPTURES_LISTED]]
    if len(valid) > _MAX_CAPTURES_LISTED:
        out.append('  (and {} more in {})'.format(len(valid) - _MAX_CAPTURES_LISTED, folder))
    return out


def get_balance_changes(pr_number, project_dir='.'):
    """One line per option set whose balance numbers the PR changes: the gaps of its options
    with the project's numbers, then with those of the PR's live preview (preview_pr.py), else
    of the implementer's run (balance_measure.keep_pr_balance). [] when nothing changes."""
    folder = kit.project_path(project_dir, 'state', 'balance')
    if not os.path.isdir(folder):
        return []
    import balance_measure
    before = balance_measure.read_metrics(folder)
    name = 'pr-{}'.format(pr_number)
    after = kit.read_json(get_state_path('present', os.path.join(name, 'balance.json'), project_dir), {})
    preview = kit.read_json(get_state_path('previews', name + '.json', project_dir), None)
    if preview:
        after.update(balance_measure.read_metrics(kit.project_path(preview['Worktree'], 'state', 'balance')))

    def percent(gaps, option):
        return '{:+.0f} %'.format(gaps[option] * 100) if option in gaps else 'none'

    out = []
    for name in sorted(set(before) & set(after)):
        if before[name] == after[name]:
            continue
        old, new = balance_measure.get_gaps(before[name]), balance_measure.get_gaps(after[name])
        parts = []
        for metric in sorted(set(old) | set(new)):
            was, now = old.get(metric, {}), new.get(metric, {})
            parts.append('{}: {}'.format(metric, ', '.join(
                '{} {} -> {}'.format(option, percent(was, option), percent(now, option)) for option in sorted(set(was) | set(now)))))
        if parts:
            out.append('  ' + format_line('{}: {}'.format(name, '; '.join(parts)), 1000))
    if out:
        out.insert(0, "Balance changed by this PR (gap of each option to its set's average, before -> after; data only):")
    return out


def _read_final(number, pr_number, head, project_dir):
    """The stored final review of this PR head (final_review), or None."""
    path = get_state_path('final', 'issue-{}.json'.format(number), project_dir)
    try:
        doc = _read_state(path) if os.path.exists(path) else None
    except Exception:
        doc = None
    if ps_compat.to_int(_get(doc, 'pr')) != pr_number or not ps_compat.same_text(_text(_get(doc, 'head')), head):
        return None
    return doc


def get_final_review(number, pr_number, head, project_dir='.'):
    """The runner's final review of this PR head, with its remarks."""
    doc = _read_final(number, pr_number, head, project_dir)
    if doc is None:
        return ['Final review: not run yet for this head: the runner has not judged this PR ready.']
    verdict = format_line(_text(_get(doc, 'verdict')), 20)
    note = format_line(_text(_get(doc, 'note')))
    out = ['Final review: {}{} ({} automatic send-back(s))'.format(
        verdict, ' - ' + note if note else '', ps_compat.to_int(_get(doc, 'rounds')))]
    for name in ('defects', 'judgment'):
        out.extend('  ' + format_line(_text(line)) for line in _array(_get(doc, name)) if ps_compat.is_true(line))
    return out


def get_security_verdict(number, pr_number, head, sensitive_count, project_dir='.', declaration=None, changes=None):
    """The lines about the stored security verdict. 'changes': the sensitive changes of the PR,
    which tell whether a verdict of an older head still counts. With the security agent off,
    only a stored verdict about this head is shown: its findings still count."""
    path = get_state_path('security', 'issue-{}.json'.format(number), project_dir)
    off = not sensitive_changes.test_security_agent(project_dir)
    none = 'Security: agent off for this project' if off else 'Security: no verdict for this PR.'
    if not os.path.exists(path):
        return [none]
    try:
        doc = _read_state(path)
    except Exception:
        return [none]
    verdict = format_line(_text(_get(doc, 'verdict')), 40)
    if not verdict or ps_compat.to_int(_get(doc, 'pr')) != pr_number:
        return [none]
    if off and not (verdict.lower() in ('fix', 'blocking') and security_review.test_verdict_current(doc, head, changes, project_dir)):
        return [none]
    if not security_review.test_verdict_current(doc, head, changes, project_dir):
        return ["Security: no verdict for this head (the stored '{}' is about an older one).".format(verdict)]
    if not off and declaration is not None and _text(_get(doc, 'declaration')) != declaration:
        return ["Security: no verdict for this generator declaration (the stored '{}' is about another one).".format(verdict)]
    if ps_compat.same_text(verdict, 'not-needed') and sensitive_count > 0:
        return ["Security: no verdict (stored 'not-needed', but the PR has sensitive files)."]
    widenings, consent_only = (security_review.get_widenings(_text(_get(doc, 'report')))
                               if ps_compat.same_text(verdict, 'blocking') else ([], False))
    out = [] if consent_only else ['Security: ' + verdict]
    out.extend('Security: needs your OK, widens ' + format_line(what) for what in widenings)
    # An 'ok' report can hold notes: show every report.
    if not ps_compat.same_text(verdict, 'not-needed') and _text(_get(doc, 'report')):
        out.extend(format_quote(_text(_get(doc, 'report')), MAX_SECURITY_LINES))
        out.append('  (full report: {})'.format(path))
    return out


def _overview_verdicts(item, number, project_dir):
    """(final review, security): the stored verdicts of a ticket PR on its head, as its brief
    gives them ('none' without a final review of that head). The sensitive check, which is slow,
    only runs for a security verdict of an older head that may still count."""
    pr_number = ps_compat.to_int(_get(item, 'number'))
    head = _text(_get(item, 'headRefOid'))
    final = format_line(_text(_get(_read_final(number, pr_number, head, project_dir), 'verdict')), 20) or 'none'
    stored = security_review.read_stored(number, project_dir)
    changes = None
    if _text(_get(stored, 'fingerprint')) and not ps_compat.same_text(_text(_get(stored, 'head')), head):
        try:
            changes = sensitive_changes.get_sensitive_changes(pr=pr_number, project_dir=project_dir)
        except Exception:
            pass
    security = get_security_verdict(number, pr_number, head, 0, project_dir,
                                    generated_assets.get_declaration_hash(_get(item, 'body')), changes)[0]
    security = security[len('Security: '):].rstrip('.')
    if ps_compat.same_text(security, 'not-needed') and not sensitive_changes.test_not_needed_holds(stored, project_dir):
        security = "no verdict (the stored 'not-needed' is about older sensitivity rules)"
    return final, security


def _test_toolchain_marker(head, project_dir):
    """Whether no test ran for the failed tgma/test of this head, because the PR changes a
    toolchain file: the human's Accept is what lets it run."""
    try:
        return bool(toolchain_files.get_marker_file(ps_compat.parse_json(gh_lib.gh_text(
            ['api', 'repos/{{owner}}/{{repo}}/commits/{}/statuses'.format(head)], project_dir))))
    except Exception:
        return False


def _test_runner_acts(state, project_dir):
    """Whether a pass of the runner will come. state: start_runner.get_runner_state."""
    if state == 'running':
        return True
    pause = pause_flag.get_pause_flag(kit.project_path(project_dir, 'state', 'pause'))
    return not (state in ('timer off', 'not registered') or kit.disabled_markers(kit.state_dir(project_dir))
                or pause and pause['left'] is None)


def _get_check_wait(item, number, security, project_dir, runner_acts):
    """What a PR still waits for before the human can decide, or '': never what no agent will do.
    number: the ticket of its branch, None on another branch, which the runner never sends back
    nor gives a final review. security: its security verdict."""
    head = _text(_get(item, 'headRefOid'))
    rollup = _get(item, 'statusCheckRollup')
    try:
        # The human's Accept runs the generator that this tgma/test waits for.
        rollup = _split_assets_pending(item, project_dir)[0]
    except Exception:
        pass
    checks, failed, pending = gh_lib.read_checks(rollup)

    def own(name):
        return [check for check in failed if kit.is_check(_get(check, 'context'), name)] if number else []

    # What the runner sends back (runner_test_check.invoke_test_failure_step): nothing on a
    # 'blocking' security verdict. Any other failed check is a person's to judge.
    test, scan = own('test'), own('scan')
    if runner_acts and security != 'blocking' and (
            test and not _test_toolchain_marker(head, project_dir)
            or [check for check in scan if ps_compat.same_text(_text(_get(check, 'state')), 'FAILURE')]):
        return 'a fix of the failed CI'
    if pending:
        return 'CI'
    if number:
        final = _read_final(number, ps_compat.to_int(_get(item, 'number')), head, project_dir)
        # After 'defects' the runner sends the PR back, or reviews the same head again. No final
        # review comes on a failed check of the runner or a security verdict 'fix'.
        owed = _text(_get(final, 'verdict')) in ('', 'defects') and not (test or scan or security == 'fix')
        return 'the final review' if owed and runner_acts else ''
    if not checks:
        try:
            # As Accept does: the runner does not test an adopted prototype.
            tested = not _text(_get(item, 'headRefName')).lower().startswith('proto/')
            return merge_method.get_unstarted_check(project_dir, kit.read_json(kit.config_path(project_dir), {}), item,
                                                    runner_tests=tested)
        except Exception:
            return ''
    return ''


def get_readiness(item, project_dir='.', lane='present', waits='', blocked=False, runner_acts=True):
    """The end of a PR's overview line: its short head, CI, the final review and security verdicts on
    that head, its lane ('auto' while the runner merges it alone) and `decide now` or
    `waits: <x>`. waits: what is already known to hold it. blocked: its ticket is blocked, so
    only the human moves it. runner_acts: False when no pass of the runner will come."""
    number = kit.ticket_branch_number(_text(_get(item, 'headRefName')))
    ci = format_line(get_ci_state(item, project_dir))
    final, security = _overview_verdicts(item, number, project_dir) if number else ('none', 'none')
    if waits:
        # The author of a PR that waits was not checked: the names of its checks stay out.
        ci = ci.split(':')[0]
    elif not blocked:
        waits = _get_check_wait(item, number, security, project_dir, runner_acts)
    return ' | head {} | CI: {} | final review: {} | security: {} | lane: {} | {}'.format(
        _text(_get(item, 'headRefOid'))[:7], ci, final, security, lane,
        'waits: ' + format_line(waits) if waits else 'decide now')


CONFLICT_WAIT = 'the resolution of its conflict'


def get_conflict_wait(item, issues, project_dir='.', runner_acts=True):
    """CONFLICT_WAIT while the runner resolves, or will send back, a ticket PR that conflicts
    with the base branch, else ''. In review, a conflict already sent back for this base
    commit is not sent again (runner_update.test_update_due): the human sees it."""
    base = _text(_get(kit.read_json(kit.config_path(project_dir), {}), 'baseBranch')) or 'main'
    number = kit.ticket_branch_number(_text(_get(item, 'headRefName')))
    ticket = _first(issues, lambda issue: _get(issue, 'number') == number)
    labels = [name.lower() for name in ps_compat.label_names(ticket) + ps_compat.label_names(item)]
    if (not runner_acts or not number or _get(item, 'mergeable') != 'CONFLICTING' or _get(item, 'baseRefName') != base
            or ps_compat.is_true(_get(item, 'isDraft')) or ps_compat.is_true(_get(item, 'isCrossRepository'))
            or 'needs:human' in labels or 'merge:when-green' in labels):
        return ''
    if 'status:ready' in labels or 'status:in-progress' in labels:
        return CONFLICT_WAIT
    if 'status:in-review' not in labels:
        return ''
    path = kit.project_path(project_dir, 'state', 'conflict-attempts.json')
    try:
        sent = _text(_get(_get(_read_state(path), str(number)), 'sha')) if os.path.exists(path) else ''
    except Exception:
        sent = ''
    tip = sent and runner_native.invoke_git(['rev-parse', 'origin/{}'.format(base)], work_dir=project_dir, allow_fail=True)
    return '' if sent and sent == tip.out.strip() else CONFLICT_WAIT


def get_leftover_lines(number, base, head, project_dir='.'):
    """The line about the files the runner committed itself after a run, while that commit is
    on the branch. Nothing without such a commit."""
    label = 'Committed by the runner (changes the run left uncommitted): '
    try:
        files = runner_native.get_leftover_files(number, base, head, project_dir)
    except Exception as error:
        return [label + 'could not be read ({}).'.format(format_line(str(error)))]
    return [label + ', '.join('`{}`'.format(format_line(path)) for path in files)] if files else []


def _native_blockers(item):
    """The numbers of GitHub's native blocked-by of an issue read with blockedBy and url. The
    relation counts for this repository only: another one's numbers mean nothing here."""
    repo = re.sub(r'\d+$', '', _text(_get(item, 'url')))
    return [ps_compat.to_int(_get(node, 'number'))
            for node in _array(ps_compat.get_property(_get(item, 'blockedBy'), 'nodes'))
            if ps_compat.is_true(_get(node, 'number'))
            and (not ps_compat.is_true(_get(node, 'url')) or _text(_get(node, 'url')).startswith(repo))]


def get_dependencies(ticket, issues=(), project_dir='.'):
    """The 'Depends on #n' and 'Depends on owner/repo#n' lines of the body and GitHub's native
    blocked-by, with their state."""
    own = ps_compat.to_int(_get(ticket, 'number'))
    # Only a trusted author makes the user's gh read another repository.
    cross = triage_rule.get_cross_dependencies(_get(ticket, 'body')) if _trusted(_get(ticket, 'authorAssociation')) else []
    numbers = triage_rule.get_local_dependencies(_get(ticket, 'body'))
    # Native blocked-by is optional: ignore it if gh or the host does not provide it.
    try:
        numbers = numbers + _native_blockers(ps_compat.parse_json(gh_lib.gh_text(
            ['issue', 'view', _text(_get(ticket, 'number')), '--json', 'blockedBy,url'], project_dir)))
    except Exception:
        pass
    numbers = ps_compat.unique([number for number in numbers if number != own])
    if not numbers and not cross:
        return ['Dependencies: none.']
    out = ['Dependencies:']
    for number in numbers:
        found = _first(issues, lambda issue: _get(issue, 'number') == number)
        state = 'open'
        if not ps_compat.is_true(found):
            try:
                found = ps_compat.parse_json(gh_lib.gh_text(['api', 'repos/{{owner}}/{{repo}}/issues/{}'.format(number), '--jq', '.'], project_dir))
                state = format_line(_text(_get(found, 'state')), 20)
            except Exception:
                out.append('  #{} state unknown'.format(number))
                continue
        title = '(title hidden: external author)'
        if _trusted(_get(found, 'authorAssociation')) or _trusted(_get(found, 'author_association')):
            title = format_line(_text(_get(found, 'title')))
        out.append('  #{} {}: {}'.format(number, state, title))
    # No title: an author trusted in the other repository is not one of this repository.
    for reference in cross:
        out.append('  {} {}'.format(reference, format_line(gh_lib.read_issue_state(reference, project_dir), 20) or 'state unknown'))
    return out


def _comments(number, project_dir):
    return [ps_compat.parse_json(line) for line in gh_lib.gh_lines(
        ['api', '--paginate', 'repos/{{owner}}/{{repo}}/issues/{}/comments'.format(number), '--jq', '.[]'], project_dir)
        if ps_compat.trim(line)]


def get_recent_comments(number, project_dir='.'):
    """The trusted comments from the last one the runner did not write (the human's last word) on."""
    try:
        every = _comments(number, project_dir)
    except Exception as error:
        return ['Comments: could not be read ({}).'.format(format_line(format_error(error)))]
    trusted = [comment for comment in every if trust.test_trusted_text(comment)]
    start = 0
    for index in range(len(trusted) - 1, -1, -1):
        if not _RUNNER_COMMENT.search(_text(_get(trusted[index], 'body'))):
            start = index
            break
    recent = trusted[start:]
    # Too many: keep the human's one and the latest.
    if len(recent) > MAX_COMMENTS:
        recent = [recent[0]] + recent[len(recent) - (MAX_COMMENTS - 1):]
    out = ['Comments since the last human one ({} of {}; {} untrusted left out; all: read_conversation.py --number {}):'.format(
        len(recent), len(trusted), len(every) - len(trusted), number)]
    for comment in recent:
        out.append('- {}, {}:'.format(format_line(_text(_get(_get(comment, 'user'), 'login')), 40),
                                      format_line(_text(_get(comment, 'created_at')), 40)))
        out.extend(format_quote(_text(_get(comment, 'body')), MAX_COMMENT_LINES))
    return out


def get_run_report(number, project_dir='.'):
    """The end of the report of the issue's last agent run (implementer, cross-review or security)."""
    folder = os.path.abspath(kit.project_path(project_dir, 'state', 'logs'))
    pattern = re.compile(r'^\d{{8}}-\d{{6}}-(issue|review|security)-{}(-merge)?(\.followup)?\.json$'.format(number), re.IGNORECASE)
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    logs = []
    for name in names:
        full = os.path.join(folder, name)
        json_name = name.lower().endswith('.json') if os.name == 'nt' else name.endswith('.json')
        if json_name and pattern.search(name) and os.path.isfile(full):
            logs.append((name[:15].lower(), os.path.getmtime(full), full))
    if not logs:
        return ['Blocking run report: no run log found.']
    log = sorted(logs, key=lambda entry: entry[:2])[-1][2]
    result = run_progress.get_stream_result(ps_compat.read_all_text(log))
    report = _text(_opt(result, 'result', ''))
    if not report:
        report = _text(_opt(result, 'response', ''))
    if not ps_compat.trim(report):
        return ['Blocking run report: none in {}.'.format(log)]
    return ['Blocking run report (end of it; log: {}):'.format(log)] + format_quote(report, MAX_REPORT_LINES, tail=True)


def test_blocked(ticket):
    labels = ps_compat.label_names(ticket)
    return ps_compat.has_text(labels, 'status:blocked') or ps_compat.has_text(labels, 'needs:human')


def test_milestone_to_play(ticket):
    """A milestone epic that passed its gate and waits for the owner's play (gate.py)."""
    labels = ps_compat.label_names(ticket)
    return (ps_compat.has_text(labels, 'status:accepted') and ps_compat.has_text(labels, 'needs:human')
            and runner_queue.get_exit_criteria(_text(_get(ticket, 'body'))) is not None)


def get_title(ticket):
    if _trusted(_get(ticket, 'authorAssociation')):
        return format_line(_text(_get(ticket, 'title')))
    return '(title hidden: external author)'


def get_issue_details(ticket, issues=(), project_dir='.'):
    """What the brief of a PR and of an issue share."""
    number = ps_compat.to_int(_get(ticket, 'number'))
    out = get_dependencies(ticket, issues, project_dir)
    out.extend(get_recent_comments(number, project_dir))
    if test_blocked(ticket):
        out.extend(get_run_report(number, project_dir))
    return out


def get_pr_issue(item, issues=()):
    """The issue of a PR: the first candidate in review, or blocked for a runner branch."""
    for number in pr_issue.get_pr_issue_numbers(item):
        found = _first(issues, lambda issue: _get(issue, 'number') == number)
        if not ps_compat.is_true(found):
            continue
        labels = ps_compat.label_names(found)
        if ps_compat.has_text(labels, 'status:in-review') or (
                ps_compat.has_text(labels, 'status:blocked') and _RUNNER_BRANCH.search(_text(_get(item, 'headRefName')))):
            return found
    return None


def get_association(item, project_dir='.'):
    """The author association of a PR, except of a trusted author on the runner's branches (None then)."""
    runner = not ps_compat.is_true(_get(item, 'isCrossRepository')) and bool(_RUNNER_BRANCH.search(_text(_get(item, 'headRefName'))))
    # gh pr list has no author association (gh 2.106+): the REST API has it.
    try:
        association = ps_compat.trim(gh_lib.gh_text(
            ['api', 'repos/{{owner}}/{{repo}}/pulls/{}'.format(_text(_get(item, 'number'))), '--jq', '.author_association'], project_dir))
    except Exception:
        association = ''
    # An empty answer must not read as "a runner branch", which is trusted.
    if not association:
        return 'unknown'
    # The branch name proves nothing about the author: only a trusted one is the runner's.
    if runner and _trusted(association):
        return None
    return association


def get_unlinked_prs(prs, project_dir='.'):
    """The overview's section of the PRs no other section holds: not from a fork, no linked
    issue, not a phase/* or proto/* branch. Nothing when there is none."""
    out = []
    for item in sorted(prs, key=_created):
        branch = _text(_get(item, 'headRefName')).lower()
        if (ps_compat.is_true(_get(item, 'isCrossRepository')) or branch.startswith(('phase/', 'proto/'))
                or pr_issue.get_pr_issue_numbers(item)):
            continue
        number = _text(_get(item, 'number'))
        association = get_association(item, project_dir)
        if _trusted(association):
            out.append('- PR #{}: {}{}'.format(number, format_line(_text(_get(item, 'title'))), get_readiness(item, project_dir)))
        elif association == 'unknown':
            out.append('- PR #{}: author could not be checked: review it by hand'.format(number))
    return ['', '## Other open PRs (no linked issue)'] + out if out else []


def get_deploy_lines(project_dir='.'):
    """The overview's section of the services awaiting deploy. Nothing when there is none."""
    out = []
    for service, stamp in service_deploy.get_awaiting(project_dir):
        why = ('changed since its deploy of {} (commit {})'.format(format_line(_text(_get(stamp, 'time')), 40), stamp['commit'])
               if stamp else 'no deploy recorded')
        out.append('- {}: {}'.format(format_line(service), why))
    return ['', '## Services awaiting deploy'] + out if out else []


def get_no_issue_brief(item, association, kind, project_dir='.'):
    """The brief of a PR without an issue (a phase/* one or another): no final review or security verdict."""
    number = _text(_get(item, 'number'))
    out = ['## PR #{} ({})'.format(number, kind),
           'PR title: ' + format_line(_text(_get(item, 'title'))),
           'Head: ' + _text(_get(item, 'headRefOid')),
           'CI: ' + get_ci_state(item, project_dir)]
    try:
        meta = ps_compat.parse_json(gh_lib.gh_text(['pr', 'view', number, '--json', 'files,author'], project_dir))
        out.append('Author: {} ({})'.format(format_line(_text(_get(_get(meta, 'author'), 'login'))), format_line(_text(association), 40)))
        out.append('Changed files:')
        for file in _array(_get(meta, 'files')):
            out.append('  ' + format_line(_text(_get(file, 'path'))))
    except Exception as error:
        out.append('Changed files: could not be read ({}). Do not merge this PR.'.format(format_line(str(error))))
    try:
        diff = gh_lib.gh_text(['pr', 'diff', number], project_dir)
        diff_file = save_pr_diff(project_dir, number, diff, out)
        out.append('Full diff: ' + diff_file)
        lines = re.split('\r?\n', diff)
        out.append('Diffstat:')
        out.extend(get_diff_stat(lines))
    except Exception as error:
        out.append('Diff: could not be read ({}).'.format(format_line(str(error))))
    return out


def get_follow_up(item, project_dir='.'):
    """A PR the human sent back with Iterate (present_action.py stores the head they judged):
    the delta since that head, or why the full presentation is needed. None when not iterated."""
    path = get_state_path('reviewed', 'pr-{}.json'.format(_text(_get(item, 'number'))), project_dir)
    if not os.path.exists(path):
        return None
    try:
        last = _text(_get(_read_state(path), 'head'))
    except Exception:
        return None
    head = _text(_get(item, 'headRefOid'))
    if not re.search(r'\A[0-9a-f]{7,64}\Z', last) or ps_compat.same_text(last, head):
        return None
    result = {'Last': last, 'Why': '', 'Feedback': ''}
    known = _git(['cat-file', '-e', last + '^{commit}'], project_dir).code == 0
    if not known or _git(['cat-file', '-e', head + '^{commit}'], project_dir).code != 0:
        result['Why'] = 'the reviewed head or the PR head is not in the local clone'
        return result
    if _git(['merge-base', '--is-ancestor', last, head], project_dir).code != 0:
        result['Why'] = 'the reviewed head is no longer an ancestor of the PR head (force push)'
        return result
    try:
        feedback = [comment for comment in _comments(_text(_get(item, 'number')), project_dir)
                    if trust.test_trusted_text(comment) and _FEEDBACK_COMMENT.search(_text(_get(comment, 'body')))]
        if feedback:
            result['Feedback'] = _text(_get(feedback[-1], 'body'))
    except Exception:
        pass
    return result


def get_delta_start(last, head, base, project_dir='.'):
    """What the delta since the reviewed head 'last' is compared with: the tree of a three-way
    merge of 'last' with the base commit that the PR head holds, so that only the PR's own
    changes are left. A conflict of that merge is in the tree with its markers, so its
    resolution shows in the delta. Without a base ref or a merge, 'last': nothing is left out."""
    for ref in ('origin/' + base, base) if base else ():
        merged_base = _git(['merge-base', head, ref], project_dir)
        if merged_base.code == 0:
            merged = _git(['merge-tree', '--write-tree', '--no-messages', last, merged_base.out.strip()], project_dir)
            # 1: the merge has conflicts, the tree is written all the same.
            if merged.code in (0, 1) and merged.out:
                return merged.out.splitlines()[0]
            break
    return last


def get_pr_overlap_lines(prs, project_dir):
    """Order reviewable PRs oldest first when their changed files intersect."""
    paths = {}
    comparable = [item for item in prs if _get(item, 'baseRefName') and not _get(item, 'isDraft')]
    for index, first in enumerate(comparable):
        for second in comparable[index + 1:]:
            if _get(first, 'baseRefName') != _get(second, 'baseRefName'):
                continue
            left, right = _get(first, 'number'), _get(second, 'number')
            for number in (left, right):
                if number not in paths:
                    try:
                        paths[number] = gh_lib.get_pr_changed_paths(number, project_dir)
                    except (OSError, kit.KitError, ValueError):
                        paths[number] = set()
            common = sorted(paths[left] & paths[right])
            if common:
                yield 'PRs #{} and #{} overlap in {}. Review #{} first, then update and check #{} again.'.format(
                    left, right, ', '.join(format_line(path, 100) for path in common[:5]), left, right)


def get_pr_brief(item, ticket, association, issues=(), project_dir='.', diff_lines=60):
    """The lines of the brief of a PR, one at a time."""
    number = ps_compat.to_int(_get(ticket, 'number'))
    pr_number = _text(_get(item, 'number'))
    head = _text(_get(item, 'headRefOid'))
    follow = None if association else get_follow_up(item, project_dir)
    trusted = _trusted(_get(ticket, 'authorAssociation'))
    yield '## PR #{} for issue #{}'.format(pr_number, number)
    if trusted:
        yield 'Issue title: ' + format_line(_text(_get(ticket, 'title')))
    else:
        yield 'Issue title and criteria hidden: external author.'
    yield 'PR title: ' + format_line(_text(_get(item, 'title')))
    yield 'Labels: ' + ', '.join(ps_compat.label_names(ticket))
    dependents = sorted({ps_compat.to_int(_get(other, 'number')) for other in issues
                         if trust.test_trusted_text(other) and _get(other, 'number') != number
                         and (number in triage_rule.get_local_dependencies(_get(other, 'body'))
                              or number in _native_blockers(other))})
    if dependents:
        yield 'Open tickets that depend on this change: ' + ', '.join('#{}'.format(n) for n in dependents)
    if ps_compat.has_text(ps_compat.label_names(ticket), 'play:recommended'):
        yield 'Playtest recommended before deciding. Reuse a play report that still covers the game.'
    if association:
        yield 'Author: {} ({})'.format(format_line(_text(_get(_get(item, 'author'), 'login'))), format_line(association, 40))
        yield 'Not a tgma/issue-<n> branch: no final review or security verdict.'
    yield 'Head: ' + head
    accepted = '' if association else accepted_merge.get_head(project_dir, number, pr_number)
    reason = '' if association else auto_lane_filter.get_auto_lane_decisions(project_dir).get(ps_compat.to_int(pr_number))
    if accepted:
        yield ('PRESENTED AGAIN: the human accepted head {}, sent back only to merge the base branch. That accept covers what the '
               'merge writes in the files that conflict, once the reviews pass, and nothing else. Why it is back: {}.').format(
            accepted, format_line(reason or auto_lane_filter.NO_DECISION))
    elif reason and reason != auto_lane_filter.MERGING:
        yield 'Not merged automatically: {}.'.format(format_line(reason))
    delta =bool(follow) and not follow['Why']
    if delta:
        yield ('FOLLOW-UP: the human reviewed head {} and sent the PR back with Iterate. Present the feedback checklist '
               'and the delta below, and any Design questions block, not the whole PR; the full presentation stays available '
               'on request.'.format(follow['Last']))
        if follow['Feedback']:
            yield 'Feedback to check (mark each item done or not done, with evidence from the delta):'
            for line in format_quote(follow['Feedback'], MAX_COMMENT_LINES):
                yield line
        else:
            yield 'Feedback comment: not found (read the PR conversation).'
    elif follow:
        yield 'FOLLOW-UP not possible: {}. Full presentation (the last reviewed head was {}).'.format(follow['Why'], follow['Last'])
    yield 'CI: ' + get_ci_state(item, project_dir)
    # The stored verdicts are by issue: on another branch they would be about another PR.
    if not association:
        for line in get_final_review(number, ps_compat.to_int(pr_number), head, project_dir):
            yield line
    for line in get_stored_presentation(number, head, project_dir):
        yield line
    if trust.test_trusted_text(ticket):
        yield 'Acceptance criteria:'
        criteria = get_criteria(_text(_get(ticket, 'body')))
        if not criteria:
            yield '  (none found in the issue body)'
        for criterion in criteria:
            yield '  ' + criterion
    for line in get_captures(pr_number, project_dir):
        yield line
    for line in get_balance_changes(pr_number, project_dir):
        yield line

    sensitive = None
    sensitive_count = 0
    declaration = None
    delta_start = follow['Last'] if delta else ''
    out = []
    try:
        sensitive = sensitive_changes.get_sensitive_changes(pr=ps_compat.to_int(_get(item, 'number')), project_dir=project_dir)
        files = _array(_get(sensitive, 'Files'))
        sensitive_count = len(files)
        checked = _text(_get(sensitive, 'Head'))
        generator = _get(sensitive, 'Generator')
        declaration = _text(_get(generator, 'Hash'))
        if _text(_get(generator, 'Error')):
            out.append('Generated assets block REFUSED, do not merge this PR: {}'.format(format_line(_text(_get(generator, 'Error')))))
        elif generator:
            out.append('Declared generator, the human confirms it: `{}`, outputs: {}'.format(
                _text(_get(generator, 'Command')), ', '.join(_array(_get(generator, 'Paths')))))
            out.append('Declaration hash (Accept takes it as --declaration): {}'.format(declaration))
            out.extend(get_generated_lines(generator, ps_compat.to_int(_get(item, 'number')), head, project_dir))
        if delta:
            delta_start = get_delta_start(follow['Last'], head, _text(_get(sensitive, 'Base')), project_dir)
            delta_files = ps_compat.output_lines(_git(
                ['-c', 'core.quotepath=false', 'diff', '--name-only', '--no-renames', delta_start, head],
                project_dir, show_errors=True).out)
            files = [file for file in files if ps_compat.has_text(delta_files, file)]
            out.append('Sensitive files changed since the reviewed head (checked head {}; the others were already reviewed):'.format(checked))
            if not files:
                out.append('  none')
            out.extend('  ' + sensitive_changes.safe_file_name(_text(file)) for file in files)
            if files:
                out.append('Run sensitive_changes.py to read their changes (describe hooks and permissions in plain words, no diff); show only these files.')
        elif not files:
            out.append('Sensitive files: none (checked head {})'.format(checked))
        else:
            out.append('Sensitive files (checked head {}): run sensitive_changes.py for their full diffs.'.format(checked))
            out.extend('  ' + sensitive_changes.safe_file_name(_text(file)) for file in files)
        deleted = [file for file in _array(_get(sensitive, 'DeletedTests')) if ps_compat.is_true(file)]
        if deleted:
            out.append('Deleted test files (checked head {}): Accept needs the human to confirm them.'.format(checked))
            out.extend('  ' + sensitive_changes.safe_file_name(_text(file)) for file in deleted)
    except Exception as error:
        out.append('Sensitive files: CHECK FAILED ({}). Do not merge this PR.'.format(format_line(str(error))))
    for line in out:
        yield line
    if not association:
        for line in get_security_verdict(number, ps_compat.to_int(_get(item, 'number')), head, sensitive_count, project_dir,
                                         declaration, sensitive):
            yield line
        # After the sensitive check, which fetched the base branch and the head.
        for line in get_leftover_lines(number, _text(_get(item, 'baseRefName')), head, project_dir):
            yield line
    for line in get_issue_details(ticket, issues, project_dir):
        yield line

    out = []
    try:
        if delta:
            diff = '\n'.join(ps_compat.output_lines(_git(
                ['-c', 'core.quotepath=false', 'diff', '--no-color', '--no-ext-diff', '--no-renames', delta_start, head],
                project_dir, show_errors=True).out))
            out.append('Diff since the reviewed head (base merges left out):')
        else:
            diff = gh_lib.gh_text(['pr', 'diff', pr_number], project_dir)
        diff_file = save_pr_diff(project_dir, pr_number, diff, out)
        lines = re.split('\r?\n', diff)
        out.append('Diffstat:')
        out.extend(get_diff_stat(lines))
        out.append('Diff (first {} of {} lines; full diff: {}):'.format(min(diff_lines, len(lines)), len(lines), diff_file))
        out.append('```diff')
        out.extend(lines[:max(diff_lines, 0)])
        out.append('```')
    except Exception as error:
        out.append('Diff: could not be read ({}).'.format(format_line(str(error))))
    for line in out:
        yield line


def get_rename_line(project_dir='.'):
    """The line about a repository whose name differs from `repoName`, or None. Both names go
    into commands the owner pastes, so anything but plain names gives no line."""
    try:
        name = _text(_get(_read_state(kit.project_path(project_dir, 'onboarding.json')), 'repoName'))
    except (OSError, ValueError):
        return None
    if not _REPO_NAME.search(name):
        return None
    match = _ORIGIN.search(ps_compat.trim(_git(['remote', 'get-url', 'origin'], project_dir).out))
    if not match or ps_compat.same_text(match.group(3), name):
        return None
    prefix, owner, old, suffix = match.groups()
    # Credentials in an HTTP URL must not reach the brief.
    prefix = re.sub(r'\A(https?://)[^/]*@', r'\1', prefix)
    return ('Repository name: origin is {owner}/{old}, the project is {name}. To align them, the owner runs '
            '`gh repo rename {name} -R {owner}/{old}` then `git remote set-url origin {prefix}{owner}/{name}{suffix}`'
            .format(owner=owner, old=old, name=name, prefix=prefix, suffix=suffix))


def _own_branch(number):
    return lambda item: (str(kit.ticket_branch_number(_text(_get(item, 'headRefName')))) == str(number)
                         and not ps_compat.is_true(_get(item, 'isCrossRepository')))


def get_owner_waits(issues, prs, project_dir='.'):
    """{number: the open dependencies} of the owner tickets that the human cannot act on yet."""
    open_numbers = [_get(item, 'number') for item in issues + prs]
    waits = {_get(found, 'number'): runner_queue.get_owner_ticket_waits(
        found, open_numbers, lambda reference: gh_lib.read_issue_state(reference, project_dir)) for found in issues}
    return {number: found for number, found in waits.items() if found}


def get_owner_wait_lines(issues, waits):
    """The overview's section of the owner tickets that wait for other issues. Nothing when there is none."""
    out = ['- #{} {} | waits for {}'.format(_text(_get(found, 'number')), get_title(found), ', '.join(waits[_get(found, 'number')]))
           for found in issues if _get(found, 'number') in waits]
    return ['', '## Yours later, once their dependencies close'] + out if out else []


def _get_closes(prs):
    """{ticket: the issues that the open PR of its branch closes}."""
    closes = {}
    for item in prs:
        number = kit.ticket_branch_number(_text(_get(item, 'headRefName')))
        if number and not ps_compat.is_true(_get(item, 'isCrossRepository')):
            closes.setdefault(number, []).extend(pr_issue.get_body_issue_numbers(item))
    return closes


def _rest_issues(issues):
    """The issues with the author field of the REST API, which the rules of runner_queue read."""
    return [dict(found, author_association=_get(found, 'authorAssociation')) for found in issues]


def get_base_merge_holds(issues, prs):
    """{ready ticket: the open ticket that merges the base branch into its prototype and holds
    it}, by the rule of the runner's pick (runner_queue.get_base_merge)."""
    rest = _rest_issues(issues)
    closes = _get_closes(prs)
    holds = {}
    for found in issues:
        if not ps_compat.has_text(ps_compat.label_names(found), 'status:ready') or not trust.test_trusted_text(found):
            continue
        base = runner_queue.get_ticket_base_line(_text(_get(found, 'body'))) or ''
        if not base.startswith('proto/'):
            continue
        number = ps_compat.to_int(_get(found, 'number'))
        merge, free = runner_queue.get_base_merge(base, rest)
        if merge and number not in free and merge not in closes.get(number, []):
            holds[number] = merge
    return holds


def get_base_merge_lines(issues, prs):
    """The overview's section of the tickets that merge the base branch into a prototype and
    hold its ready tickets, one line each. Nothing when there is none."""
    holds = get_base_merge_holds(issues, prs)
    out = []
    for merge in sorted(set(holds.values())):
        ticket = _first(issues, lambda found: _get(found, 'number') == merge)
        states = [name for name in ps_compat.label_names(ticket) if name.lower().startswith('status:') or name.lower() == 'needs:human']
        held = sorted(number for number in holds if holds[number] == merge)
        out.append('- #{} {} | {} | holds {} ready ticket(s): {}'.format(
            merge, get_title(ticket), format_line(', '.join(states)) or 'no status', len(held),
            ', '.join('#{}'.format(number) for number in held)))
    return ['', '## Held until the base branch is merged into their prototype'] + out if out else []


def _waits_for_you(ticket, waits):
    return test_blocked(ticket) and not test_milestone_to_play(ticket) and _get(ticket, 'number') not in waits


def get_blocked_lines(issues, prs, waits):
    """The blocked tickets of the overview, one line each, without those of 'waits' (get_owner_waits)."""
    blocked = sorted([found for found in issues if _waits_for_you(found, waits)], key=lambda found: _get(found, 'number'))
    if not blocked:
        return ['None.']
    out = []
    numbers = [_get(found, 'number') for found in issues]
    for ticket in blocked:
        why = 'needs:human' if ps_compat.has_text(ps_compat.label_names(ticket), 'needs:human') else 'blocked'
        if why == 'blocked':
            # A ticket the runner linked to its bug comes back by itself when that bug closes.
            bugs = triage_rule.get_block_bugs(ticket, numbers)
            if bugs:
                why = 'waits for bug #' + ', #'.join(str(bug) for bug in bugs)
        line = '- #{} {} | {}'.format(_text(_get(ticket, 'number')), get_title(ticket), why)
        own = _first(prs, _own_branch(_text(_get(ticket, 'number'))))
        if ps_compat.is_true(own):
            line += ' | PR #{}'.format(_text(_get(own, 'number')))
        out.append(line)
    return out


def get_milestone_lines(issues):
    """The overview's section of the milestones to play. Nothing when there is none."""
    out = ['- #{} {} | passed its gate, /tgma:phase closes it once you played it'.format(_text(_get(found, 'number')), get_title(found))
           for found in issues if test_milestone_to_play(found)]
    return ['', '## Milestones to play'] + out if out else []


_MOVING_LABELS = ('status:ready', 'status:in-progress', 'status:validating')


def get_idle_line(issues, waits, project_dir='.', stuck=None):
    """The 'Nothing moves:' line, or None. Called when no PR waits for the human and the runner has
    none to finish: it says why the project is idle (a PR stuck in the auto lane, no milestone
    recorded, only icebox and accepted tickets, blocked tickets, tickets to triage, or no open
    ticket) and what unblocks it."""
    if [found for found in issues if [name for name in _MOVING_LABELS if ps_compat.has_text(ps_compat.label_names(found), name)]]:
        return None
    if stuck:
        number = sorted(stuck)[0]
        return ('Nothing moves: a PR is stuck in the auto lane ({}, PR #{}). Unblock it: look at that PR '
                '(listed below).'.format(stuck[number], number))
    milestones = design_docs.read_milestones(project_dir)
    proposed = [found for found in issues
                if ps_compat.has_text(ps_compat.label_names(found), 'status:proposed')
                and runner_queue.get_exit_criteria(_text(_get(found, 'body'))) is not None]
    if milestones and milestones[0].lower().startswith('to be proposed') and not proposed:
        return ('Nothing moves: the design docs say "Current milestone: to be proposed" and no milestone epic is '
                'proposed, so the designer waits. Unblock it: /tgma:phase, or record the milestone with its '
                'exit criteria in the design docs.')
    if issues and all(ps_compat.has_text(ps_compat.label_names(found), 'status:icebox')
                      or ps_compat.has_text(ps_compat.label_names(found), 'status:accepted')
                      for found in issues):
        return ('Nothing moves: every open ticket is icebox or accepted (tracker or human step). Unblock it: '
                '/tgma:triage to split or schedule them, or /tgma:phase for the next milestone.')
    if any(_waits_for_you(found, waits) for found in issues):
        return ('Nothing moves: no ticket is ready or in progress, and the open ones are blocked, icebox or '
                'accepted. Unblock it: answer the blocked tickets (see Blocked below), or /tgma:triage.')
    if issues:
        return ('Nothing moves: no ticket is ready or in progress, and the open ones wait for triage or '
                'a decision. Unblock it: /tgma:triage.')
    return 'Nothing moves: no open ticket. Unblock it: /tgma:phase for the next milestone, or file a ticket.'


def _get_waits(issues, prs, reviewable, project_dir):
    """What each open ticket waits for, by the rules of the runner's pick: (the ready tickets,
    {number: what it waits for}, the numbers that running or reviewable work frees). A ticket in
    neither of the last two moves only when someone acts on it. 'reviewable' are the issues of
    the PRs to review."""
    issues = {ps_compat.to_int(_get(found, 'number')): found for found in issues}
    labels = {number: [name.lower() for name in ps_compat.label_names(found)] for number, found in issues.items()}
    # The runner blocks a ready ticket of an untrusted author, and nobody's work waits on its text.
    trusted = [number for number, found in issues.items() if trust.test_trusted_text(found)]
    ready = [number for number in trusted if 'status:ready' in labels[number]]
    # An open PR is work under way: a ticket can depend on its number.
    freed = {ps_compat.to_int(_get(item, 'number')) for item in prs}
    waits = {}
    if not ready:
        return ready, waits, freed
    native = {}
    # Optional, as in get_dependencies.
    try:
        listed = ps_compat.parse_json(gh_lib.gh_text(['issue', 'list', '--state', 'open', '--label', 'status:ready', '--limit',
                                                      kit.GH_LIST_LIMIT, '--json', 'number,blockedBy,url'], project_dir))
        native = {ps_compat.to_int(_get(item, 'number')): _native_blockers(item) for item in _array(listed)}
    except Exception:
        pass
    closes = _get_closes(prs)
    rest = _rest_issues(issues.values())
    holds = get_base_merge_holds(list(issues.values()), prs)
    states = {}

    def cross_open(reference):
        if reference not in states:
            states[reference] = gh_lib.read_issue_state(reference, project_dir)
        return states[reference] != 'closed'

    for number, names in labels.items():
        body = _text(_get(issues[number], 'body'))
        bug = ('status:blocked' in names and 'needs:human' not in names
               and triage_rule.get_block_bugs(issues[number], issues))
        if number in ready or bug:
            found = triage_rule.get_local_dependencies(body) + native.get(number, [])
            base = runner_queue.get_ticket_base_line(body) or ''
            if number in holds:
                found.append(holds[number])
            if base.startswith('proto/'):
                found += runner_queue.get_older_siblings(number, base, rest)
            waits[number] = [value for value in ps_compat.unique(found)
                             if (value in issues or value in freed) and value not in closes.get(number, [])]
            waits[number] += [value for value in triage_rule.get_cross_dependencies(body) if cross_open(value)]
        elif 'status:in-review' in names:
            # Its PR can be on the branch of a ready ticket: nobody reviews it before that iteration.
            iterations = [owner for owner in ready if owner != number and number in closes.get(owner, [])]
            if iterations:
                waits[number] = iterations
            else:
                freed.add(number)
        elif 'status:in-progress' in names or 'status:validating' in names or number in reviewable:
            freed.add(number)
        elif 'status:accepted' in names and 'needs:human' not in names:
            # A tracker closes after its children.
            children = [child for child in trusted if triage_rule.get_parent_number(_get(issues[child], 'body')) == number]
            if children:
                waits[number] = children
    return ready, waits, freed


def get_deadlock_line(issues, prs, reviewable, project_dir='.'):
    """The 'Nothing moves:' line when every ready ticket waits and no running or reviewable work
    can free one, else None. It names each cycle, and each ticket at the root of a wait."""
    ready, waits, freed = _get_waits(issues, prs, reviewable, project_dir)
    # A ticket moves once all it waits for does: a ready one that waits for nothing starts.
    while True:
        more = [number for number in waits if number not in freed and all(value in freed for value in waits[number])]
        if not more:
            break
        freed.update(more)
    if not ready or any(number in freed for number in ready):
        return None
    causes = []
    for number in sorted(ready):
        path = [number]
        while path[-1] in waits:
            following = next(value for value in waits[path[-1]] if value not in freed)
            if following in path:
                # From its lowest number, so that each cycle is named once.
                cycle = path[path.index(following):]
                start = cycle.index(min(cycle))
                cycle = cycle[start:] + cycle[:start + 1]
                causes.append(' -> '.join('#{}'.format(value) for value in cycle) + ' (cycle)')
                break
            path.append(following)
        else:
            root = path[-1]
            found = _first(issues, lambda issue: _get(issue, 'number') == root)
            status = [name[len('status:'):] for name in ps_compat.label_names(found) if name.lower().startswith('status:')]
            causes.append('{} ({})'.format(triage_rule.format_dependency(root), 'another repository' if isinstance(root, str)
                                           else format_line(status[0], 40) if status else 'no status'))
    return ('Nothing moves: every ready ticket waits, and no running or reviewable work can free one. At the root: {}. '
            'Unblock it: remove a dependency of each cycle, and set each other ticket named here ready, close it, or '
            'remove the dependency on it.'.format(', '.join(ps_compat.unique(causes))))


# The merged list: the period of a first pass, without a marker, and the automatic merges above
# which only features, tweaks and sensitive PRs stay listed.
MERGED_FIRST_DAYS = 7
MERGED_MAX_LISTED = 15
_FEATURES = 'Features and tweaks'
_MERGED_GROUPS = ((_FEATURES, ('type:feature', 'type:tweak')), ('Bugs', ('type:bug',)), ('Other', None))


def _merged_marker(project_dir):
    return get_state_path('present', 'merged-seen.json', project_dir)


def get_merged_seen(project_dir='.'):
    """The end of the last merged list the human was shown, or None."""
    return kit.parse_time(_text(_get(kit.read_json(_merged_marker(project_dir)), 'at')))


def set_merged_seen(project_dir, text):
    """The human was shown the merged list printed up to 'text' (its --merged-seen time): the
    next list starts there. The marker never moves back, nor past now."""
    at = kit.parse_time(text)
    if not at:
        raise kit.KitError('--merged-seen: not a time: ' + format_line(text, 60))
    at = min(at, kit.utc_now())
    seen = get_merged_seen(project_dir)
    if not seen or at > seen:
        kit.write_json_atomic(_merged_marker(project_dir), {'at': kit.format_time(at)})
    return 'The merged list is marked as shown up to {}.'.format(kit.format_time(max(at, seen) if seen else at))


def _merged_group(entry):
    kind = _text(entry.get('type')).lower()
    return next(name for name, types in _MERGED_GROUPS if types is None or kind in types)


def get_merged_lines(project_dir='.', full=''):
    """The PRs merged since the human last saw this list (merge_log.py), or the last
    MERGED_FIRST_DAYS days without a marker. Nothing to decide, and no line without a merge.
    Those the runner merged alone come first, one line each, grouped by type; those the human
    accepted are a count. Above MERGED_MAX_LISTED automatic merges, only the features, tweaks
    and sensitive PRs stay listed, and the others are a count per type. A sensitive PR keeps
    its files, one per line. Printing it moves nothing: --merged-seen does.
    'full' is the start time of a list to print whole, whatever the marker, which has moved
    once the human saw the short list."""
    now = kit.utc_now()
    seen = kit.parse_time(full) if full else get_merged_seen(project_dir)
    if full and not seen:
        raise kit.KitError('--merged-full: not a time: ' + format_line(full, 60))
    since = seen or now - datetime.timedelta(days=MERGED_FIRST_DAYS)
    merged = merge_log.read(project_dir, since, now)
    if not merged:
        return []
    alone = [entry for entry in merged if entry.get('human') is not True]
    accepted = len(merged) - len(alone)
    cut = not full and len(alone) > MERGED_MAX_LISTED
    first = '' if seen else ' (first pass: the last {} days)'.format(MERGED_FIRST_DAYS)
    out = ['', '## Merged since {}{} (read only, nothing to decide)'.format(since.strftime('%Y-%m-%d %H:%M UTC'), first)]
    if alone:
        out.append('Merged without you ({}):'.format(len(alone)))
    for name, _ in _MERGED_GROUPS:
        group = [entry for entry in alone if _merged_group(entry) == name]
        listed = [entry for entry in group if not cut or name == _FEATURES or _array(entry.get('files'))]
        if not group:
            continue
        out.append(name + ':')
        for entry in listed:
            files = [file for file in _array(entry.get('files')) if file]
            out.append('- PR #{}: {}{}'.format(_text(entry.get('pr')), format_line(_text(entry.get('title'))),
                                               ' | sensitive files:' if files else ''))
            out.extend('  ' + format_line(_text(file), 10 ** 6) for file in files)
        counts = {}
        for entry in group:
            if entry not in listed:
                kind = format_line(_text(entry.get('type')), 40) or 'no type'
                counts[kind] = counts.get(kind, 0) + 1
        out.extend('- {} {} PR(s), not listed'.format(count, kind) for kind, count in sorted(counts.items()))
    if accepted:
        out.append('Accepted by you: {} PR(s).'.format(accepted))
    if cut:
        out.append('Full list: present_brief.py --merged-full {}'.format(kit.format_time(since)))
    if not full:
        out.append('Once the user saw this list: present_brief.py --merged-seen {}'.format(kit.format_time(now)))
    return out


def get_balance_lines(project_dir='.'):
    """The latest balance criteria table (written by balance_measure.py), [] without one. Every
    numeric criterion met, and no fun proxy measured: a last line asks for a playtest, until
    the file it names holds the measured commit."""
    if not any(os.path.isfile(get_state_path(folder, 'criteria.json', project_dir)) for folder in ('metrics', 'balance')):
        return []
    key, _ = runner_test_check.metric_command(kit.read_json(kit.config_path(project_dir), {}))
    generic = key == 'metrics'
    record = kit.read_json(get_state_path(key or 'balance', 'criteria.json', project_dir), None)
    rows = record.get('criteria') if isinstance(record, dict) else None
    if not rows:
        return []
    commit = _text(record.get('commit'))
    out = ['', '## {} criteria (measured on commit {}, {})'.format('Milestone' if generic else 'Balance', format_line(commit[:12]), format_line(_text(record.get('measuredAt')), 40)),
           'Later changes need a new measurement.' if generic else 'A balance ticket merged after this commit has not reached its goal yet: only the next measure says so.']
    for row in rows:
        values = ', '.join('{} {}'.format(name, _text(value)) for name, value in row['values'].items())
        out.append('- {}{} | {}: {} | target {} | {}'.format(
            row['status'], ' (fun proxy)' if row.get('fun') else '', format_line(row['metric']),
            format_line(values) or 'no value', row['target'], format_line(row['criterion'])))
    numeric = [row['status'] for row in rows if not row.get('fun')]
    fun_measured = any(row.get('fun') and row['status'] != 'not measurable' for row in rows)
    played = get_state_path('present', 'playtested', project_dir)
    if all(status == 'met' for status in numeric) and not fun_measured and (kit.read_text(played) or '').strip() != commit:
        out.append('Playtest: every numeric criterion is met, ask the human to play. Once answered, write {} to {}'.format(commit, played))
    return out


def agenda_lines(issues, prs, prototype_numbers, project_dir):
    """The extra lists for /present, from the same queries as the overview."""
    import triage_brief

    trusted = [issue for issue in issues if trust.test_trusted_text(issue)]
    # A ticket that waits for guidance has its own line below, as in your_turn.get_items.
    tech = [issue['number'] for issue in trusted if ps_compat.has_text(ps_compat.label_names(issue), 'status:accepted')
            and triage_rule.TECH_GUIDANCE_LINE.search(_text(issue.get('body')))]
    yield ''
    yield from triage_brief.issue_lines(
        [issue for issue in triage_rule.get_to_triage(issues) if issue['number'] not in tech], compact=True)
    for ticket in triage_rule.get_session_tickets(
            trusted, prs, lambda reference: gh_lib.read_issue_state(reference, project_dir)):
        yield 'For your session: #{} {} | Waits for: {}'.format(
            ticket['number'], format_line(ticket['title']), format_line(ticket['waitsFor']))
    for issue in issues:
        labels = ps_compat.label_names(issue)
        accepted = ps_compat.has_text(labels, 'status:accepted')
        if ps_compat.has_text(labels, 'status:validating'):
            yield 'Milestone in gate: #{} {}'.format(issue['number'], get_title(issue))
        if accepted and ps_compat.has_text(labels, 'type:prototype'):
            yield 'Check prototype: #{} {}'.format(issue['number'], get_title(issue))
        if issue['number'] in tech:
            yield 'Needs tech guidance: #{} {}'.format(issue['number'], get_title(issue))
    for number in prototype_numbers:
        yield 'Check prototype PR #{}'.format(number)


def present_brief(project_dir='.', pr=0, issue=0, diff_lines=60, agenda=False):
    """The lines to print, one at a time: a failure may come after the first ones. A list of
    GitHub that cannot be read gives a line that says so, then raises kit.KitError."""
    project_dir = ps_compat.resolve_path(project_dir).rstrip('\\/')
    failures = []

    def read(arguments):
        try:
            return gh_lib.read_list(arguments, project_dir, ps_compat.parse_json)
        except Exception as error:
            failures.append('GitHub could not be read: ' + format_line(format_error(error), 500))
            return None

    # gh issue list has no author association (gh 2.106+): the REST API has it.
    issues = read(['api', '--paginate', 'repos/{owner}/{repo}/issues?state=open&per_page=100', '--jq', ISSUE_JQ])

    if issue != 0:
        if issues is None:
            yield failures[-1]
            raise kit.KitError(failures[-1])
        ticket = _first(issues, lambda found: _get(found, 'number') == issue)
        if not ps_compat.is_true(ticket):
            yield 'Issue #{} is not an open issue.'.format(issue)
            return
        yield '## Issue #{}'.format(issue)
        yield 'Issue title: ' + get_title(ticket)
        yield 'Labels: ' + ', '.join(ps_compat.label_names(ticket))
        listed = read(['pr', 'list', '--state', 'open', '--head', kit.ticket_branch(issue),
                       '--json', 'number,headRefName,isCrossRepository'])
        opened = [item for item in listed or [] if _own_branch(issue)(item)]
        if opened:
            yield 'Open PR: #{0} (its brief: --pr {0})'.format(_text(_get(opened[0], 'number')))
        elif failures:
            yield 'Open PR: ' + failures[-1]
        else:
            yield 'Open PR: none.'
        if trust.test_trusted_text(ticket):
            yield 'Acceptance criteria:'
            for criterion in get_criteria(_text(_get(ticket, 'body'))):
                yield '  ' + criterion
        for line in get_issue_details(ticket, issues, project_dir):
            yield line
        if failures:
            raise kit.KitError(failures[-1])
        return

    prs = read(['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
                'number,title,headRefName,baseRefName,headRefOid,createdAt,labels,statusCheckRollup,body,'
                'closingIssuesReferences,isCrossRepository,url,author,isDraft,mergeable'])
    if issues is None or prs is None:
        if pr == 0:
            yield '## Blocked, waiting for you'
            if issues is None:
                yield failures[0]
            else:
                waits = get_owner_waits(issues, [], project_dir)
                yield from get_blocked_lines(issues, [], waits)
                yield from get_owner_wait_lines(issues, waits)
                yield from get_base_merge_lines(issues, [])
            yield ''
            yield '## PRs to review'
        yield failures[-1]
        raise kit.KitError(failures[-1])

    # A fork PR is never presented; a given --pr keeps it, to warn about an untrusted author.
    selected = sorted([item for item in prs
                       if (pr != 0 or not ps_compat.is_true(_get(item, 'isCrossRepository')))
                       and not [label for label in _array(_get(item, 'labels')) if ps_compat.same_text(_text(_get(label, 'name')), 'merge:when-green')]
                       and (pr == 0 or _get(item, 'number') == pr)], key=_created)

    waiting = {}
    if pr == 0:
        # Apply the same fork and merge:when-green exclusions to every overview section.
        eligible = selected
        # Also kept: the PR of a blocked issue, shown with the blocked ticket.
        shown, stuck = auto_lane_filter.get_auto_lane_overview(project_dir, selected, issues, waiting)
        runner = start_runner.get_runner_state(project_dir)
        runner_acts = _test_runner_acts(runner, project_dir)
        # A conflict the runner resolves: the human judges the resolved PR.
        shown_numbers = [ps_compat.to_int(_get(item, 'number')) for item in shown]
        candidates = [ps_compat.to_int(_get(item, 'number')) for item in auto_lane_filter.get_candidate_prs(prs, issues)]
        auto_waits = []
        for item in eligible:
            number = ps_compat.to_int(_get(item, 'number'))
            # A reason found above comes first: the conflict is handled after it.
            if number not in waiting and get_conflict_wait(item, issues, project_dir, runner_acts):
                waiting[number] = CONFLICT_WAIT
                # An auto lane PR, stuck or merged by the runner, keeps its lane.
                if number in stuck or (number in candidates and number not in shown_numbers):
                    auto_waits.append(number)
                stuck.pop(number, None)
        # A stuck PR is listed as a line, not presented.
        to_present = [number for number in (ps_compat.to_int(_get(item, 'number')) for item in shown)
                      if number not in stuck and number not in waiting]
        blocked_numbers = [ps_compat.to_int(_get(found, 'number')) for found in issues if test_blocked(found)]
        selected = [item for item in selected
                    if ps_compat.to_int(_get(item, 'number')) in to_present
                    or [number for number in pr_issue.get_pr_issue_numbers(item) if number in blocked_numbers]]

        # A PR the runner still has to finish counts as work in progress: merge:when-green, merged alone
        # by the auto lane (not shown, not stuck), or waiting for the cross-review or the security verdict.
        in_progress = [item for item in prs if not ps_compat.is_true(_get(item, 'isCrossRepository'))
                       and ps_compat.to_int(_get(item, 'number')) not in stuck
                       and (ps_compat.to_int(_get(item, 'number')) in waiting
                            or (ps_compat.to_int(_get(item, 'number')) in candidates
                                and ps_compat.to_int(_get(item, 'number')) not in shown_numbers)
                            or [label for label in _array(_get(item, 'labels'))
                                if ps_compat.same_text(_text(_get(label, 'name')), 'merge:when-green')])]
        # The auto lane PRs the runner acts on: listed with what they wait for, never presented.
        selected_numbers = [ps_compat.to_int(_get(item, 'number')) for item in selected]
        decisions = auto_lane_filter.get_auto_lane_decisions(project_dir)
        handled = {number: decisions.get(number, 'the next runner pass') for number in candidates
                   if number not in shown_numbers + selected_numbers and number not in stuck and number not in waiting}
        # A PR with no linked issue waits for the user too: its lines are kept for the last section.
        unlinked = get_unlinked_prs(eligible, project_dir)
        waits = get_owner_waits(issues, prs, project_dir)
        idle = get_deadlock_line(issues, prs, [number for item in selected for number in pr_issue.get_pr_issue_numbers(item)],
                                 project_dir)
        if not idle and not selected and not in_progress and not unlinked:
            idle = get_idle_line(issues, waits, project_dir, stuck)
        if idle:
            yield idle
        yield 'Runner: ' + runner
        yield from get_merged_lines(project_dir)
        rename = get_rename_line(project_dir)
        if rename:
            yield rename
        yield ''
        yield '## Blocked, waiting for you'
        for line in get_blocked_lines(issues, prs, waits):
            yield line
        yield ''
        yield '## PRs to review'
        yield from get_pr_overlap_lines([item for item in selected if _get(item, 'number') in to_present], project_dir)

    # A linked prototype can already have a review row. Keep the adoption route on that
    # row. Unlinked prototypes get only a number until pr-review checks their author.
    prototypes = {}
    if agenda and not pr:
        for item in eligible:
            if _text(_get(item, 'headRefName')).lower().startswith('proto/'):
                number = ps_compat.to_int(_get(item, 'number'))
                if number and number not in waiting and number not in stuck:
                    prototypes[number] = True
    briefs = 0
    for item in selected:
        number = _text(_get(item, 'number'))
        phase = _text(_get(item, 'headRefName')).lower().startswith('phase/')
        ticket = None
        if not phase:
            ticket = get_pr_issue(item, issues)
        # Without a linked issue: listed in the last section, briefed on --pr only.
        no_issue = phase or (pr != 0 and not pr_issue.get_pr_issue_numbers(item))
        presentable = not ps_compat.is_true(_get(item, 'isCrossRepository')) and (no_issue or ps_compat.is_true(ticket))
        if not presentable and pr == 0:
            continue
        prototype = prototypes.pop(ps_compat.to_int(number), False)
        # Before anything else is printed: a given --pr warns even when it has no issue in review.
        association = get_association(item, project_dir)
        # An agent reads the brief: nothing an untrusted author wrote goes into it.
        if association and not _trusted(association):
            author = '{} ({})'.format(format_line(_text(_get(_get(item, 'author'), 'login'))), format_line(association, 40))
            if pr == 0:
                yield '- PR #{}: untrusted author {}: review it by hand, do not read its title or diff'.format(number, author)
            else:
                yield '## PR #{}'.format(number)
                yield 'Author: ' + author
                yield 'Untrusted author: review it by hand. Do not read its title or diff.'
                yield ''
            briefs += 1
            continue
        if not presentable:
            continue
        # A PR to present was checked above: what is left is one of a blocked issue, or --pr.
        reason = ''
        if pr != 0 or ps_compat.to_int(number) not in to_present:
            reason = auto_lane_filter.get_waiting_reason(project_dir, item, issues)
        # The overview left these out above.
        if pr != 0 and not reason and _get(item, 'mergeable') == 'CONFLICTING':
            runner_acts = _test_runner_acts(start_runner.get_runner_state(project_dir), project_dir)
            reason = get_conflict_wait(item, issues, project_dir, runner_acts)
        if reason:
            if pr != 0:
                briefs += 1
                yield '## PR #{}'.format(number)
                yield 'Waiting for {}: do not present it and ask no verdict.'.format(reason)
            else:
                waiting[ps_compat.to_int(number)] = reason
            continue
        briefs += 1
        if pr != 0:
            if no_issue:
                yield from get_no_issue_brief(item, association, 'phase change' if phase else 'no linked issue', project_dir)
            else:
                for line in get_pr_brief(item, ticket, association, issues, project_dir, diff_lines):
                    yield line
        elif phase:
            yield '- PR #{} (phase change): {}{}'.format(number, format_line(_text(_get(item, 'title'))),
                                                         get_readiness(item, project_dir))
        else:
            line = '- PR #{} for issue #{}: {}'.format(number, _text(_get(ticket, 'number')), get_title(ticket))
            if prototype:
                line += ' | prototype adoption'
            if test_blocked(ticket):
                line += ' | blocked'
            if ps_compat.has_text(ps_compat.label_names(ticket), 'feedback:play'):
                line += ' | fixes your play feedback: check whether it needs a playtest'
            yield line + get_readiness(item, project_dir, blocked=test_blocked(ticket), runner_acts=runner_acts)
    if briefs == 0:
        yield 'No PR to present.'
    if pr == 0:
        by_number = {ps_compat.to_int(_get(item, 'number')): item for item in prs}
        for number, line in zip(stuck, auto_lane_filter.get_auto_lane_stuck_lines(stuck)):
            yield line + get_readiness(by_number[number], project_dir, 'auto', 'a look at why it is stuck')
        if waiting or handled:
            yield ''
            yield '## Waiting on the agents'
        for number in sorted(list(waiting) + list(handled)):
            lane = 'auto' if number in handled or number in auto_waits else 'present'
            yield '- PR #{}{}'.format(number, get_readiness(by_number[number], project_dir, lane,
                                                            waiting.get(number) or handled[number]))
        yield from unlinked
        yield from get_owner_wait_lines(issues, waits)
        yield from get_base_merge_lines(issues, prs)
        yield from get_milestone_lines(issues)
        yield from get_deploy_lines(project_dir)
        yield from get_balance_lines(project_dir)
        if agenda:
            yield from agenda_lines(issues, prs, prototypes, project_dir)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Prints what waits for the human: an overview, or the brief of one item.')
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--pr', type=kit.number_list, action='extend', default=[])
    parser.add_argument('--issue', type=kit.number_list, action='extend', default=[])
    parser.add_argument('--agenda', action='store_true')
    parser.add_argument('--diff-lines', type=int, default=60)
    merged = parser.add_mutually_exclusive_group()
    merged.add_argument('--merged-full', default='')
    merged.add_argument('--merged-seen', default='')
    options = parser.parse_args(argv)
    items = [('PR', number) for number in options.pr if number] + [('Issue', number) for number in options.issue if number]
    if items and options.agenda:
        parser.error('--pr and --issue cannot be combined with --agenda')
    try:
        project_dir = ps_compat.resolve_path(options.project_dir).rstrip('\\/')
        if options.merged_seen:
            print(set_merged_seen(project_dir, options.merged_seen))
            return 0
        if options.merged_full:
            for line in get_merged_lines(project_dir, options.merged_full) or ['Nothing merged since then.']:
                print(line)
            return 0
    except Exception as error:
        print(format_error(error), file=sys.stderr)
        return 1
    code = 0
    # Without an item: the overview.
    for index, (kind, number) in enumerate(items or [('', 0)]):
        heading = kit.batch_heading('{} #{}'.format(kind, number), index, len(items))
        if heading:
            print(heading)
        try:
            for line in present_brief(options.project_dir, number if kind == 'PR' else 0,
                                      number if kind == 'Issue' else 0, options.diff_lines,
                                      agenda=options.agenda):
                print(line)
        except Exception as error:
            code = 1
            if heading:
                print('Brief failed: ' + format_line(format_error(error), 500))
            else:
                print(format_error(error), file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
