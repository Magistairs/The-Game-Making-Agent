"""Prints how the surfaces of the kit (dashboard, tray, skills) were used over N days.

Reads .tgma/state/usage.jsonl (see usage_log.py). One line per surface, then one per
action with its count and last use. A surface with no use is said so, or since when it
is measured if the log is younger than the period or missing.

--project-dir  Root of the project. Default: the current folder.
--days         Period, in days. Default 30.
"""
import kit

import argparse
import os
import sys

import usage_lib


def usage_summary(project_dir, days=30):
    """The lines that the command prints."""
    return usage_lib.get_usage_summary_lines(project_dir, days)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--project-dir', default=os.getcwd())
    parser.add_argument('--days', type=int, default=30)
    options = parser.parse_args(argv)
    for line in usage_summary(options.project_dir, options.days):
        print(line)
    return 0


if __name__ == '__main__':
    sys.exit(main())
