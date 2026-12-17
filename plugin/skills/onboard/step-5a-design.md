# 5a. design pass

Run on `/tgma:onboard design`, or when the user asks to update the design of an existing
project. Needs the design doc or `designDocs`; without either, run the normal steps. Leave the
other steps and the progress file's `step` alone.

1. Read the design doc, the other `designDocs` and the **Design status** table. Without a
   table, a topic is decided when its section has real content, else missing.
2. Ask only about **missing** or **open** topics, with the method of
   [step 5](step-5-definition.md). Skip decided and not relevant ones unless the user asks.
3. Update the sections and the table, and create the tickets of newly decided and open
   topics as in step 5, without duplicating existing issues.
