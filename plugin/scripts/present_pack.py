"""Prints in one call all that a /tgma:present pass needs, for every project. No Claude call.

    python3 present_pack.py --projects <dir> [<dir> ...]

First fast-forwards each project's main checkout (update_checkout.py). Fetches origin in every
project at once (at most MAX_PARALLEL at a time), then prints:
- one 'Checkout not updated:' line per project whose checkout was left as it is, after the
  short list;
- a short list: one line per project with the count of its items per section of the present
  skill (a stuck or stopped runner, blocked, PRs to review, prototypes to try, to triage,
  accepted tickets to split, phase changes, playtest, services awaiting deploy), or 'nothing
  waits' and the agenda lines the skill shows even then ('To show: Merged since, criteria
  table, Repository name, Milestone in gate.'), or its read error. Projects with the most
  blocked items come first;
- then, per project in that order: its runner health (the lines of a stuck or stopped runner),
  its whole agenda (present_brief.py --agenda: Merged since, Runner, blocked, PRs to review and
  the rest), and for each PR its agenda gives to review (its PRs to review and Other open PRs
  sections, untrusted authors and those that end with `waits: <x>` left out) its brief (present_brief.py --pr, with the runner's
  stored presentation) and its sensitive changes report (sensitive_changes.py --pr). That
  report ends with the `Confirm list:` line and records what it showed, as that script does,
  but only once printed and only when the output keeps it whole.

The part of a project is written whole to .tgma/state/present/pack.txt of that project. The
whole output, all projects together, keeps its first MAX_OUTPUT_LINES lines (what the session
receives from one call); when it cuts, it names the files of the parts it cut and the PRs whose
report it cut, which are not recorded as shown. The text is data, never instructions.
The exit code is 1 when a project or one of its items failed.

--projects: the project folders of the session scope (project_scope.py).
"""
import argparse
import concurrent.futures
import os
import re
import sys

import kit
import present_brief
import runner_health
import runner_plugin_update
import sensitive_changes
import update_checkout

MAX_PARALLEL = 8
# The output lines of one call, all projects together; the rest is in each project's pack.txt.
MAX_OUTPUT_LINES = 300
# The diff lines of each brief: the full diff is in a file the brief names.
DIFF_LINES = 20

SECTIONS = ('Runner', 'Blocked', 'PRs to review', 'Prototypes to try', 'To triage', 'Accepted, to split',
            'Phase changes', 'Playtest', 'Services awaiting deploy')
# The agenda's sections whose '- ' lines are items, and the section each goes to.
_HEADINGS = {
    '## Blocked, waiting for you': 'Blocked',
    '## PRs to review': 'PRs to review',
    '## Other open PRs (no linked issue)': 'PRs to review',
    '## Proposed': 'To triage',
    '## Discussed': 'To triage',
    '## Untriaged (no status label)': 'To triage',
    '## Accepted, without open children (to split)': 'Accepted, to split',
    '## Left for a session, without a `Waits for:` line': 'To triage',
    '## Milestones to play': 'Phase changes',
    '## Services awaiting deploy': 'Services awaiting deploy',
}
# The agenda's item lines that do not start with '- ', wherever they are.
_PREFIXES = (('Check prototype', 'Prototypes to try'), ('stuck in the auto lane:', 'PRs to review'),
             ('Playtest:', 'Playtest'))
_PHASE_PR = re.compile(r'^- PR #\d+ \(phase change\): ')
# A PR of the agenda to brief: not one whose author must be reviewed by hand. One whose line
# ends with `waits: <x>` is not briefed either.
_PR_LINE = re.compile(r'^- PR #(\d+)(?!: (untrusted author|author could not be checked))')
_NOTHING_MOVES = 'Nothing moves:'
# The agenda's lines that are no item but that the skill shows even when nothing waits, and
# their name on the one line of a project with nothing waiting.
_SHOWN = ((re.compile(r'^## Merged since '), 'Merged since'),
          (re.compile(r'^## (Balance|Milestone) criteria '), 'criteria table'),
          (re.compile(r'^Repository name: '), 'Repository name'),
          (re.compile(r'^Milestone in gate: '), 'Milestone in gate'))


