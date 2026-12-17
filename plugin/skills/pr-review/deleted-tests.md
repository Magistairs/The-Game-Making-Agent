# Deleted test files

For accepting (steps 4 and 5) they count as sensitive changes: name **every** one, ask the
human to confirm that the ticket asks for each deletion, let the first option read **Accept,
including the deleted tests** and pass them in `--confirm-sensitive`. The confirmation covers
that head only; when it is behind the base, the runner merges the base and then the PR, as long
as the PR deletes exactly the confirmed tests.
