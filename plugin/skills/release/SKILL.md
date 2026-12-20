---
name: release
description: Use when the user wants to release, ship, version or tag a build, or upload a dev build. Picks the semver version, files the ticket that bumps it and builds each distribution target, and gives a release checklist per target. Publishes only when asked, never pays.
argument-hint: "[version]"
---

# Release

Prepare a versioned release. **Upload (step 7) only on the human's explicit request for that
upload in the current session**: an earlier yes never counts for the next one. **Never upload
in an unattended or runner session.** Never submit to a store, push a tag, create an account
or pay: the human does. Talk to the user in their language. Write issues in
`documentLanguage` from `.tgma/config.json` (default: English).

## Steps

1. **The context.** Read `.tgma/config.json` (`distribution`, `toolchain`, `projectType`),
   the design docs in `docs/design/` (the stack document, `stack.md`, says how each target
   is built), `git tag --list 'v*'` for the last version, and the merged PRs since it
   (`gh pr list --state merged`). If `distribution` is empty, ask which targets to release
   for (the list is in the onboarding *tech* step). For `itch`, the page address
   (`<user>.itch.io/<game>`) is in the stack document; when it is not, ask for it with the
   version of step 3, never search for it, and have the ticket record it there.
   If `docs/design/market.md` has no **Licence** section (the `market` step was skipped),
   ask the onboarding question first (AskUserQuestion, recommended: game only, then the
   licence it implies) and record the answer in that section through the ticket.
2. **The first public release.** Only when this release makes a repository public for the
   first time (this one, or a separate public copy). Before anything goes public, tell the
   user these rules and follow them (source: *Security model*, item 6, of the kit's
   vision document):
   - no runner, plugin or agent on a checkout of the public repository: development stays in
     a private one, and the public one receives releases;
   - a public issue enters the private repository only through an import the human has
     verified, or rewritten by `/tgma:triage` (`publicRepo` in the config);
   - never write personal data into a list or a file to protect it.

   When this repository itself becomes public and its config has `securityAgent` `false`,
   first turn the agent on: set it to `true` through an issue and a PR, merged before the
   change of visibility.

   Guide the user through the settings of the public repository, which they change
   themselves: branch protection on `main`, approval required for workflows from fork PRs,
   minimal `GITHUB_TOKEN` permissions. Read `isolation` in the config and
   `docs/design/decisions.md` first: never propose again a token restriction or a separate
   OS user once the human has recorded a choice.
3. **The version**, as a semver tag `vMAJOR.MINOR.PATCH` (`v0.x` until the game is
   playable end to end):
   - MAJOR: a change that breaks saves or the public interface of a tool;
   - MINOR: new features or content;
   - PATCH: fixes only.
   Propose one from the merged PRs, say why, and let the user decide. A pre-release uses
   `-rc.N`. Never reuse or move an existing tag.

   **Dev build** (a build to try or share, not a release): no tag, no changelog, no ticket
   and no licence question. Build it (step 4; with no build command, say so and stop), then
   upload it (step 7, for `itch` with `--version dev-<short commit>`) and skip the other
   steps. With the command, say who will see it: on `web` it replaces the live page; on
   `itch` the page is a draft or restricted, or the build has its own channel, which is public.
   For `web`, the script commits the built files on no local branch and the command pushes that
   commit: after a new build, run the script again and show the new command.
4. **The build per target.** For each target in `distribution`, say which build it needs
   (preset, flag, output path, from the stack document) and run it only through the toolchain
   contract, never a command outside `toolchain.allow`. Show the user any preset, flag or
   output path that `toolchain.build` lacks before it runs. A target with no build command:
   say so and put it in the ticket instead of inventing one.
5. **The ticket.** File one ticket with the `tgma:ticket` skill, so that the version goes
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
   the ticket also lists each one with its last deploy (the stamps of
   `.tgma/state/deploys/`) and the changes to its code or schema since then. If the repository cannot tell, the ticket says so and leaves the
   online services item of the checklist to the human.

   The runner never creates the tag. After the PR is merged, the human creates it on the
   merge commit: `git tag -a vX.Y.Z -m "vX.Y.Z"` then `git push origin vX.Y.Z`. Give
   these two commands in the PR description and do not run them.
6. **The checklist per target.** Items for the human, only for the targets chosen. Mark
   what the repository can prove (a build exists, credits file present) and leave the rest
   open.

   Every target:
   - [ ] the build of this version runs on a clean machine (not only on the dev one);
   - [ ] a game: its worst case (most enemies and effects) runs smoothly on the weakest target
     device: the headless frame time covers neither the graphics card nor a real phone;
   - [ ] credits: every contributor, tool and asset author named;
   - [ ] licences of third-party assets, fonts, music and libraries are listed, allow
     this use (commercial use, redistribution, attribution) and their notices ship with
     the build;
   - [ ] the project licence matches the owner’s decision (check `market.md` when present): the manifest field, the
     `LICENSE` file or its absence, and a © line on the store page;
   - [ ] the changelog and the version number shown in the game match the tag;
   - [ ] online services, if any: before pushing the build, for each one never deployed or
     changed since its last deploy, the migration, secrets, deploy and check are done, in
     that order: the *Deploys* part of the [present](../present/SKILL.md) skill's wrap-up
     offers to run them and records the deploy.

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
   - [ ] a build per platform (HTML5 zipped with `index.html` at the root, or desktop);
   - [ ] for a test version, the page is a draft or restricted before the upload;
   - [ ] for HTML5, the project kind is "HTML" and, after the first upload, "This file will be
     played in the browser" is ticked: without it the page shows no game.

   `steam`:
   - [ ] the Steamworks account, the Steam Direct fee, tax and identity forms are done;
   - [ ] the store page: capsule images, trailer, screenshots, description, price;
   - [ ] the age rating questionnaire (and regional ratings the human chooses to get);
   - [ ] a desktop build per platform, and the Steamworks SDK features tested;
   - [ ] the store page and the build pass Valve's review.

   `claude-plugin`:
   - [ ] `claude plugin validate .` passes and `version` in `plugin.json` equals the tag (the
     PR sets it; the human tags the merge commit);
   - [ ] the README says how to install it.

   `other` (console, mobile, own site...): ask what the target needs (account, fee, rating
   body, certification) and write the items the same way.
7. **The upload.** `python3 <kit>/scripts/release_upload.py --target web|itch|steam --path
   <build folder>` (`<kit>` is `${CLAUDE_PLUGIN_ROOT}`; for `itch` add `--project <user>/<game>
   --channel html5 --version X.Y.Z`; other parameters: `--help`) checks that the tool is on PATH and logged
   in (`gh`, `butler`, `steamcmd`) and prints the publish command, which you show the human. When
   they ask for this upload (a release: only once its tag exists), run exactly the command shown,
   nothing added or changed, and report the result; else leave it to them. If the script stops,
   they install the tool or log in themselves. Put the script call per target in the ticket's
   acceptance criteria, the command in the PR description.
8. Tell the user the issue URL, the version proposed, the targets, and what only they can
   do: the accounts, the payments, the store pages, the age rating and the tag. Say that
   you run the upload of step 7 when they ask.
