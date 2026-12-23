"""Pauses the runner of a project with an owner, a reason and a duration.

Writes <project_dir>/.tgma/state/pause as JSON {by, reason, until}. An agent or a skill
always passes --minutes: the pause expires on its own, so a dead or idle session cannot
leave the project paused. Only --by human may omit it (an indefinite pause). An agent's pause
never shortens somebody else's: one without an end, or that ends later, is kept. Resume early
by deleting the file, an agent only when the pause is its own. See docs/runner.md (Pause flag).

Example:
    python3 plugin/scripts/pause_runner.py --by present --reason 'rate limit fix' --minutes 90
"""
import kit

import argparse
import datetime
import os
import sys

import pause_flag


def _outlasts(current, by, minutes):
    """True if the current pause must stay: it is another owner's, and it has no end or ends
    later than a pause of 'minutes' from now. The human's own request always applies."""
    if not current or minutes <= 0 or by.lower() in ('human', current['by'].lower()):
        return False
    return current['left'] is None or current['left'] > datetime.timedelta(minutes=minutes)


def pause_runner(project_dir, by, reason='', minutes=0):
    """Sets the pause flag and returns the line that the command prints."""
    flag = kit.project_path(project_dir, 'state', 'pause')
    current = pause_flag.get_pause_flag(flag)
    if _outlasts(current, by, minutes):
        text = pause_flag.format_pause_text(current) or 'by the human'
        return 'Already paused: {}. This pause is kept, it lasts longer.'.format(text)
    pause_flag.set_pause_flag(flag, by, reason, minutes)
    return 'Paused: {}'.format(pause_flag.format_pause_text(pause_flag.get_pause_flag(flag)))


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project-dir', default=os.getcwd())
    parser.add_argument('--by', required=True)
    parser.add_argument('--reason', default='')
    parser.add_argument('--minutes', type=int, default=0)
    options = parser.parse_args(argv)
    try:
        print(pause_runner(options.project_dir, options.by, options.reason, options.minutes))
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
