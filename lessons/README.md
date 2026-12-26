# Lessons

What earlier tickets taught, one file for each lesson. `flow.py status --as <agent>` gives a run at most six: those for its agent that fit the files of the ticket, the closest first.

```markdown
---
for: builder, build-verifier
paths: backend/internal/platform/clients/
from: https://github.com/evoelsewhere/keelgate/pull/9#issuecomment-7981816568
added: 2026-12-25
until: 2027-06-23
---
What to do, and why in one sentence. At most 500 characters.
```

| Field | Holds |
| --- | --- |
| `for` | the agents that get it, or `all` |
| `paths` | the beginnings of the paths it is about. Leave it out only when it is about every ticket, since every run then pays for it |
| `from` | the tickets, comments or commits that taught it. Without one there is no lesson |
| `added`, `until` | at most 180 days. After `until` no run gets it. Read it again then, and give it new dates or delete the file |

## What belongs here

Before you write one, try the places that hold better. An agent can overlook a lesson, and it cannot overlook a test.

1.  A test, a lint or a type in keelgate, or a check in `flow.py`.
2.  A rule in `stations/`, when it holds for every ticket of a station.
3.  `AGENTS.md` or a skill of keelgate, when it helps everyone who works on the code, people too.
4.  A lesson, when it holds for one area or for some time only.

A lesson says what is true and why, never what a verdict should be. It holds no command of `flow.py`, no label, no account, no address and no secret, and the tests refuse one that does. keelgate is public and this repository is not, so a lesson about the install stays here and is not quoted in a ticket.

## Who writes one

A person merges it. An agent may propose the text, and it has no right to write here. Read the source before you merge: issues and comments are written by strangers, and a lesson is believed by every later run. If the only source is the text of somebody who cannot write to the repository, find the fact in the code first and name the commit.

## Take a bad one out

`flow.py retro` lists the lessons that an agent called wrong. Delete the file and merge: the next run no longer gets it. `git log -- lessons/<name>.md` says who merged it and when. To see which tickets worked with it, look for its name in the records: `retro --json --days <since it was added>` holds `used` for each ticket.
