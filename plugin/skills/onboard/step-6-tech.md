# 6. tech

- First ask the **distribution** targets, which change the tech: several are allowed and
  can change later (`distribution` in `.tgma/config.json`, then revisit the tech). Start from
  the design doc's platforms, propose a set, write it as an array (`["web-static", "itch"]`),
  and say what each needs from the human:
  - `web-static`: a static build on any static host (GitHub Pages, itch HTML5, Netlify).
    Free; needs a hosting account.
  - `web-server`: a backend for multiplayer, saves or leaderboards. Needs a hosting
    account, a monthly fee, and a domain if wanted.
  - `itch`: an itch.io page with a web or desktop build. Needs a free account; the fee is
    the revenue share the author sets.
  - `steam`: a desktop build (native, or a wrapped browser game) and the Steamworks SDK if
    features are used. Needs a Steamworks account, the Steam Direct fee per app, tax and
    identity forms, and a store page review.
  - `claude-plugin` (a `tool` that is a Claude Code plugin): a marketplace entry in the
    repository; nothing more.
  - `other`: ask what it is (console, mobile, own site...) and what it needs.
  - `none`, alone (`["none"]`): local or personal use, never published. Write it when the
    design doc (a non-goal such as publishing or distributing) or the user says the project
    is not published, never for a target the list lacks (that is `other`). The runner then
    never starts the marketing agent: add `market` and `voice` to `skipped` unless done, and
    do not offer them, nor `/tgma:onboard voice` later.

  For a `tool`, offer only the targets that fit (usually `claude-plugin`, `other` or `none`).
- Choose the stack for the **final scope**, not the first milestone, by the
  [stack guide](../../config/stack-guide.md) (the kit recommends no stack). Research the
  current options with sources, compare two to four against the guide's criteria, recommend
  one, and say what it can and cannot handle in that scope. The user decides; note any risk
  they accept against the scope.
- Write `docs/design/stack.md` from the guide's template: the choice and why, the
  toolchain, the rules for the implementer and the pitfalls found (its test strategy
  section comes in step 6b). The step is done when this file exists. When the design doc
  has a `Look and feel` section, update its feasibility for the stack and say what changed.
- Offer `/tgma:tech <capability>` for each capability the final scope needs and the stack
  lacks (audio, physics, networking...): it compares options and files the tickets. The
  user may run it later.
- Fill the toolchain contract in `.tgma/config.json` (see [step 7](step-7-workflow.md)) with
  commands that meet the guide's *What the toolchain contract asks of a stack*. Each is one
  program and its arguments (`npm ci`, `python3 -m pytest -q -m "not functional"`), run
  without a shell: no pipe, `&&`, `||`, `;`, redirection, variable or `$(...)`; for two
  commands or a condition, write a script in the project and name it. First `install`,
  `build` and `test`, then propose the next ones, or "none yet" (`null`); each exits by
  itself and needs no window unless the stack document says `capture` does. For a `tool`,
  ask them only if they make sense (default `null`): its functional test is its own test
  strategy.
  - `toolchain.headless` runs the game and fails on an error.
  - `toolchain.capture` saves a screenshot or recording to `.tgma/state/captures/`.
  - `toolchain.serve` (a game played in a browser only, else `null`) serves it on localhost
    and prints its URL, so a PR can be played before the verdict.
  - `toolchain.play` starts the game for a human: propose it and ask the user to confirm,
    or `null`. `pr-review` gives it as the way to try the game.
  - Any Windows launcher you create (`.bat`, `.cmd`) starts with
    `set NoDefaultCurrentDirectoryInExePath=1` (*Windows launchers* in the stack guide).
- `install` must only install what the lockfile declares: the runner runs it before each
  ticket. `allow` never holds a command that can add or download a package (`npm install`,
  `npx`, `pip install`...).
- Ask the **CI** and write it as `ci`. Recommend from who opens pull requests (the runner's
  `tgma/test` covers only those your `gh` account opens from this repository, so an outside
  contributor's gets no check) and what CI minutes cost, not from a habit. Read the
  visibility with `gh repo view --json visibility`.
  - **public** repository: recommend `actions`, GitHub Actions running `toolchain.install`
    and `toolchain.test` on each PR and push to the base branch: minutes are free there and
    outside PRs are covered.
  - **private** (or internal) repository: recommend `runner`, the runner's `tgma/test` alone,
    which uses no Actions minutes; offer `actions` as the other option.

  The runner's checks run with either answer. [Step 9](step-9-tickets.md) files the workflow
  for `actions`.
- Before the commit, show the user `docs/design/stack.md`, every toolchain command and
  every `toolchain.allow` addition (step 6b's included), and commit only what they approve.
- Add the stack's dependencies now, as the stack document lists them, because unattended
  runs cannot install packages: list them, install once the user agrees, and commit the
  dependency list and lockfile so they reach `main` with the first push.
- On Windows, Smart App Control blocks unsigned native modules that some packages install,
  with a malware-looking alert. When the research or the first install finds such an npm
  module that the stack can do without, stub it out before the install, commit the stub with
  the dependencies (`stubs/**` is a sensitive path of the kit) and record it in the stack
  document's known pitfalls:
  - `stubs/<module>/` holds only a `package.json` with only `name`, `version` and
    `private`, so the import fails and the dependency uses its fallback. No other file or
    field: a local source runs whatever it holds (`stub_rule.py` checks this);
  - the project's `package.json` maps the module to the stub with an `overrides` entry
    `"<module>": "file:./stubs/<module>"`, from the first install;
  - the `README.md` says which module the stub replaces and why.

  Never drop optional dependencies wholesale instead, nor ask the user to turn Smart App
  Control off.
- Do not scaffold the code here: it is the first ticket (step 9).
