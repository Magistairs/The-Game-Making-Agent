## Deploy a service

For each service the starting snapshot lists as awaiting deploy, read its README and
what changed in its folder since the commit of its last deploy, then give the user the steps
that apply, in this order:
1. migration: the database change, before the code that needs it;
2. secrets: the name of each new one. The human sets the values in their own terminal
   (`npx wrangler secret put <NAME>` for a Worker): never ask for a value nor read one;
3. deploy;
4. a check that writes nothing: the one of its README, or a request that must be refused (an
   envelope with an unknown project: the error names the project, not a field).

Check that the service CLI is installed and logged in, without installing it (for a Worker,
`npx --no-install wrangler whoami` in its folder: read what it prints, the exit code can be 0
when logged out). When it is, ask one question per service, as
[question-rules.md](../../config/question-rules.md) says: **Run them now** (recommended) or
**Later**. Name in it the account, each command, and any data a migration changes or deletes.
When it is not, give the human the login command (or the account to create) and offer again
once they have done it. On **Run them now**, work in the project's main checkout, on the base
branch, clean and up to date with `origin`: `git fetch origin`, then `git merge --ff-only
origin/<baseBranch>` (a bare `git pull` can stop on several branches). If that cannot be done,
say what blocks and stop there. Run the
migration, wait for the human to set the secrets if there are any, then run the deploy only
through the script that records it:
`python3 <kit>/scripts/service_deploy.py --project-dir "<project>" --service <folder> -- npx --no-install wrangler deploy`
(or the service's own command after `--`), then the check. Stop at the first step that fails
and report it. The human only creates accounts, logs in and sets secret values.
