"""tgma unattended runner. It merges accepted PRs that are green, and the PRs of the auto
merge lane that the final review approved and that are green, then implements status:ready
issues with headless Claude Code, up to parallelism at once (one per ticket lane, see
runner_steps.start_ticket_lanes), on the model backend each one's quality floor allows (see
backends.py and docs/backends.md), and tests each result (tgma/test commit status). An issue
waits while any of its dependencies is open, or while it risks a conflict with work in
progress or in review. It never merges a PR that changes a sensitive path (see
sensitive_changes.py), except in the auto lane, where autoMerge.excludedPaths of
.tgma/config.json can narrow them, and has each such PR checked by the tgma:security agent
(see security_review.py). Only text written by the repository's owner, members and
collaborators reaches the implementer. After a merge, it merges the base branch into the
accepted, auto lane and conflicting PRs still in review, without Claude. It shows a Windows toast when it starts its first
ticket and when it stops (see runner_notifications.py).

Meant to be started by the OS scheduler (see register_runner.py), but it can be run by
hand. It keeps the PC awake while it runs, and at the end lets its scheduled task wake the
PC only if work remains. Reads <project>/.tgma/config.json. Writes logs and status.json
(read by status tools such as the tray icon) to <project>/.tgma/state/.
When the quota is reached and resets within 5 hours, the script waits for the reset and
goes on. The script stops when:
- the pause flag <project>/.tgma/state/pause exists (checked at start, between tickets and
  during a quota wait: delete the file to resume). The drain flag beside it (state/drain)
  starts nothing new and ends in that pause (docs/runner.md#drain);
- no ready issue without an open dependency or a conflict risk is left;
- the Claude quota is reached and its reset is further away or unknown (until a known
  reset, every new start exits at once);
- the time window ends;
- the user is active in Claude (their quota is protected);
- --max-tickets is reached.
This file keeps the command line and the main loop. The rest is in the runner modules it
imports (see docs/runner.md#modules-of-the-runner); the values of the run that they all
read are in runner_state.py.

  --project-dir           Root of the project's main checkout.
  --claude-config-dir     Sets CLAUDE_CONFIG_DIR for the run and what it starts (the Windows
                          task, which carries no environment of its own).
  --max-tickets           Stop after this many tickets. 0 means no limit.
  --dry-run               Show what would be done, without running Claude or changing
                          GitHub. The ticket file of the next issue is still written.
  --ignore-user-activity  Do not pause when the user is active in Claude.
  --lane                  Run as ticket lane <n> (2 or more) of the main run, which starts
                          lanes 2 to parallelism itself (runner_steps.start_ticket_lanes):
                          tickets, final reviews and serialized merges, with its own lock, log tag and
                          status entry. The main run handles security and cross-review
                          catch-up, counters and designer steps. Not for hand use.
  --maintenance           Run as maintenance lane <n> (1 or more) of the main run, which
                          starts it (runner_steps.start_maintenance_lanes): only the due
                          improver, gardener, designer and playtester, one after the other
                          (runner_steps.invoke_maintenance_lane), with its own lock, log tag
                          and status entry. Not for hand use.
"""
import kit

import argparse
import datetime
import hashlib
import os
import shutil
import subprocess
import sys
import time
import traceback

import agent_counters
import backends
import block_triage
import check_tgma_plugin
import cross_review
import designer_run
import final_review
import gardener_run
import git_repair
import improver
import pause_flag
import playtester_run
import ps_compat
import runner_environment
import runner_merge
import runner_native
import runner_notifications
import runner_proposals
import runner_queue
import runner_quota_sleep
import runner_self_update
import runner_state
import runner_status
import runner_steps
import runner_test_check
import runner_secrets
import runner_ticket_run
import runner_ticket_setup
import security_review
import security_sweep
import start_tray

# The byte of the lock file that a run locks: far past the PID, which stays readable.
_LOCK_OFFSET = 1048576


class LockHeld(Exception):
    """Another run holds the lock file."""


def _text(value):
    return '' if value is None else str(value)


