# Choosing a stack

The kit recommends no stack, engine or library, and keeps no list of them: such a list goes
stale, and the current options are researched when a project needs one. This guide holds
what does not go stale: the criteria to choose a stack, what the toolchain contract asks of
it, and the template of the project's **stack document**, `docs/design/stack.md`, where
everything the agents must know about the chosen stack lives. Onboarding (step `tech`)
follows it; the `tech` skill follows it when a capability changes the stack.

## Criteria

Judge each option for the **final scope** of the design doc, not for the first milestone:

- **Scope**: 2D or 3D, how many entities, physics, networking, content volume, the
  platforms. Say what the option cannot handle well in that scope. Writing everything from
  scratch, with no engine, is a valid option for a small scope; an engine pays off when the
  scope needs many of the systems it brings.
- **Distribution targets**: each target of `distribution` must be buildable, and the cost of
  each (export licences, wrappers, fees, download size for a browser target) is stated.
- **Fit for agents**: code and scenes are text files an agent can edit; install, build, test
  and a headless run work from the command line, with no editor or GUI; a failure reaches
  the exit code; a run can be made deterministic; captures are possible. An option that
  needs a GUI for routine work makes most tickets need a human.
- **Popularity and maintenance**: recent releases, an active community, good docs, and games
  shipped with it. A popular option is also one the model knows well.
- **Efficiency**: runtime performance for the scope, build time, and the size of the build.
- **Licence and price**: engine or library licence, royalties, runtime or seat fees, and
  whether the licence allows the distribution targets. A paid or restrictive option is the
  user's choice, presented next to the best free one.
- **The user**: a language or tool they know and want to read, and what they must install
  on their machine.

Research the current options the way the `tech` skill does (its steps 4 to 6): with sources,
dated, two to four options compared in one table against these criteria, and one
recommendation with why. Without web access, say so and mark each claim as unverified. The
user decides; note any risk they accept against the scope.

## What the toolchain contract asks of a stack

The contract (`toolchain` in `.tgma/config.json`) is the only way CI, the runner and the
agents run the project. Check that the chosen stack can meet each rule below, and write in the
stack document how it does.

