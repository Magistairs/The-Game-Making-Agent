# How many tokens can local orchestration save?

[Back to local CI/CD](../../README.md#local-cicd)

## Agent startup tokens

**About 427,000 fewer orchestration tokens** in a sequential workflow with four agent starts and four coordinator turns. We count the initial input to each agent, plus both the input and output of the coordinator. We estimate the token counts from local transcripts.

![Estimated orchestration usage drops from 478,284.5 to 50,877 tokens. Four coordinator turns account for 364,392 input and 7,064 output tokens.](../readme/quota.png)

### What happens at each handoff?

The comparison follows one approved ticket that needs a security review. The interactive coordinator takes four turns because each step uses the result of the previous one. Each turn reads the relevant context and generates an instruction or decision. TGMA runs these steps in Python.

| Turn | Coordinator reads | Coordinator writes | Scripted equivalent |
|---|---|---|---|
| 1 | Approved ticket and dependencies | Implementation instructions | [Launch the implementer](../../plugin/scripts/runner.py) in a worktree. |
| 2 | Implementation result and changed files | Security review request | [Launch the security reviewer](../../plugin/scripts/security_review.py) for the sensitive change. |
| 3 | Security verdict and PR status | Final review request | [Launch the final reviewer](../../plugin/scripts/final_review.py) when eligible. |
| 4 | Final verdict, checks and project rules | Merge or hold decision | [Check merge eligibility](../../plugin/scripts/runner_merge.py) and preserve required human approvals. |

The [implementer](../../plugin/agents/implementer.md) calls the code reviewer directly in this workflow. We count that reviewer's startup once. We claim no additional coordinator turn for that call. The two zeros in the graphic apply only to the four scripted steps.

### Reproduce the estimate

The four steps define the turn count. To estimate their size, we use [five observed dispatches](#what-a-coordinator-turn-can-contain). The separate medians are **91,098 input tokens** and **1,766 output tokens**. We use their sum as a representative turn, including for the merge decision. These measurements come from separate tasks. We have no paired run of the same ticket through both workflows.

| Component | Interactive | TGMA | Tokens saved |
|---|---:|---:|---:|
| Initial input for four agents | 106,828.5 | 50,877 | 55,951.5 |
| Coordinator input, 4 × 91,098 | 364,392 | 0 | 364,392 |
| Coordinator output, 4 × 1,766 | 7,064 | 0 | 7,064 |
| **Orchestration total** | **478,284.5** | **50,877** | **427,407.5** |

The reduction is `1 − 50,877 / 478,284.5 ≈ 89.4%`, rounded to 89% in the graphic. Every raw token has equal weight here, including cache reads. The estimate excludes agent replies, later agent inputs, coding, testing, review work, retries and any shared turns. It cannot predict whole-ticket usage or a bill.

### How batching changes the comparison

Count a response that launches several agents once. For a different workflow, add `91,098 + 1,766 = 92,864` tokens per separate coordinator turn replaced. Hold the four agent starts constant.

| Turns replaced | Interactive tokens | TGMA tokens | Tokens saved | Reduction |
|---:|---:|---:|---:|---:|
| 0 | 106,828.5 | 50,877 | 55,951.5 | 52.4% |
| 1 | 199,692.5 | 50,877 | 148,815.5 | 74.5% |
| 2 | 292,556.5 | 50,877 | 241,679.5 | 82.6% |
| 3 | 385,420.5 | 50,877 | 334,543.5 | 86.8% |
| **4** | **478,284.5** | **50,877** | **427,407.5** | **89.4%** |

Shorter conversations change the result too. For example, four turns of 10,000 input and 500 output tokens each would save 42,000 coordinator tokens. With the same agent starts, the total saving would be 97,951.5 tokens, or 65.8%.

### How much context does each role load?

The four roles below use the same model in both workflows. Each number is the median input before the agent's first reply.

| Role | General-purpose input | TGMA input | Reduction |
|---|---:|---:|---:|
| Implementation | 26,916.5 | 25,084 | 6.8% |
| Code review | 26,916.5 | 8,872 | 67.0% |
| Security | 26,916.5 | 8,648 | 67.9% |
| Final review | 26,079 | 8,273 | 68.3% |
| **Sum of medians** | **106,828.5** | **50,877** | **52.4%** |

The example starts each agent once on a ticket that needs security review. The general-purpose comparison reuses the same Sonnet median for three roles. We calculate the total before rounding the headline.

- General-purpose agents load `3 × 26,916.5 + 26,079 = 106,828.5` input tokens.
- TGMA specialists load `25,084 + 8,872 + 8,648 + 8,273 = 50,877` input tokens.
- The difference is `106,828.5 − 50,877 = 55,951.5`, or **about 56,000 fewer input tokens before any reply**.
- The estimated reduction is `1 − 50,877 / 106,828.5 ≈ 52.4%`.

**Where does the difference come from?** Code review, security and final review together account for 54,119 of the 55,951.5 fewer tokens. Implementation accounts for the remaining 1,832.5. A ticket that skips security review would use 79,912 initial tokens for general-purpose agents and 42,229 for TGMA in this example, a 47.2% reduction.

**The general-purpose sample is small.** We found 31 Opus starts and only two Sonnet starts. Those two inputs were 26,798 and 27,035 tokens. Using either one in place of the median gives 52.2% or 52.5% fewer input tokens. These are separate tasks, so the figures illustrate the arithmetic and cannot establish a typical range across projects.

## How much context gets read again?

An agent and its coordinator have separate conversations. A second agent turn can read the agent's initial prompt from cache. A later coordinator turn can read its own conversation, including delegation instructions and returned results. Counting every worker's full context again for each coordinator turn would overstate usage.

| Session | Starts with a second turn | Median initial input | Median cache reads on turn two | Median total input across turns one and two |
|---|---:|---:|---:|---:|
| General-purpose Sonnet | 2 | 26,916.5 | 26,914.5 | 61,863 |
| General-purpose Opus | 31 | 26,079 | 26,077 | 59,320 |
| TGMA Sonnet code reviewer | 1,879 | 8,872 | 8,874 | 26,882 |

For each transcript, take the first two distinct assistant message IDs with usage. Sum both inputs per transcript before taking the median in the last column. In all 33 general-purpose starts, the second request's cache read was just two tokens smaller than the initial input. Turn two also includes new material such as tool results. These totals overlap with startup and include task work, so we keep them outside the graphic.

### What a coordinator turn can contain

We matched the general-purpose agents' tool-use IDs to their parent transcripts. We found five distinct Opus responses whose only tool calls launched those agents. Four responses launched one agent each and one launched 15. Median input was **91,098 tokens**. Median output was **1,766 tokens**. The median cache read was **89,801 tokens**.

These are whole responses in existing conversations, including prior history. Cache reads contribute to raw input volume and can be billed differently from fresh input. The five responses illustrate the scale of repeated context. They do not establish how many turns a script eliminates or how much of the delegation work still needs to happen elsewhere.

## Do agents also produce fewer output tokens?

It depends on the role. Every first reply in these samples called a tool. The table counts the output tokens in that reply, including the tool request. The tool result arrives later and is outside this comparison.

| Role | General-purpose median first output | TGMA median first output |
|---|---:|---:|
| Implementation | 256.5 | 174 |
| Code review | 256.5 | 93 |
| Security | 256.5 | 270 |
| Final review | 156 | 270 |

The implementation and code review replies were shorter, while the security and final review replies were longer. Summing these medians gives 925.5 output tokens for general-purpose agents and 807 for TGMA. The two general-purpose Sonnet replies used 168 and 345 tokens. Substituting either for the median gives 660 or 1,191 across the four roles, enough to reverse which workflow looks better.

**The graphic includes coordinator output and excludes agent replies.** Agent replies are part of the work and vary with the task and tool call. These samples cannot tell us whether TGMA reduces output across a whole ticket.

## What the scripts save

The runner uses local code for [dependency checks](../../plugin/scripts/runner_queue.py), [Git worktree setup](../../plugin/scripts/runner_ticket_setup.py) and [merge checks](../../plugin/scripts/runner_merge.py). These operations require **zero model calls**. Some handoffs still involve a model. For example, the [implementer](../../plugin/agents/implementer.md) calls the code reviewer.

In the sequential workflow above, the runner makes all four decisions locally. Each step eliminates both the coordinator's input and its generated instructions. In workflows where a script only prepares a shorter prompt, count the input difference and keep the response. Use the zero-turn row for workflows that already automate all four steps.

## How we counted starts

We used local Claude Code transcripts from 12–18 December 2026 UTC, matching `claude-sonnet-5-5` for implementation, code review and security, and `claude-opus-5-5` for final review on both sides. The TGMA sample includes 1,297 implementation starts, 1,879 code reviews, 1,569 security starts and 583 final reviews.

1. Identify general-purpose agents and `tgma:reviewer` from subagent metadata. For other TGMA roles, match Claude runner records in `run-stats.jsonl` to transcripts by session ID from the run log. Keep initial issue, security and final-review runs with matching transcripts, excluding follow-up logs.
2. Take the first assistant message with usage in each transcript. Deduplicate by message ID. Add `input_tokens`, `cache_creation_input_tokens` and `cache_read_input_tokens` for the full initial context. Record `output_tokens` once for the same message, even if the transcript splits it into several entries.
3. Group by role and model and take the input and output medians separately. The counts describe agent starts. The sums are examples assembled from those medians.

TGMA's [code reviewer](../../plugin/agents/reviewer.md) has Read, Grep and Glob. The [security agent](../../plugin/agents/security.md) also has Bash and PowerShell. Narrower tool lists can reduce the space used by tool descriptions. Initial inputs also include project instructions and the task itself. Tasks, settings and client versions varied, so the samples cannot isolate the contribution of tools alone.

Implementation, testing, reviews and retries can dominate total usage. The startup comparison cannot predict whole-ticket token savings, subscription quota or a bill.
