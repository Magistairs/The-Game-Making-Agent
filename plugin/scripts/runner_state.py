"""The values of one runner run that every runner module reads: the project, its state
files, the options of the command line and the role of the run.

These were the script-level variables of the PowerShell runner, whose modules shared one
scope. Here they are the variables of this module: `runner.main()` calls `configure` once, before
anything else, and the modules read `runner_state.STATE_DIR`. A test calls
`support.KitTest.runner_project()`, which configures a temporary project and resets the
values when the test ends.

They are in their own module, not in runner.py: runner.py runs as `__main__`, so a module
that imported it would get a second copy with empty values.

A module that sets one of these writes `runner_state.NAME = value`, never
`from runner_state import NAME` (which copies the value at import time).
"""
import os

import kit
import trust

# Authors whose text may reach an agent (one list, in trust.py), and the mark the runner
# leaves where it removed the text of another author.
TRUSTED_ASSOCIATIONS = trust.TRUSTED_ASSOCIATIONS
UNTRUSTED_MARKER = '<!-- tgma:untrusted-author -->'
# GitHub API calls of each kind (REST core, GraphQL) that must be left before an agent
# session starts, to record its result (runner_native.wait_gh_quota).
GH_QUOTA_RESERVE = 200
# Pause after a ticket run failed on a transient GitHub error, before the next ticket.
TRANSIENT_ERROR_PAUSE_SECONDS = 60
# Such failures in a row before the runner stops as for any other error (an outage that lasts).
TRANSIENT_RUNS_MAX = 5

# The folder of the kit scripts.
SCRIPTS_DIR = kit.SCRIPTS_DIR

# Options of the command line.
PROJECT_DIR = None            # root of the project's main checkout, absolute
MAX_TICKETS = 0               # stop after this many tickets, 0 for no limit
DRY_RUN = False               # show what would be done, change nothing
IGNORE_USER_ACTIVITY = False  # do not pause when the user is active in Claude
# Lane 1 is the main run itself: 0 here, or the number (2 or more) of a ticket lane.
LANE_ID = 0
# 0, or the number (1 or more) of a maintenance lane.
MAINTENANCE_ID = 0
# A worker run is a ticket lane (implementation, final reviews and serialized merges)
# or a maintenance lane. The main run also coordinates security, cross-reviews and counters.
WORKER_RUN = False

# State files of the project, under <project>/.tgma/state.
STATE_DIR = None
LOG_DIR = None
RUNNER_LOG = None
STATUS_FILE = None
QUOTA_FILE = None
TICKETS_DIR = None
# While this file exists and has not expired, the runner starts no work (pause_flag.py).
PAUSE_FILE = None
# While this file exists, the runner finishes what is in flight and starts nothing new.
DRAIN_FILE = None
# The worktrees of the tickets: a folder next to the project, <project>.worktrees.
WORKTREES_ROOT = None
# Live claims of the tickets being worked on, one file per issue, shared by every run of
# the project (new_issue_claim).
CLAIMS_DIR = None
# The tickets the overlap rule holds back, one file per issue (get_ticket_holds).
HOLDS_DIR = None
TOOL_HOLDS_DIR = None
# Held by the run while it lives (runner.py).
LOCK_FILE = None

# .tgma/config.json as a dict, read by runner.main().
DRAIN_ACCEPT = False
CONFIG = None
# The worker slot of this run (runner_status.new_run_slot): its status entry, log tag,
# summary and stats.
SLOT = None

# Self-update: the hash of the kit scripts when the run started, and whether the run must
# end and start again on the new scripts (runner_self_update.py).
START_SCRIPTS_HASH = ''
RESTART_RUNNER = False
RESTART_MAX_TICKETS = 0


