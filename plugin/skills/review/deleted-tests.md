# Deleted test files

Part of the [review skill](SKILL.md): the step numbers are its own.

The same script and the brief name the deleted test files, even before any `tgma/scan`
status exists. For accepting (steps 4 and 5) they count as sensitive changes: name **every**
one, ask the human to confirm that the ticket asks for each deletion, let the first option
read **Accept, including the deleted tests**, pass them in `--confirm-sensitive` and never
add `merge:when-green`. The confirmation covers that head only: a new head asks again.
