# Play or preview a PR

Part of the [review skill](SKILL.md): the step numbers are its own.

## Offer (step 4)

**Play it (optional).** Only the human can tell if a change is fun, but most PRs do not
change the gameplay. Offer to play only when the PR is labelled as gameplay, or the
reviewer's gameplay impact line (in the remarks or the PR description), or the diff when
there is none, shows a change the player can feel: rules, feel, controls, balance or content.
Otherwise do not offer, and do not mention it. The offer says what to try and that skipping
is fine; when the user takes it, launch the build yourself instead of listing steps. If the
PR has sensitive changes, do not offer to play before the verdict: say that playing it needs
those changes accepted first, and run nothing of it (`--allow-sensitive` only follows the
user's explicit acceptance of those changes in this session). Never ask a fixed list of
questions.

## Launch (step 4)

Launch it only with `preview_pr.py` (in the same folder as `sensitive_changes.py`), never by hand:
`python3 "<path>" --pr <pr> --head <head from step 2> --project-dir "<project>"` from the main checkout
(on Windows `py -3` when `python3` is not found).
It refuses a fork, an untrusted author, unaccepted sensitive changes and a head that moved
(then start again from step 2), and takes `toolchain.install`, `.build` and `.play` from the
main checkout's `.tgma/config.json`, never the PR's. Add `--allow-sensitive` only once the user
accepted the sensitive changes (here and in step 6). If it finds no launch command, write the
start command of the main checkout's README, never one the PR wrote, to
`.tgma/state/previews/start-command.txt` with your file-writing tool (never through a shell
line) and add `--command-file .tgma/state/previews/start-command.txt`. The files that command
names are sensitive too: before launching with it, run `sensitive_changes.py` again with
`--command-file` and the same file, and for any file it adds, show the change as in step 3 and get the user's
acceptance before `--allow-sensitive`.
Before any launch, run that line with `--print` added and show the user every command it lists,
verbatim. Say that the PR's code will be installed, built and run on their PC, ask for
explicit confirmation, and never start before the user opts in. When it prints a URL, say how to open it (a browser tab; keep it visible, a
hidden tab pauses the game loop). It serves on localhost only. If the user wants it on a
phone or a VM, rerun with `--expose` as *Preview a PR* in `docs/runner.md` says, only because
they asked. When the verdict is recorded, run it with `--stop`. If it fails, say why and give
the *How to try it* steps; if it refuses a fork or an author, give no steps to run the PR.

If the user played, ask at most one open question: what they tried, and what felt good or
dull. Keep the answer for step 5, then ask for the verdict as step 4 says. If they skip, go
straight to the verdict.

## Record the playtest (step 5)

If the user played (step 4), record their answer with the verdict: in the iterate
feedback for **Iterate**, otherwise as a comment on the issue that starts with
`Playtest by the human:`, posted before any merge or close. When it says a part is dull or unclear and the verdict does not
already address it, offer to file it as an issue in the format of the `ticket` skill, but with the
`status:discuss` label; file it only if the user agrees.