def configure(project_dir, max_tickets=0, dry_run=False, ignore_user_activity=False, lane=0, maintenance=0):
    """Sets the values of a run from the options of the command line, and creates the log
    folder. Raises kit.KitError for a lane or maintenance number that cannot be."""
    global PROJECT_DIR, MAX_TICKETS, DRY_RUN, IGNORE_USER_ACTIVITY, LANE_ID, MAINTENANCE_ID, WORKER_RUN
    global STATE_DIR, LOG_DIR, RUNNER_LOG, STATUS_FILE, QUOTA_FILE, TICKETS_DIR, PAUSE_FILE, DRAIN_FILE
    global WORKTREES_ROOT, CLAIMS_DIR, HOLDS_DIR, TOOL_HOLDS_DIR, LOCK_FILE, CONFIG, SLOT
    global START_SCRIPTS_HASH, RESTART_RUNNER, RESTART_MAX_TICKETS
    if lane != 0 and lane < 2:
        raise kit.KitError('--lane {}: a lane is 2 or more.'.format(lane))
    if maintenance < 0 or (maintenance > 0 and lane):
        raise kit.KitError('--maintenance {}: a maintenance lane is 1 or more, and never a ticket lane.'.format(maintenance))
    PROJECT_DIR = os.path.realpath(project_dir)
    MAX_TICKETS = max_tickets
    DRY_RUN = bool(dry_run)
    IGNORE_USER_ACTIVITY = bool(ignore_user_activity)
    LANE_ID = lane
    MAINTENANCE_ID = maintenance
    WORKER_RUN = bool(lane or maintenance)
    STATE_DIR = kit.state_dir(PROJECT_DIR)
    LOG_DIR = os.path.join(STATE_DIR, 'logs')
    os.makedirs(LOG_DIR, exist_ok=True)
    RUNNER_LOG = os.path.join(STATE_DIR, 'runner.log')
    STATUS_FILE = os.path.join(STATE_DIR, 'status.json')
    QUOTA_FILE = os.path.join(STATE_DIR, 'quota-reset.txt')
    TICKETS_DIR = os.path.join(STATE_DIR, 'tickets')
    PAUSE_FILE = os.path.join(STATE_DIR, 'pause')
    DRAIN_FILE = os.path.join(STATE_DIR, 'drain')
    WORKTREES_ROOT = os.path.join(os.path.dirname(PROJECT_DIR), os.path.basename(PROJECT_DIR) + '.worktrees')
    CLAIMS_DIR = os.path.join(STATE_DIR, 'claims')
    HOLDS_DIR = os.path.join(STATE_DIR, 'holds')
    TOOL_HOLDS_DIR = os.path.join(STATE_DIR, 'tool-holds')
    LOCK_FILE = os.path.join(STATE_DIR, 'runner.lock')
    CONFIG = None
    SLOT = None
    START_SCRIPTS_HASH = ''
    RESTART_RUNNER = False
    RESTART_MAX_TICKETS = max_tickets


def reset():
    """Back to the values of a module that was just imported: no run is configured."""
    global PROJECT_DIR, MAX_TICKETS, DRY_RUN, IGNORE_USER_ACTIVITY, LANE_ID, MAINTENANCE_ID, WORKER_RUN
    global STATE_DIR, LOG_DIR, RUNNER_LOG, STATUS_FILE, QUOTA_FILE, TICKETS_DIR, PAUSE_FILE, DRAIN_FILE
    global WORKTREES_ROOT, CLAIMS_DIR, HOLDS_DIR, TOOL_HOLDS_DIR, LOCK_FILE, CONFIG, SLOT
    global START_SCRIPTS_HASH, RESTART_RUNNER, RESTART_MAX_TICKETS
    PROJECT_DIR = STATE_DIR = LOG_DIR = RUNNER_LOG = STATUS_FILE = QUOTA_FILE = None
    TICKETS_DIR = PAUSE_FILE = DRAIN_FILE = WORKTREES_ROOT = CLAIMS_DIR = HOLDS_DIR = TOOL_HOLDS_DIR = LOCK_FILE = None
    CONFIG = SLOT = None
    MAX_TICKETS = LANE_ID = MAINTENANCE_ID = RESTART_MAX_TICKETS = 0
    DRY_RUN = IGNORE_USER_ACTIVITY = WORKER_RUN = RESTART_RUNNER = False
    START_SCRIPTS_HASH = ''
