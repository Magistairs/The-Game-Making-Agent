# 6b. tests

Step id `tests`, skippable, after `tech`, done when `docs/design/tests.md` exists. Decide the
test workflow early (*What the toolchain contract asks of a stack* in
[stack-guide.md](../../config/stack-guide.md)). Redoing it rewrites
the file and entries below, and removes any package-install command already in
`toolchain.allow`.

1. **Propose.** When the Agent tool and `tgma:designer` are available, launch it in the
   foreground with `MODE: propose` and `TOPIC: test strategy`, telling it to write no issue
   proposal and no file and to return the table of item 2; delete any file it still writes
   in `.tgma/state/designer/proposals/`. Otherwise, or without such a table, write the
   proposal yourself from the design doc, the final scope, the toolchain and the stack
   document.
2. **Content.** One row per kind: **unit**, **integration**, **real play tests** (headless
   runs through `toolchain.headless`; a `tool`: a test project run with the tool; run by the
   playtester only, never per PR), **screenshots or captures** (`toolchain.capture`) and
   **UI tests**. Each is **used** or **not used**, with one line of why, and for a used kind
   the command and the files it covers.
3. **Adjust** with AskUserQuestion, a few rows at a time. Challenge a choice that does not
   fit the scope (UI tests for a game without UI).
4. **Write** `docs/design/tests.md`, in the document language: the table
   `| Kind | Used | Why | Command |` and a short section on when the full suite runs. Set
   `toolchain.test` to the used unit and integration tests only (it runs on every PR; real
   play tests run in the playtester), add to `toolchain.allow` the exact commands the used
   kinds need (one program and its arguments, as in step 6), and write how each used kind
   runs in the test strategy section of the stack document. `headless` and `capture` keep
   their step 6 values, or become `null` when their kind is not used. Never allow a package
   install: a missing test dependency is installed by redoing step 6's install, with the
   user's agreement.