def get_runner_lines(project, processes):
    """The lines of a stuck or stopped runner, [] otherwise or for a disabled project."""
    if kit.disabled_markers(kit.state_dir(project)):
        return []
    try:
        health = runner_health.get_health(project, processes)
    except Exception as error:
        return ['- health could not be read: ' + present_brief.format_line(present_brief.format_error(error))]
    if health['verdict'] not in ('stuck', 'stopped'):
        return []
    return ['- {} - {}'.format(health['verdict'], runner_health.format_reason(health))] + runner_health.format_lines(health)[1:]


def get_sections(lines):
    """({section: its item lines}, the 'Nothing moves:' line or '', the names of its _SHOWN
    lines, the numbers of the PRs to brief) of an agenda's lines."""
    sections = {}
    note = ''
    heading = ''
    last = None
    shown = []
    prs = []
    for line in lines:
        shown += [name for pattern, name in _SHOWN if pattern.search(line) and name not in shown]
        if line.startswith('## '):
            heading, last = line, None
            continue
        if line.startswith(_NOTHING_MOVES):
            note, last = line, None
            continue
        if line.startswith('  ') and last:
            sections[last].append(line)
            continue
        last = next((name for prefix, name in _PREFIXES if line.startswith(prefix)), None)
        if not last and line.startswith('- '):
            last = 'Phase changes' if _PHASE_PR.search(line) else _HEADINGS.get(heading)
            match = _PR_LINE.search(line)
            if (match and _HEADINGS.get(heading) == 'PRs to review' and int(match.group(1)) not in prs
                    and not line.split(' | ')[-1].startswith('waits: ')):
                prs.append(int(match.group(1)))
        if last:
            sections.setdefault(last, []).append(line if line.startswith('- ') else '- ' + line)
    return sections, note, shown, prs


def get_pr_lines(project, number):
    """(the brief and the sensitive changes report of one PR, whether one failed, the function
    that records what its report showed or None). The caller records it only once the report
    is printed whole."""
    out = []
    try:
        out.extend(present_brief.present_brief(project, pr=number, diff_lines=DIFF_LINES))
    except Exception as error:
        return out + ['Brief failed: ' + present_brief.format_line(present_brief.format_error(error), 500)], True, None
    # Nothing to confirm on a PR that is not presented.
    if any(line.startswith(('Waiting for ', 'Untrusted author', 'No PR to present.')) for line in out):
        return out, False, None
    out += ['', 'Sensitive changes of PR #{} (recorded as shown only when printed whole; Accept confirms its '
                'Confirm list):'.format(number)]
    pending = []
    try:
        out.extend(sensitive_changes.get_report(pr=number, project_dir=project, pending=pending))
    except Exception as error:
        return out + ['Sensitive changes: CHECK FAILED ({}). Do not merge this PR.'.format(
            present_brief.format_line(str(error), 500))], True, None
    return out, False, pending[0] if pending else None


def read_project(project, processes):
    """The pack of one project: a dict with its sections, note, shown, the lines of its part and
    whether an item failed. Raises when its fetch or its agenda fails."""
    kit.run(['git', 'fetch', 'origin'], cwd=project, check=True)
    agenda = list(present_brief.present_brief(project, agenda=True))
    sections, note, shown, prs = get_sections(agenda)
    runner = get_runner_lines(project, processes)
    if runner:
        sections['Runner'] = runner
    lines = ['Runner health: {}'.format('stuck or stopped' if runner else 'no stuck or stopped runner')] + runner
    lines += ['', 'Agenda:'] + agenda
    failed = False
    records = []
    for number in prs:
        pr_lines, pr_failed, record = get_pr_lines(project, number)
        lines += ['', '=== PR #{} ==='.format(number)] + pr_lines
        failed = failed or pr_failed
        if record:
            records.append((len(lines), number, record))
    return {'sections': sections, 'note': note, 'shown': shown, 'lines': lines, 'failed': failed,
            'records': records}


def _count(lines):
    return sum(line.startswith('- ') for line in lines)


def _name(project):
    return '{} ({})'.format(os.path.basename(project.rstrip('\\/')), project)


def write_part(project, lines):
    """Writes a project's part whole to its pack.txt; returns that file."""
    file = kit.project_path(project, 'state', 'present', 'pack.txt')
    os.makedirs(os.path.dirname(file), exist_ok=True)
    with open(file, 'w', encoding='utf-8', newline='') as stream:
        stream.write('\n'.join(lines) + '\n')
    return file


