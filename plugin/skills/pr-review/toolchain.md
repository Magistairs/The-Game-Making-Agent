# Accept a PR that changes a toolchain file

- The verdict question (step 4) says that **Accept** makes the runner install and test the
  whole head of the PR on this PC, these files included: confirming them is the consent to
  that. Also repeat the `note` of an
  answer of `present_action.py`.
- `tgma/test` "Not tested: toolchain file changed (...), human review needed": no test ran.
  That failure does not block **Accept**: offer it, saying so. The script merges nothing: the
  runner installs and tests the PR's head and merges it only if the tests pass.
