# How you use these skills

They were written for a person's own coding tool. In the factory these rules come first, then your station, then the skill. They take the place of `claude-code.md`.

*   **Do what a skill says.** It is part of your station. Where a skill shaped a decision, say so in your comment in half a sentence.
*   Another skill that a text names is read with `flow.py skills <number> --agent <you> --name <name>`. The tool for skills does not find them.
*   A `Task` or a subagent is your tool that starts an agent. Start one at a time, with your model, and wait for it: the sandbox has memory for one build. `comment-sicko` is `~/main/.claude/agents/comment-sicko.md`; give its text to the subagent.
*   Where a skill wants several people at once, a panel, an arena, a race or a judge, do it alone and one after the other: write two sketches, or first build and then attack your own work.
*   Where a skill gives the code to a subagent, write it yourself.
*   A todolist is your tool for todos or tasks.
*   Where a skill asks the user, decide and say what you chose, or ask with `flow.py human` when `README.md` says that a person must.
*   A pull request follows the template of keelgate, not the headings of a skill. Nobody merges, deploys or watches a pull request here.
*   What a skill calls the reply is the comment you hand on with, in the form of your station.
