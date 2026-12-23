# Built with TGMA

[Back to the README](../README.md)

TGMA uses its own workflow to develop the kit and its two companion plugins, Art and Audio. Tickets, reviews, tests, maintenance and merges follow the same process as in a game project.

The charts below are real data of these three repositories, from 12 December through 22 December 2026. They were taken on 22 December at 16:17, so that day is not complete. The counts include human decisions and agent work.

## Pull requests and issues

| GitHub activity | Count |
|---|---:|
| Pull requests merged | 1,020 |
| Issues opened | 1,261 |
| Issues closed | 1,243 |

![Pull requests merged per day in the three TGMA repositories, 12 to 22 December 2026, 1,020 in total with a peak of 175 on 14 December, then issues opened and closed per day, 1,261 opened and 1,243 closed. 22 December is still in progress.](readme/activity.png)

## Time to close

Half of all pull requests opened were merged within 1.6 hours, and half of all issues opened were closed within 8.2 hours. After one day, 86% of the pull requests were merged and 67% of the issues were closed.

![Share of issues closed and pull requests merged within 1 hour, 6 hours, 1 day, 2 days and 7 days, in the three TGMA repositories, 12 to 22 December 2026. Pull requests: 39%, 68%, 86%, 93% and 95%. Issues: 22%, 45%, 67%, 76% and 90%.](readme/time-to-close.png)

The time runs from the opening of the issue or pull request. It includes the waits: for a decision, for another ticket, or for the runner to be free. One that is still open counts in the total.

## Security checks

Before a merge, a security agent reads each change that touches a sensitive file, such as a script or a permission. It sent the change back in 414 of 1,623 checks, which is 26%.

![Security checks per day in the three TGMA repositories, 12 to 22 December 2026: 1,209 passed and 414 sent the pull request back. The peak is 13 December, with 361 passed and 148 sent back.](readme/security-checks.png)

A pull request is checked again after each fix, so it can count more than once.

## See for yourself

The core kit's public repository contains release snapshots, so its history represents published versions. The companion repositories have public issue and pull-request histories of their own.

- [TGMA Art pull requests](https://github.com/Magistairs/The-Game-Making-Agent-Art/pulls?q=is%3Apr+is%3Amerged) · [Issues](https://github.com/Magistairs/The-Game-Making-Agent-Art/issues?q=is%3Aissue)
- [TGMA Audio pull requests](https://github.com/Magistairs/The-Game-Making-Agent-Audio/pulls?q=is%3Apr+is%3Amerged) · [Issues](https://github.com/Magistairs/The-Game-Making-Agent-Audio/issues?q=is%3Aissue)