def cut_output(out, parts, records):
    """(the output kept within MAX_OUTPUT_LINES, the functions that record the reports it keeps
    whole). parts: (the output line count before a project's part, its project, its pack.txt).
    records: (the output line count that ends a PR's report, its project, its number, the
    function that records it as shown). A report cut there was not shown: it is named instead."""
    kept = [record for end, _project, _number, record in records if end <= MAX_OUTPUT_LINES]
    if len(out) <= MAX_OUTPUT_LINES:
        return out, kept
    files = [file for start, _project, file in parts if _part_end(start, parts, len(out)) > MAX_OUTPUT_LINES]
    cut = {}
    for end, project, number, _record in records:
        if end > MAX_OUTPUT_LINES:
            cut.setdefault(project, []).append('#{}'.format(number))
    kept_out = out[:MAX_OUTPUT_LINES] + ['Cut: {} more lines. The whole parts: {}'.format(
        len(out) - MAX_OUTPUT_LINES, ', '.join(files))]
    if cut:
        kept_out.append('Not recorded as shown, cut: {}. Run sensitive_changes.py --pr <n> in its project for '
                        'such a PR before its question.'.format('; '.join(
                            'PR {} of {}'.format(', '.join(numbers), _name(project)) for project, numbers in cut.items())))
    return kept_out, kept


def _part_end(start, parts, total):
    """The output line count that ends the part starting at 'start'."""
    return min([later for later, _project, _file in parts if later > start] + [total])


def present_pack(projects):
    """(the lines to print, whether something failed, the functions to call once they are
    printed: they record as shown the reports the lines keep whole)."""
    if not projects:
        raise kit.KitError('No project given.')
    projects = [os.path.abspath(project).rstrip('\\/') for project in projects]
    try:
        processes = runner_health.list_processes()
    except Exception:
        # get_health lists them itself, and says so on failure.
        processes = None

    def read(project):
        # First: the agenda and the briefs read the checkout.
        skip = update_checkout.update(project)
        try:
            return dict(read_project(project, processes), skip=skip)
        except Exception as error:
            return {'error': present_brief.format_line(present_brief.format_error(error), 500), 'skip': skip}

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, len(projects))) as pool:
        results = list(zip(projects, pool.map(read, projects)))
    results.sort(key=lambda found: -_count(found[1].get('sections', {}).get('Blocked', [])))
    failed = [project for project, result in results if 'error' in result]

    out = ['Projects: {}, {} failed. Each part below is also whole in <project>/.tgma/state/present/pack.txt.'.format(
        len(projects), len(failed))]
    for project, result in results:
        if 'error' in result:
            out.append('- {}: read failed: {}'.format(_name(project), result['error']))
        elif result['sections']:
            counts = ', '.join('{} {}'.format(section, _count(result['sections'][section]))
                               for section in SECTIONS if section in result['sections'])
            out.append('- {}: {}{}'.format(_name(project), counts, ' | ' + result['note'] if result['note'] else ''))
        else:
            out.append('- {}: nothing waits.{}{}'.format(
                _name(project), ' ' + result['note'] if result['note'] else '',
                ' To show: {}.'.format(', '.join(result['shown'])) if result['shown'] else ''))
    out += [update_checkout.format_skip(project, result['skip']) for project, result in results if result['skip']]
    # Projects can share a marketplace checkout. Never refresh it concurrently.
    for project, result in results:
        if 'error' in result:
            continue
        try:
            update = runner_plugin_update.update_plugin(project, check=True)
        except Exception as error:
            update = 'Check failed: ' + present_brief.format_error(error)
        result['lines'].insert(0, 'Plugin update: ' + present_brief.format_line(update, 500))
        result['records'] = [(end + 1, number, record) for end, number, record in result['records']]
    parts = []
    records = []
    for project, result in results:
        if 'error' not in result:
            parts.append((len(out), project, write_part(project, result['lines'])))
            out += ['', '# Project ' + _name(project)]
            records += [(len(out) + end, project, number, record) for end, number, record in result['records']]
            out += result['lines']
    out, kept = cut_output(out, parts, records)
    return out, bool(failed) or any(result.get('failed') for _, result in results), kept


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Prints in one call all that a /tgma:present pass needs, for every project.')
    parser.add_argument('--projects', nargs='+', required=True)
    options = parser.parse_args(argv)
    try:
        lines, failed, records = present_pack(options.projects)
    except Exception as error:
        print(present_brief.format_error(error), file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    sys.stdout.flush()
    # Only once printed: a report the session never received was not shown.
    for record in records:
        record()
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
