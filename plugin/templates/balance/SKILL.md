---
name: balance
description: Use when someone asks whether the options the player picks between (<option sets, e.g. weapons or classes>) are balanced, or after a change to one of them. Runs the project's balance tool and reads its numbers.
---

<!-- Template of the tgma plugin. Copy it to .claude/skills/balance/SKILL.md of the project,
replace every <...> and delete this comment. Name no metric, scenario or tolerance here: they
live in the Balance section of the design doc only. -->

# Balance

Measures each option set of the *Balance* section of `<main design doc>` in the situation where
the player really uses its options.

## Run it

From the project root, run `<command of toolchain.balance in .tgma/config.json>`.

It plays the scenario of each set headless, several times per option with fixed seeds, and
exits by itself. A non-zero exit code means that the numbers are not usable: fix the tool
first.

## Read the JSON

It writes one file per option set, `.tgma/state/balance/<set>.json`: one flat object of
numbers, each key `<option>.<metric>`, each value the mean over the runs.

```json
{
  "optionA.metricName": 10.0,
  "optionB.metricName": 14.0
}
```

`criteria.json` in the same folder is the runner's, not a set.

1. Take the metric, the scenario and the tolerance of the set from the *Balance* section.
   Leave out an option that the design doc means to be stronger or weaker.
2. Reference: the average of the options' values for that metric (12.0 above).
3. Gap of an option: (its value - reference) / reference (-17 % and +17 % above).
4. An option whose gap is larger than the tolerance, either way, is out of balance.

Report one table per set: option, metric, mean, gap, inside the tolerance or not.

## Act on it

Change no value from this skill. Propose one `type:tweak` ticket with that table: one change,
the weak option up first unless the design doc's tension targets forbid it, then measure again.
