# Asking about tickets and PRs

- Ask with your interactive multiple-choice question tool (`AskUserQuestion` in Claude Code,
  `ask_question` in Antigravity); if neither exists, ask in plain text and wait for the reply.
- Ask one question per ticket or PR, at most 4 per call, with the recommended option first,
  marked as recommended.
- Each question must stand on its own, since the user may see only the question: say in one
  or two sentences what the ticket or PR does and what is to decide, then which option you
  recommend and why.
- In questions, lists and summaries, say what each ticket or PR is about, the ones it waits
  for included: the user cannot tell from a number alone.
- Never group several tickets or PRs in one `multiSelect` question: each one would lose its
  own recommendation.
