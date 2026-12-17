# 9. tickets

**CI workflow** (`ci` is `actions`; new and existing projects). Also file one ticket that adds
a workflow under `.github/workflows/`, unless one already meets all of this:

- its only triggers are `pull_request` and `push` to the base branch, never
  `pull_request_target`;
- it runs `toolchain.install` (when set), then `toolchain.test`, on each operating system the
  stack document supports (a document that lists none: ask the user and add them to it);
- every job runs on a GitHub-hosted runner (`runs-on: ubuntu-latest`, `windows-latest` or
  `macos-latest`), never a `self-hosted` one;
- `permissions: contents: read` and no secrets;
- every action is pinned to a full commit SHA
  (`gh api repos/<owner>/<action>/commits/<tag> --jq .sha`).

Adding the file is a human step: no agent, this session included, pushes a file under
`.github/workflows/`, and never ask the user to widen the `gh` token for it. Write the whole
workflow file in the ticket body, show it to the user, and tell them to add it by hand on a
new branch (their own commit, or the GitHub web UI) with a pull request that says
`Closes #<ticket>`, which they merge themselves. The ticket names that step and stays
`status:accepted`, never `status:ready` (item 4 below included). On a new project it is a
sub-issue of the epic below, with `Depends on #<scaffold>.`: they add the file once the
scaffold is merged.

**Files under `.claude/`** (new and existing projects). Unattended runs cannot write there: a
task whose files are under `.claude/` is never `status:ready` (item 4 and the existing
project's offer below included). It stays `status:accepted`, the user is told the change is
theirs (or for an interactive session), and the part that stands without it is split off as
`ready`.

**Existing project.** If the base branch already has code (`git ls-files` shows source
files beyond docs and config), skip items 1 to 4 below (no new-milestone epic, no scaffold
task) and adopt the backlog instead:

- **Triage.** Run the *Untriaged issues* pass of the `triage` skill over every open issue
  without a `status:*` label, so each gets a `status:*` and a `type:*`. Offer to mark at least
  one small, well-specified issue `status:ready`, and apply it if the user agrees.
- **Current milestone.** Ask the user for it, offering the one the design docs or roadmap
  name, never an invented one. Record it as `Current milestone: <name>` in the design doc,
  where the designer reads it (through a PR if `main` is already on GitHub).
- **Audit of its instructions.** If the project had its own `CLAUDE.md` or `.claude/` files
  before this onboarding (what step 8 wrote does not count), run
  `python3 "${CLAUDE_SKILL_DIR}/../../scripts/improver_inputs.py" --project-dir . --audit-due`
  and say that the next improver run checks all of them once against the kit's workflow: it
  proposes the fixes in a PR, and a ticket where the user has to choose. Only files committed
  to the base branch are checked: name the others to the user.
- Then go on with items 5 to 8; `phase` stays as it is.

On a new project, do items 1 to 8 as below. Items 1 to 4 create the **first milestone as an
epic** with the `ticket` skill format, each task small enough for one unattended run:

1. The epic: one issue titled after the milestone, `status:accepted`, with the goal, a task
   list and a `## Exit criteria` section of 3 to 6 items, each falsifiable by a playtest or
   a test run (a number or a yes/no, never "fun" or "polished"). With `toolchain.balance`
   set, write a numeric item as backticked comparisons (`` `metric >= 9` ``), see the
   docstring of `balance_measure.py` in the kit's scripts. Write each item as a
   checkbox, and start one that only the owner can check (how it feels, a real device) with
   `(human)`: `- [ ] (human) <criterion>`. The epic is never worked on itself, only split.
2. Each task is a sub-issue in the `ticket` format, body starting with `Part of #<epic>.`.
   Link it: `gh api repos/{owner}/{repo}/issues/<n> --jq .id`, then
   `gh api -X POST repos/{owner}/{repo}/issues/<epic>/sub_issues -F sub_issue_id=<id>`; if
   that fails, keep the line and the epic's task list, and tell the user. The first task is
   always the scaffold: the chosen stack, an empty game loop that draws a frame (a `tool`:
   the minimal runnable skeleton), the toolchain commands working, the stack document's
   rules followed, and any Smart App Control stub of step 6 kept in its acceptance criteria,
   with a check that fails if a `stubs/*/package.json` has any field besides `name`,
   `version` and `private` or a stub folder holds any other file.
3. Order: a `Depends on #N.` line in each task that follows another, right after its
   `Part of #<epic>.` line (what the runner reads). Also try GitHub's blocked-by relation,
   `gh api -X POST repos/{owner}/{repo}/issues/<n>/dependencies/blocked_by -F issue_id=<id of the blocker>`,
   and on failure keep the lines alone without telling the user.
4. Once the user approves the tasks, mark every approved, single-run task `status:ready`, not
   only the first of a chain (the runner skips a blocked one). Keep `status:accepted` for a
   task that still needs splitting, a new dependency not yet on the base branch or a plugin
   step that is the human's (see the `ticket` skill), or has `Needs tech guidance`; a task with an open design topic is `status:discuss`.
5. Create the tickets of the design topics (see [step 5](step-5-definition.md)):
   `status:accepted` + `scope:core` for decided ones, `status:discuss` for open ones.
6. Run the `tgma:designer` agent once with the prompt `MODE: propose`. It runs no `gh`, so
   first write `.tgma/state/designer/issues-open.json` (the open issues, after triage on an
   existing project, as an array of `number`, `title`, `labels`, `body`) and
   `.tgma/state/designer/issues-refused.json` (`[]` on a new project, else the issues closed
   as not planned with `number`, `title`, `start` of the body), write to
   `.tgma/state/designer/open-files.txt` what
   `python3 "${CLAUDE_SKILL_DIR}/../../scripts/ticket_overlap.py" --project-dir .` prints, and
   create `.tgma/state/designer/proposals/`. Show the user the proposal files it writes, then
   file each `<short-name>.md` (skip `issue-<n>.md`): title from line 1 `# <title>`; an
   optional `Type: feature` or `Type: tweak` line gives `type:feature` or `type:tweak` (any
   other value ignored); an optional next line `Status: discuss` replaces `status:proposed`
   with `status:discuss`; the body is the rest, with `<!-- tgma:designer -->` appended.
   Create each with
   `gh issue create --title ... --label <status:proposed|status:discuss>[,type:...] --body-file <file>`
   (non-ASCII survives), delete the files and show the numbers. If the designer is
   unavailable or writes nothing, say so and go on.
7. Tell the user: "The runner follows the order of the epic: it only works on a ticket once
   the ones it depends on are closed. Blocked tickets are skipped until then."
8. Do not change `phase` here: step 12 asks. The `triage` skill moves it from `define` to
   `prototype` once a triage accepts a ticket.
