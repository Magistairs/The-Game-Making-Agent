---
name: release
description: Use when the user wants to release, ship, version or tag a build. Picks the semver version, files the ticket that bumps it and builds each distribution target, and gives a release checklist per target. Never publishes, uploads or pays.
argument-hint: "[version]"
---

# Release

Prepare a versioned release. **You never publish anything**: no upload, no store submission,
no push of a tag, no account, no payment. The human owns every account and payment and
runs the final publish. Talk to the user in their language. Write issues in
`documentLanguage` from `.tgma/config.json` (default: English).

## Steps

1. **The context.** Read `.tgma/config.json` (`distribution`, `toolchain`, `projectType`),
   the design docs in `docs/design/` (the stack document, `stack.md`, says how each target
   is built), `git tag --list 'v*'` for the last version, and the merged PRs since it
   (`gh pr list --state merged`). If `distribution` is empty, ask which targets to release
   for (the list is in the onboarding *tech* step).
   If `docs/design/market.md` has no **Licence** section (the `market` step was skipped),
   ask the onboarding question first (AskUserQuestion, recommended: game only, then the
   licence it implies) and record the answer in that section through the ticket.
2. **The version**, as a semver tag `vMAJOR.MINOR.PATCH` (`v0.x` until the game is
   playable end to end):
   - MAJOR: a change that breaks saves or the public interface of a tool;
   - MINOR: new features or content;
   - PATCH: fixes only.
   Propose one from the merged PRs, say why, and let the user decide. A pre-release uses
   `-rc.N`. Never reuse or move an existing tag.
3. **The build per target.** For each target in `distribution`, say which build it needs
   (as the stack document says, with the preset, flag or output path of that target) and
   run it only through `toolchain.build` and the other commands of the toolchain contract.
   Never run a command that is outside `toolchain.allow`. Show the user any preset, flag or
   output path that is not already part of `toolchain.build` before it runs. If a target has no build command
   in the contract, say so and put that in the ticket instead of inventing one.
4. **The ticket.** File one ticket with the `tgma:ticket` skill, so that the version goes
   through the usual PR flow (issue, PR, review). Its acceptance criteria:
   - the version is set where the project keeps it (a version file, `package.json`
     `version`, the engine setting, or `version` in `plugin.json` for a `claude-plugin`
     target, which changes at no other time) and in a `CHANGELOG.md` entry that describes
     the user-visible changes since the previous version, grouped by theme, without PR or
     issue numbers, and ends with a link to the GitHub compare view between the two tags
     (or the merged PR list for a first version);
   - the tests pass and `toolchain.build` succeeds for each target, with the output path
     of each build;
   - the checklist of the next step is in the PR description, with each item marked done,
     to do by the human, or not applicable.
   When the project has online services (collectors, leaderboards, saves, any backend),
   the ticket also lists each one with its last deploy and the changes to its code or
   schema since then. If the repository cannot tell, the ticket says so and leaves the
   online services item of the checklist to the human.

   The runner never creates the tag. After the PR is merged, the human creates it on the
   merge commit: `git tag -a vX.Y.Z -m "vX.Y.Z"` then `git push origin vX.Y.Z`. Give
   these two commands in the PR description and do not run them.
5. **The checklist per target.** Items for the human, only for the targets chosen. Mark
   what the repository can prove (a build exists, credits file present) and leave the rest
   open.

   Every target:
   - [ ] the build of this version runs on a clean machine (not only on the dev one);
   - [ ] credits: every contributor, tool and asset author named;
   - [ ] licences of third-party assets, fonts, music and libraries are listed, allow
     this use (commercial use, redistribution, attribution) and their notices ship with
     the build;
   - [ ] the project licence matches the decision in `market.md`: the manifest field, the
     `LICENSE` file or its absence, and a © line on the store page;
   - [ ] the changelog and the version number shown in the game match the tag;
   - [ ] if the project has online services (collectors, leaderboards, saves, a server
     backend): before pushing the build, for each service never deployed or whose code or
     schema changed since its last deploy, the human first applies the database migrations,
     then redeploys it, with secrets set outside the repository. Then they run a check that
     writes no data, the one in the service's README when it has one (for example, POST an
     envelope with an unknown project: the error must name the project and not a field).

   Only when `docs/design/game.md` has `Release telemetry: yes`, for each target chosen:
   - [ ] a privacy notice that says which gameplay events are sent, that none is tied to
     a person or device, and how to turn it off in the options;
   - [ ] store disclosures: Apple privacy labels (App Store targets), Google Play data
     safety (Google Play targets), Steam none (nothing to declare);
   - [ ] the kill switch in the build config is set as intended for this build.

   `web-static` / `web-server`:
   - [ ] the host account and the domain (if wanted) are set up and paid by the human.

   `itch`:
   - [ ] the itch.io page: title, short description, screenshots, cover image, tags;
   - [ ] the price or "pay what you want", and the revenue share, chosen by the human;
   - [ ] the age or content notes the page asks for;
   - [ ] a build per platform (HTML5 zipped with `index.html` at the root, or desktop).

   `steam`:
   - [ ] the Steamworks account, the Steam Direct fee, tax and identity forms are done;
   - [ ] the store page: capsule images, trailer, screenshots, description, price;
   - [ ] the age rating questionnaire (and regional ratings the human chooses to get);
   - [ ] a desktop build per platform, and the Steamworks SDK features tested;
   - [ ] the store page and the build pass Valve's review.

   `claude-plugin`:
   - [ ] `claude plugin validate .` passes and `version` in `plugin.json` equals the tag (the
     PR sets it; the human tags the merge commit; see `docs/plugin-updates.md`);
   - [ ] the README says how to install it.

   `other` (console, mobile, own site...): ask what the target needs (account, fee, rating
   body, certification) and write the items the same way.
6. **The upload.** `python3 plugin/scripts/release_upload.py --target web|itch|steam --path
   <build folder>` (extra parameters: see its header) checks that the tool is on PATH and logged
   in (`gh`, `butler`, `steamcmd`), writes the SteamPipe scripts for `steam`, and prints the
   publish command. Run it only for these checks, then give the printed command to the
   human in the PR description and never run it. The script installs nothing and stores no
   credential: when it stops, tell the human to install the tool or log in themselves.
   Put the script call per target in the ticket's acceptance criteria.
7. **The marketing material.** Ask the runner to start the marketing agent before the
   release: create the file `.tgma/state/marketing-request` (any content, for example the
   version). The runner starts the agent once the queue is done and removes the file (see
   [runner.md](../../../docs/runner.md), *Marketing*). Never start the agent yourself.
8. Tell the user the issue URL, the version proposed, the targets, and what only they can
   do: the accounts, the payments, the store pages, the age rating, the tag and the final
   publish.