- **Install** installs only what the committed dependency list and lockfile declare (or the
  vendored dependencies), and downloads no new package: the runner runs it before each
  ticket, in a fresh worktree. It also rebuilds any generated cache a fresh worktree lacks.
  Dependencies are added at onboarding, or by the human for a ticket's `## New
  dependencies`, never by an unattended run.
- **Each command is one program and its arguments**, such as `npm ci` or
  `python3 -m pytest -q -m "not functional"`. The kit starts the program itself, without a
  shell, the same way on Windows and on Linux. A pipe, `&&`, `||`, `;`, a redirection, a
  variable (`$x`, `%x%`), a backtick or `$(...)` is refused: put that logic in a script of
  the project (a Python script, or a script of the stack's own runner such as an npm
  script) and name it in the command. Double or single quotes group words; a backslash is
  an ordinary character. Prefer a program or `python3 <script>.py` to a `.ps1` script,
  which needs PowerShell on every machine.
- **Every command exits by itself** and fails with a non-zero exit code. Check it: some
  tools exit with 0 after a script error, and some GUI executables return at once and print
  nothing, so tests seem to pass. The stack document says how each command is made to fail.
- **Headless** runs the game without a window for a fixed number of frames or a fixed game
  time, and fails on any uncaught or logged error, and on a build warning that means broken
  runtime code. When the design doc has `Fun pillars`, its last stdout line is the metrics
  JSON: one object of numbers or booleans, named after the proxies of that section. It runs in the real runtime of the game: unit tests that run elsewhere (another
  runtime, no display) miss the failures that only appear there.
- **Deterministic test mode**: a flag or argument with which the game fixes its random seed,
  steps time in fixed steps under the test's control, and can print its state as short text
  (screen, positions, score, HUD). Headless runs and captures then give the same result
  every time, and a playtester can assert on the state when pixels say little.
- **Capture** saves PNGs to `.tgma/state/captures/<name>-<step>.png` at several moments
  (start, after a few seconds, the end state) and of every other screen (menu, settings,
  pause, leaderboard), in each aspect ratio the game supports: a first frame alone hides a
  screen that goes blank later, and no agent judges a screen it has no capture of. Its script
  takes `--out-dir <folder>` to save elsewhere: the implementer keeps the captures before and
  after a change apart with it. If the
  renderer draws nothing without a window, `capture` needs the runner in the user's logged-in desktop session:
  propose it only then, else `null`.
- **Balance** (only when the game has option sets a player picks between, else `null`)
  plays the scenario headless and writes one JSON of named metrics per option set to
  `.tgma/state/balance/<set>.json`, then exits by itself: one flat object of numbers, each key
  `<option>.<metric>`, each value the mean of several seeded runs. The project skill that
  reads it starts from `templates/balance/SKILL.md` of the plugin. With the numeric proxies of
  `Fun pillars` among these metrics, the balance criteria table shows them too. The runner
  runs it before a designer propose run and after a balance merge.
- **Serve** (a game played in a browser only, else `null`) serves the game on localhost and
  prints its URL; it never listens on every interface. **Play** starts the game for a human.
- **Pages and launchers on Linux**: a page the human opens from disk is never written in a
  hidden folder such as `.tgma/`, which a browser installed as a snap (Ubuntu's Firefox)
  cannot read: it opens blank. A launcher in the project folder is an executable `.sh`, not a
  `.desktop` file, which GNOME Files does not start from there.
- **Windows launchers** (a `.bat` or `.cmd` that runs from the repository root, such as
  `play.bat`) run `set NoDefaultCurrentDirectoryInExePath=1` before they call any tool.
  Without it, `cmd.exe` searches the current folder first for a bare `node` or `npm`, with
  every `PATHEXT` extension: a `node.vbs` or `npm.js` merged at the root, which is not a
  sensitive path, would run on the user's PC at the next launch. That one line is enough.
- **Allow** lists the exact commands the implementer may run.
  Never one that adds or downloads a package (a package manager's install or add command, a
  runner that fetches a missing package on demand).
- **Measures**: the playtester runs `build`, `test`, `headless` and `capture` exactly as
  written, never a command of `allow`. A measure a playtest needs (audio loudness with
  `ffmpeg`, a size or performance figure) goes in the script of `headless`, which prints the
  result and changes no tracked file.
- **Logic apart from display**: game rules live in code that unit tests run without a
  window, a renderer or a browser.
- **Telemetry** (events of the `Telemetry events` section of the design doc): one `emit`
  function in a dev build, active only when `TGMA_TELEMETRY_DIR` is set, which appends one
  JSON line per event, `{t, event, ...fields}` (`t` in epoch milliseconds, gameplay values
  only), to `<TGMA_TELEMETRY_DIR>/sessions/<timestamp>.jsonl`, one file per session. A
  failure to write warns once and never stops the game; the release build has none of this dev
  `emit`. When the variable is unset, the commands of the local run (`serve`, `play`) set it to
  `<project>/.tgma/state/telemetry` and `headless` to `.tgma/state/telemetry/headless`, so the
  human's sessions and the headless runs never mix.

  When the design doc has `Release telemetry: yes`, a release build sends each event as an HTTP
  POST (HTTPS only), in the kit envelope format, to `<endpoint>/events`, with `<endpoint>`
  taken from a build-time variable, in a way that survives the game closing (on the web, for example, `sendBeacon` or `fetch` with
  `keepalive`). When that variable is unset, nothing is sent. The player's opt-out setting is
  kept locally and honoured. Format and HTTP contract:
  [telemetry-contract.md](telemetry-contract.md).

## The stack document

Onboarding writes `docs/design/stack.md` in the document language, with these sections in
this order. The implementer, the reviewer and `release` read it; a ticket that
learns something about the stack (a pitfall met, a rule that worked) updates it in its PR.

1. **Choice**: the stack, its version and language, why it was chosen (the comparison table
   and its sources, with dates), what it cannot handle in the final scope, and the risks
   the user accepted.
2. **Toolchain**: the operating systems the project supports (a CI workflow runs on each);
   each contract command and how it meets the rules above; what is installed
   on the machine (name, exact version, where from) and on the `PATH`; how a fresh worktree
   is set up; how each distribution target is built.
3. **Test strategy**: how each kind of test of `docs/design/tests.md` runs in this stack
   (test framework, deterministic test mode, how a failure is detected).
4. **Rules for the implementer**: what to do or avoid in this stack: where logic lives,
   files never edited by hand (generated, binary, vendored), how to run tools, telemetry.
5. **Known pitfalls**: problems met or found in the research, and how to avoid them.

The document holds what concerns the stack as a whole. What holds for one part of a game
(physics, audio, UI...) whatever the stack goes in its sub-discipline file instead (see
[disciplines.md](disciplines.md)), which names no stack or library.