def get_scripts_hash():
    """One hash for every Python script of the scripts folder: runner.py, the modules it
    imports and the scripts it runs. Taken once at the start, compared between tickets
    (invoke_main): a merge that changes one of them hands the run over to a fresh
    process."""
    root = runner_state.SCRIPTS_DIR
    files = []
    for folder, _folders, names in os.walk(root):
        for name in names:
            if name.lower().endswith('.py'):
                path = os.path.join(folder, name)
                files.append((os.path.relpath(path, root), path))
    lines = []
    for name, path in sorted(files):
        with open(path, 'rb') as stream:
            lines.append('{} {}'.format(name, hashlib.sha256(stream.read()).hexdigest().upper()))
    return '\n'.join(lines)


def get_start_scripts_digest():
    """The hash of the scripts this run started on, short enough for an environment variable.
    '' when it is unknown."""
    start = runner_state.START_SCRIPTS_HASH
    return hashlib.sha256(start.encode('utf-8')).hexdigest() if start else ''


def test_scripts_changed():
    """True when the runner scripts are no longer those this run started on. A hash that
    cannot be computed only warns, and counts as unchanged."""
    if not runner_state.START_SCRIPTS_HASH:
        return False
    try:
        return get_scripts_hash() != runner_state.START_SCRIPTS_HASH
    except Exception as error:
        runner_status.write_log('Warning: could not hash the runner scripts: {}'.format(error))
        return False


def start_hand_over():
    """The run (the main run or a lane) takes no more work and ends. The main run then starts
    a fresh runner (end of run())."""
    slot = runner_state.SLOT
    runner_status.write_log('The runner scripts changed since this run started: handing over to a fresh runner.')
    runner_status.set_lane_reason('restarting on the updated scripts')
    runner_status.set_agent_status(slot['role'], 'idle', 'Restarting on the updated scripts')
    slot['summary']['reason'] = 'restarted on the updated scripts'
    runner_state.RESTART_RUNNER = True


def invoke_tray_check(start_script=None):
    """Linux and macOS: brings back the tray if it is set to start at logon but is not running (it can
    exit at login or mid-run). Not while paused: the tray's Quit leaves a pause, which the tray
    lifts when it starts. Cheap, silent when there is nothing to do.
    'start_script' replaces start_tray.py by another script (for tests)."""
    if os.name == 'nt' or runner_state.DRY_RUN or pause_flag.test_pause_flag(runner_state.PAUSE_FILE):
        return
    try:
        if start_script:
            lines = kit.run([sys.executable, start_script, '--project-dir', runner_state.PROJECT_DIR, '--if-at-logon'],
                            check=True).lines
        else:
            lines = start_tray.start_tray(runner_state.PROJECT_DIR, False, True)
        for line in lines:
            runner_status.write_log('Tray: {}'.format(line))
    except Exception as error:
        runner_status.write_log('Warning: could not start the tray: {}'.format(error))


def test_command(name=''):
    """True when the command is on PATH."""
    return bool(shutil.which(name))


def _sleep(seconds):
    """The pause after a transient GitHub error. Tests replace it."""
    time.sleep(seconds)


