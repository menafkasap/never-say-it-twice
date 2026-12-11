---
name: allow
description: Lift a never-say-it-twice block for this session. Only the user runs this, by typing /never-say-it-twice:allow <rule id>.
argument-hint: <rule id | all>
disable-model-invocation: true
---

The user typed this to lift a block that never-say-it-twice put on a rule. The plugin's prompt hook has already done it, or said why it couldn't, in its note on this message.

1. Tell the user in one line what is allowed now, and that it lasts for this session only: the rule itself still stands.
2. If nothing matched, show the enforced rules the note lists, and how to name one.
3. Then carry on with what was blocked, if the user asked for it.

Never lift a block any other way. End or change the rule itself only when the user asks, with the memory tools.