def invoke_main():
    slot = runner_state.SLOT
    summary = slot['summary']
    worker_run = runner_state.WORKER_RUN
    dry_run = runner_state.DRY_RUN
    max_tickets = runner_state.MAX_TICKETS
    get_opt = runner_native.get_opt
    for command in ('git', 'gh', 'claude'):
        if not test_command(command):
            raise kit.KitError('{} not found on PATH.'.format(command))
    if not worker_run and not test_command('agy'):
        runner_status.write_log('Note: agy not found on PATH: implementers cannot generate images with agy (install the Antigravity CLI to enable it).')
    if not worker_run:
        try:
            agent_counters.test_trigger_config()
        except Exception as error:
            runner_status.write_log('Warning: could not check the triggers config: {}'.format(error))
    # An expired timed pause is deleted at the start (the main run logs it).
    expired = pause_flag.remove_expired_pause_flag(runner_state.PAUSE_FILE)
    if expired and not worker_run:
        runner_status.write_log(expired)
    # Before the merge step: a paused runner does no work at all. The pause flag comes before
    # the quota.
    if runner_status.test_paused():
        runner_status.set_paused_status()
        return
    # Before any step adds a label: the kit labels added to labels.json after onboarding exist.
    if not worker_run and not dry_run:
        runner_native.sync_kit_labels()
    # The items that need you are shown at each start until you resolve them.
    if not worker_run and not dry_run:
        block_triage.send_needs_human_notification()
    # A ticket blocked by a bug of the kit goes back to ready once that bug is closed. Before
    # the quota check, which ends the start: this step calls no model.
    if not worker_run and not dry_run:
        block_triage.invoke_blocked_dependents_step()
    # Before a reset, no ticket is touched, not even by the merge step. With several backends,
    # only when none of them can work.
    if not backends.test_any_backend_free(ignore_user=True):
        reset = backends.get_backend_wait()
        # Here and at the time window below, no lane starts: each one gets the reason.
        runner_steps.set_free_lane_reasons(runner_quota_sleep.format_quota_reason(
            reset + datetime.timedelta(minutes=1)) if reset else 'no model backend is available')
        if reset:
            runner_quota_sleep.set_quota_status(reset + datetime.timedelta(minutes=1))
            runner_status.write_log('Quota reached{}: nothing to do before the reset at {}.'.format(
                backends.get_wait_note(), reset.astimezone().strftime('%Y-%m-%d %H:%M')))
        else:
            runner_status.set_agent_status(slot['role'], 'paused', 'No model backend is available')
            runner_status.write_log('No model backend is available: check the backends of .tgma/config.json and '
                                    'their keys (see docs/requirements.md of the tgma repository).')
        return
    # A ticket left in progress by a dead run goes back to ready (a slot's live claim stays).
    if not worker_run and not dry_run:
        runner_queue.invoke_in_progress_recovery_step()
    # A blocked ticket never stays without a runner bug or needs:human (after the quota check:
    # the triage may call the model).
    if not worker_run and not dry_run:
        block_triage.invoke_blocked_orphans_step()
    if not runner_environment.test_in_window():
        runner_steps.invoke_counter_step()
        runner_steps.set_free_lane_reasons(runner_steps.REASON_WINDOW)
        runner_status.set_agent_status(slot['role'], 'paused', 'Outside the time window')
        runner_status.write_log('Outside the time window.')
        return
    try:
        runner_environment.test_toolchain()
    except Exception as error:
        runner_status.write_log('Warning: could not check the toolchain commands: {}'.format(error))
    # A maintenance lane runs the due periodic agents in sequence, and no ticket.
    if runner_state.MAINTENANCE_ID:
        runner_steps.invoke_maintenance_lane()
        return
    # The main run catches up on shared checks before the ticket lanes start.
    if not worker_run and not runner_steps.invoke_review_steps():
        return
    # The other ticket lanes start before final reviews so they can share these jobs.
    if not worker_run:
        runner_steps.start_ticket_lanes()

    count = 0
    transient_runs = 0
    first_pass = True
    while True:
        # Every pass, so that the merges above and the last ticket are counted.
        runner_steps.invoke_counter_step()
        invoke_tray_check()
        # The due periodic agents start on a maintenance lane, beside the tickets.
        if not worker_run:
            runner_steps.start_maintenance_lanes()
        # A needs:human label removed on GitHub leaves the tray without a restart.
        if not worker_run and not dry_run:
            block_triage.update_needs_human()
        # A bug closed during a long run frees its tickets at the next pass.
        if not worker_run and not dry_run:
            block_triage.invoke_blocked_dependents_step()
            runner_proposals.invoke_kept_proposals_step()
        if runner_status.test_paused():
            runner_status.set_paused_status()
            summary['reason'] = 'paused'
            break
        # A git command of the last pass found objects that are lost (every lane stops).
        git_repair.stop_on_missing()
        if max_tickets > 0 and count >= max_tickets:
            runner_status.set_lane_reason('ticket limit reached')
            runner_status.set_agent_status(slot['role'], 'idle', 'Stopped after {} ticket(s)'.format(count))
            runner_status.write_log('Reached -MaxTickets {}.'.format(max_tickets))
            summary['reason'] = 'ticket limit reached'
            break
        # Between two passes (the start already updated before the first): what was merged
        # since the run started. Changed scripts then hand over below.
        if not first_pass:
            runner_self_update.update_between_passes()
        first_pass = False
        # Between tickets only, never during one: no ticket starts on scripts older than main.
        if test_scripts_changed():
            start_hand_over()
            if max_tickets > 0:
                runner_state.RESTART_MAX_TICKETS = max_tickets - count
            break
        gh_waits = runner_native.GH_WAITS
        if not runner_environment.test_in_window():
            runner_status.set_lane_reason(runner_steps.REASON_WINDOW)
            runner_status.set_agent_status(slot['role'], 'paused', 'Time window ended')
            runner_status.write_log('Time window ended.')
            summary['reason'] = 'time window ended'
            break
        # Your own sessions hold the subscription only: an API backend goes on.
        if runner_environment.test_user_active() and not backends.test_any_backend_free():
            runner_steps.set_user_active_stop()
            break
        # A free lane takes, in order: the merge train (with the base update of the open PRs),
        # a conflict resolution with the base, a cross-review, a final review, a security
        # review, then an iteration and last a new ticket (get_next_issue orders those two).
        # Each runs on this slot, while the other slots can pick independent work.
        if runner_steps.invoke_lane_merge_step() > 0:
            continue
        if not runner_steps.test_conflict_iteration_next():
            if not dry_run and cross_review.invoke_cross_review_step(max_reviews=1) == 'worked':
                continue
            if final_review.invoke_final_step(max_reviews=1) == 'worked':
                continue
            if not dry_run and security_review.invoke_security_step(max_reviews=1) == 'worked':
                continue
        next = runner_queue.get_next_issue(route=True)
        # No agent session without the GitHub quota to record its result. After a wait for the
        # GitHub limit (here or in a call of the pick), the checks above are old: check again.
        if next and not dry_run:
            runner_native.wait_gh_quota()
        if runner_native.GH_WAITS != gh_waits:
            continue
        if not next and runner_queue.ROUTING_BLOCKED:
            # Ready tickets wait for a backend at their floor.
            subscription = [backend for backend in ps_compat.as_list(backends.get_backends())
                            if ps_compat.same_text(get_opt(backend, 'kind'), 'subscription')]
            if (runner_environment.test_user_active() and subscription
                    and backends.test_backend_free(subscription[0], ignore_user=True)):
                runner_steps.set_user_active_stop()
                break
            summary['reason'] = 'quota reached'
            if runner_steps.invoke_backend_wait(count):
                continue
            break
        if not next:
            runner_status.set_lane_reason(runner_queue.get_idle_reason())
            runner_status.set_agent_status(slot['role'], 'idle', runner_queue.get_no_ticket_summary())
            if worker_run and not dry_run and not max_tickets and runner_steps.test_other_implementer_working():
                _sleep(60)
                continue
            held = runner_queue.OPEN_PRS_WAIT
            runner_status.write_log('No ready issue. {}.'.format(held) if held else 'No ready issue.')
            summary['reason'] = 'no ready ticket left'
            break
        issue = next['issue']
        number = ps_compat.to_int(get_opt(issue, 'number'))
        title = ps_compat.to_text(get_opt(issue, 'title'))
        backend_name = _text(get_opt(next.get('backend'), 'name'))
        if dry_run:
            runner_queue.write_ticket_file(number, runner_queue.get_ticket_pr(number))
            runner_notifications.send_notification('start', 'started #{} {}'.format(number, title))
            runner_status.set_agent_status(slot['role'], 'idle', 'Dry run: next is #{}'.format(number))
            runner_status.write_log('Dry run: would implement #{} {} on {} (floor {}), from and into {}'.format(
                ps_compat.to_text(get_opt(issue, 'number')), title, backend_name,
                _text(next.get('floor')), _text(next.get('base'))))
            break
        # The designer comes before a fresh ticket when the scheduler says so; one periodic
        # agent at most between two tickets (with maintenanceLanes 0; else only the designer
        # propose mode and the security sweep). The main run only.
        if not worker_run:
            runner_steps.invoke_scheduler_step(next)
        # Taken by another run since the list was read: the next pass skips it.
        if not runner_queue.request_issue_claim(number, backend_name, next.get('floor'), next.get('base')):
            runner_status.write_log('Issue #{}: claimed by another run, skipped.'.format(number))
            continue
        if not summary['started']:
            summary['started'] = True
            runner_notifications.send_notification('start', 'started #{} {}'.format(number, title))
        ticket_start = time.monotonic()
        keep_claim = False
        try:
            try:
                outcome = runner_ticket_run.invoke_ticket(issue, next.get('backend'), next.get('base'))
                runner_status.set_agent_last_run(slot['role'], number, outcome, slot['stats'],
                                                 time.monotonic() - ticket_start, slot['log_path'])
            except Exception as error:
                message = str(error)
                if runner_native.GH_WAIT_PAUSED:
                    # The pause flag ended a GitHub rate limit wait: nothing failed. The claim of
                    # this dead run sends the ticket back to ready at the next start.
                    runner_status.write_log('Issue #{}: stopped during the GitHub API rate limit wait.'.format(number))
                    keep_claim = True
                    runner_status.set_paused_status()
                    summary['reason'] = 'paused'
                    break
                if runner_native.test_gh_transient_error(message):
                    transient_runs += 1
                    if transient_runs <= runner_state.TRANSIENT_RUNS_MAX:
                        # A GitHub outage of a few minutes (a delivery step failed after its retries):
                        # the work is fine. Back to ready, taken again after a pause; no block, no bug.
                        runner_status.write_log('Issue #{}: transient GitHub error, the ticket is taken again later: {}'.format(
                            number, block_triage.limit_one_line(message, 300)))
                        try:
                            runner_native.set_issue_status(number, 'status:ready')
                        except Exception as failure:
                            runner_status.write_log('Issue #{}: could not set status:ready ({}): the recovery of in-progress '
                                                    'tickets does it at the next start.'.format(number, failure))
                        _sleep(runner_state.TRANSIENT_ERROR_PAUSE_SECONDS)
                        continue
                # Systemic problems (auth, network, git state) would fail every ticket: stop.
                runner_status.write_log('Issue #{}: runner error: {}'.format(number, message))
                try:
                    runner_native.set_issue_status(number, 'status:blocked')
                    runner_native.add_issue_comment(
                        number, 'tgma runner: internal error, see `.tgma/state/runner.log`.\n\n```text\n{}\n```'.format(
                            runner_ticket_setup.get_excerpt(block_triage.mask_published_text(message))))
                except Exception as failure:
                    runner_status.write_log('Could not mark #{} as blocked: {}'.format(number, failure))
                block_triage.invoke_block_triage('runner', number, 'Runner internal error: {}'.format(message))
                # A quota or rate limit error is gone at the next start: the tray stops being red then.
                runner_status.set_agent_status(slot['role'], 'stopped', 'Runner error on #{}'.format(number),
                                               transient=bool(runner_quota_sleep.test_quota_message(message)))
                runner_status.set_agent_last_run(slot['role'], number, 'error', slot['stats'],
                                                 time.monotonic() - ticket_start, slot['log_path'])
                summary['blocked'] += 1
                runner_notifications.set_run_crash('error on #{}'.format(number), message)
                break
        finally:
            if not keep_claim:
                runner_queue.remove_issue_claim(number)
        count += 1
        transient_runs = 0
        # A ticket ran: the next periodic agent may go before the next one.
        runner_status.PERIODIC_SINCE_TICKET = False
        if ps_compat.same_text(outcome, 'auth'):
            # Every next ticket would fail the same way: stop, and let the next start retry.
            message = 'Claude could not authenticate: sign in again (run claude, then /login). The next start retries.'
            runner_status.write_log(message)
            runner_status.set_agent_status(slot['role'], 'stopped', message)
            runner_notifications.set_run_crash('stopped', message)
            break
        if ps_compat.same_text(outcome, 'done'):
            summary['done'] += 1
        if ps_compat.same_text(outcome, 'blocked') or ps_compat.same_text(outcome, 'error'):
            summary['blocked'] += 1
        # The main run catches up on every cross-review and security review; a worker lane
        # takes one of each. All implementer lanes can then review a final diff or merge a ready PR,
        # even after their last ticket.
        no_capacity = outcome in ('quota', 'provider-error')
        if not no_capacity:
            cross_review.invoke_cross_review_step(max_reviews=1 if worker_run else 0)
            final_review.invoke_final_step(max_reviews=1)
            security_review.invoke_security_step(max_reviews=1 if worker_run else 0)
        runner_steps.invoke_lane_merge_step()
        if not worker_run:
            try:
                runner_merge.invoke_tracker_step()
            except Exception as error:
                runner_status.write_log('Warning: tracker step failed: {}'.format(error))
        if no_capacity:
            summary['reason'] = 'quota reached'
            # Another backend may take the next ticket at once. The pause flag is checked first.
            if not runner_status.test_paused() and backends.test_any_backend_free():
                continue
            if not runner_steps.invoke_backend_wait(count):
                break

    # The queue is done: the designer, if the queue needs it. Not after a stop for the quota,
    # the pause flag, the time window, your own activity or --max-tickets.
    if worker_run or runner_state.RESTART_RUNNER or runner_status.test_draining():
        return
    if dry_run:
        runner_steps.invoke_scheduler_step(None)
        playtester_run.invoke_playtester_step()
        gardener_run.invoke_gardener_step()
        security_sweep.invoke_security_sweep_step()
        if improver.test_improver_due():
            improver.invoke_improver_step()
        designer_run.invoke_designer_step()
    elif ps_compat.same_text(summary['reason'], 'no ready ticket left'):
        runner_steps.invoke_queue_end_steps()


def finish_drained_accept(project_dir, pr):
    """Run the accepted train for one PR only. Leave the pause file in place."""
    runner_state.configure(os.path.abspath(project_dir))
    runner_state.CONFIG = read_config(kit.config_path(project_dir))
    runner_state.SLOT = runner_status.new_run_slot(runner_status.MAIN_SLOT_ID)
    runner_state.DRAIN_ACCEPT = True
    try:
        while not runner_status.test_paused():
            with runner_steps.claim_merge_work() as claimed:
                if claimed:
                    runner_test_check.invoke_pr_check_step(only=pr)
                    if runner_status.test_paused():
                        break
                    merged = runner_merge.invoke_merge_step(only=pr)
                    if merged:
                        return {'ok': True, 'message': 'PR #{} merged. The runner remains paused.'.format(pr)}
                    if merged is not None:
                        break
            # External checks can outlast a pass. Release the lock between reads.
            time.sleep(15)
        return {'ok': True, 'message': 'PR #{} accepted but not merged. Check its status before resuming.'.format(pr)}
    finally:
        runner_state.DRAIN_ACCEPT = False


def open_run_lock(path=''):
    """Opens the lock file of a run and returns its descriptor, held open until the run
    ends: only one process at a time can hold it, and the OS frees it if that process dies,
    so a file left behind blocks nothing. Raises LockHeld when another run holds it.
    A byte far past the PID is locked, the same one as the PowerShell runner locks outside
    Windows, so the PID stays readable. On Windows the PowerShell runner opens the file for
    itself alone: opening it fails then. Outside Windows the lock belongs to the process,
    and closing any descriptor of the file drops it: nothing else in the run may open it."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, 0o666)
    except PermissionError:
        if os.name == 'nt':
            raise LockHeld()
        raise
    try:
        if os.name == 'nt':
            import msvcrt
            os.lseek(descriptor, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            os.lseek(descriptor, 0, os.SEEK_SET)
        else:
            import fcntl
            fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, _LOCK_OFFSET)
    except OSError:
        os.close(descriptor)
        raise LockHeld()
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def start_fresh_runner(arguments=None):
    """Runs a fresh runner in the foreground, with the output of this one, and returns its
    exit code."""
    return subprocess.call([sys.executable] + list(arguments or []), env=runner_secrets.runner_env())


def read_config(path=''):
    """.tgma/config.json as ConvertFrom-Json reads it. Raises when it is not JSON."""
    return ps_compat.parse_json(ps_compat.read_all_text(path))


def run():
    """One run of the runner, once runner_state is configured: the lock, the start steps,
    invoke_main, and the end steps. Returns the exit code."""
    project_dir = runner_state.PROJECT_DIR
    worker_run = runner_state.WORKER_RUN

    # The worker slot of this run: its status entry, log tag, summary and stats. Parallelism 1
    # has one slot; a lane run is the slot of its lane.
    slot_id = runner_status.MAIN_SLOT_ID
    if runner_state.LANE_ID:
        slot_id = str(runner_state.LANE_ID)
    slot = runner_status.new_run_slot(slot_id)
    runner_state.SLOT = slot
    # A maintenance lane runs no implementer: its entry is maintenance-<n>, outside the slots.
    if runner_state.MAINTENANCE_ID:
        slot['role'] = 'maintenance-{}'.format(runner_state.MAINTENANCE_ID)
        slot['log_tag'] = '[maintenance {}] '.format(runner_state.MAINTENANCE_ID)
    # This start of the runner, for agent_counters.test_agent_failed_this_start. Lanes keep
    # the main run's.
    if not worker_run:
        os.environ['TGMA_RUNNER_STARTED'] = kit.format_time()
    try:
        runner_state.START_SCRIPTS_HASH = get_scripts_hash()
    except Exception as error:
        runner_status.write_log(
            'Warning: could not hash the runner scripts, so a change of them will not restart the run: {}'.format(error))
    # A lane started on newer scripts than the main run (the checkout moved in between) keeps
    # the main run's digest, which equals no hash: it stops at its first check, as the main run does.
    main_digest = os.environ.pop('TGMA_MAIN_SCRIPTS', '')
    if worker_run and main_digest and get_start_scripts_digest() not in ('', main_digest):
        runner_state.START_SCRIPTS_HASH = main_digest

    # One lock per run kind: the main run and each lane run side by side, one start of each.
    # Only the main run starts lanes, so one runner per project still holds.
    if runner_state.LANE_ID:
        runner_state.LOCK_FILE = os.path.join(runner_state.STATE_DIR, 'runner-lane-{}.lock'.format(runner_state.LANE_ID))
    elif runner_state.MAINTENANCE_ID:
        runner_state.LOCK_FILE = os.path.join(
            runner_state.STATE_DIR, 'runner-maintenance-{}.lock'.format(runner_state.MAINTENANCE_ID))
    lock_file = runner_state.LOCK_FILE
    owns_lock = False
    lock = None

    # Everything that can fail is inside the try: the scheduled task drops the exit code, so
    # runner.log and status.json are where a failure shows.
    try:
        try:
            lock = open_run_lock(lock_file)
        except LockHeld:
            runner_status.write_log('Another run of this project holds the lock (.tgma/state/{}): this start exits.'.format(
                os.path.basename(lock_file)))
            return 0
        owns_lock = True
        os.ftruncate(lock, 0)
        os.lseek(lock, 0, os.SEEK_SET)
        os.write(lock, str(os.getpid()).encode('utf-8'))
        runner_status.write_log('Runner started for {}'.format(project_dir))
        # Before any child process: the tray, the agents, the toolchain lines.
        runner_secrets.hide_secrets(project_dir)
        invoke_tray_check()
        if not worker_run:
            try:
                profile_warning = check_tgma_plugin.get_profile_warning(project_dir)
                if profile_warning:
                    runner_status.write_log('Warning: {}'.format(profile_warning))
            except Exception as error:
                runner_status.write_log('Warning: could not check the Claude profile: {}'.format(error))
        runner_quota_sleep.set_keep_awake(True)
        config_path = kit.config_path(project_dir)
        if not os.path.exists(config_path):
            raise kit.KitError('No .tgma/config.json in {}.'.format(project_dir))
        runner_state.CONFIG = read_config(config_path)
        try:
            runner_environment.update_process_path()
        except Exception as error:
            runner_status.write_log('Warning: could not read PATH from the registry: {}'.format(error))
        if not worker_run and not runner_state.DRY_RUN and os.path.isdir(kit.project_path(project_dir, 'state', 'telemetry')):
            try:
                import telemetry_prune
                telemetry_prune.prune(project_dir)
            except Exception as error:
                runner_status.write_log('Warning: could not delete the old telemetry sessions: {}'.format(error))
        # Release telemetry (docs/telemetry.md): a script, so no agent holds the token. A failure only warns.
        if not worker_run and not runner_state.DRY_RUN and ps_compat.get_member(runner_state.CONFIG, 'telemetry') is not None:
            try:
                import runner_telemetry_fetch
                for line in runner_telemetry_fetch.fetch_telemetry(project_dir):
                    runner_status.write_log(line)
            except Exception as error:
                runner_status.write_log('Warning: telemetry fetch: {}'.format(error))
        # Before the first fetch, which an empty git object makes fail.
        if not worker_run and not runner_state.DRY_RUN:
            git_repair.invoke_start_step()
        # Self update (runner_self_update.py): if the pull changed the scripts, the run hands
        # over to a fresh runner before any work (end of this function).
        runner_state.RESTART_RUNNER = bool(runner_self_update.invoke_self_update())
        if not runner_state.RESTART_RUNNER:
            invoke_main()
    except Exception as error:
        if runner_native.GH_WAIT_PAUSED:
            # The pause flag ended a GitHub rate limit wait: a pause, not a crash.
            runner_status.write_log('Stopped during the GitHub API rate limit wait.')
            runner_status.set_paused_status()
        else:
            runner_status.write_log('Runner error: {}'.format(error))
            runner_notifications.set_run_crash('crashed', str(error))
            runner_status.set_agent_status(slot['role'], 'stopped', 'Runner error: {}'.format(error))
            raise
    finally:
        # Another runner's lock stays, and so do its wake and keep-awake settings.
        if owns_lock:
            has_config = ps_compat.is_true(runner_state.CONFIG)
            try:
                # The lanes end their ticket and stop on their own (pause flag, window, quota, no
                # ticket left, changed scripts). The lock is held until then: no second runner
                # starts lanes beside them.
                # Their last PRs then get the reviews and the auto merge of the main run.
                had_lanes = len(runner_steps.TICKET_LANES) > 0
                if not worker_run:
                    runner_steps.wait_ticket_lanes()
                if had_lanes and has_config and not runner_state.RESTART_RUNNER:
                    runner_steps.invoke_lanes_end_step()
                # Before the wake settings: a drained runner is paused and wakes nothing.
                if has_config and not worker_run and not runner_state.RESTART_RUNNER and not slot['summary']['crashed']:
                    runner_steps.invoke_drain_step()
                # Still awake here: these call GitHub. They need the config. A restart goes on
                # with the work: the fresh runner does them when it ends.
                if has_config and not worker_run and not runner_state.RESTART_RUNNER:
                    runner_quota_sleep.update_wake_to_run()
                    runner_quota_sleep.test_wake_timers()
                if not runner_state.RESTART_RUNNER:
                    runner_notifications.send_end_notification()
                    if has_config:
                        runner_notifications.send_your_turn_notification()
            finally:
                runner_quota_sleep.set_keep_awake(False)
                os.close(lock)
                try:
                    os.remove(lock_file)
                except OSError:
                    pass
                runner_status.write_log('Runner stopped.')

    # The exit code tells the main run that a ticket lane ended on an error
    # (runner_steps.wait_ticket_lanes): a crash, or a stop on an exhausted backend, whose
    # reset the main run may be unable to read.
    summary = slot['summary']
    if runner_state.LANE_ID and (summary['crashed'] or (
            ps_compat.same_text(summary['reason'], 'quota reached') and len(backends.EXHAUSTED_BACKENDS) > 0)):
        return 1

    # The lock is released: a fresh process of the same Python loads the changed scripts,
    # with the same arguments (--max-tickets lowered by the tickets already run). It runs in
    # the foreground, so the scheduler (task or systemd service) still sees one run, and a
    # systemd service does not kill it when this process ends. A lane only exits: the fresh
    # main run starts the lanes again.
    if runner_state.RESTART_RUNNER and not runner_state.LANE_ID and not runner_state.MAINTENANCE_ID:
        arguments = [os.path.join(runner_state.SCRIPTS_DIR, 'runner.py'), '--project-dir', project_dir]
        if runner_state.MAX_TICKETS > 0:
            arguments += ['--max-tickets', str(runner_state.RESTART_MAX_TICKETS)]
        if runner_state.DRY_RUN:
            arguments.append('--dry-run')
        if runner_state.IGNORE_USER_ACTIVITY:
            arguments.append('--ignore-user-activity')
        runner_status.write_log('Starting a fresh runner: {} {}'.format(sys.executable, ' '.join(arguments)))
        return start_fresh_runner(arguments)
    return 0


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The tgma unattended runner of one project.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--max-tickets', type=int, default=0)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--ignore-user-activity', action='store_true')
    parser.add_argument('--lane', type=int, default=0)
    parser.add_argument('--maintenance', type=int, default=0)
    parser.add_argument('--claude-config-dir')
    options = parser.parse_args(argv)
    if options.claude_config_dir:
        os.environ['CLAUDE_CONFIG_DIR'] = options.claude_config_dir
    try:
        project_dir = ps_compat.resolve_path(options.project_dir)
        runner_state.configure(project_dir, options.max_tickets, options.dry_run,
                               options.ignore_user_activity, options.lane, options.maintenance)
    except (FileNotFoundError, kit.KitError) as error:
        print(error, file=sys.stderr)
        return 1
    try:
        return run()
    except kit.KitError as error:
        # Logged by run, as every error: the message alone, as for any error meant for the user.
        print(error, file=sys.stderr)
        return 1
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == '__main__':
    sys.exit(main())
