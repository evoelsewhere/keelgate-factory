# keelgate factory

The agents that develop [keelgate](https://github.com/evoelsewhere/keelgate), and the rules they work by. The tickets and the code are in that repository. A label there moves a ticket from station to station, and each label starts the next agent. A person merges.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/factory-dark.svg">
  <img src="assets/factory-light.svg" alt="The factory. A model reads a new issue or a comment and chooses the agent. On the issue: spec, spec check and spec review. On the pull request: build, build check, QA and review. A failed check returns the ticket. A person merges, and answers when an agent asks. A watcher restarts tickets that stand still, and a project board shows the stage." width="100%">
</picture>

| Stage | Where | Who | What happens |
| --- | --- | --- | --- |
| `stage:triage` | issue | `scoper` or `builder` | a model chooses who begins |
| `stage:parts` | issue | nobody | waits for the issues it was split into |
| `stage:spec` | issue | `scoper` | writes the spec as a comment |
| `stage:spec-check` | issue | `spec-verifier` | tests its claims |
| `stage:spec-review` | issue | `po`, or a person | approves it |
| `stage:build` | issue, then pull request | `builder` | opens or corrects the pull request |
| `stage:build-check` | pull request | `build-verifier` and `risk-reviewer` | run it, and look for harm |
| `stage:qa` | pull request | `qa` | uses the change |
| `stage:review` | pull request | `po`, or a person | accepts it |
| `stage:merge` | pull request | a person | merges on GitHub. `flow.py` names the people of `flow.json` in a comment |

Where the next agent is certain, a label starts it. Where it is not, the trigger asks a model. It reads the event and the descriptions in `keelgate/agents.yaml`, and chooses:

*   **A bug** goes to `builder` at once. It gets no spec: a test that shows the bug comes first, then the fix. Then it goes through every check of the pull request, as anything else. The label `bug` on the issue decides this, and `flow.py` holds everyone to it.
*   **Another new issue** goes to `scoper`, or to `builder` when it is small. That skips the spec and its checks, and nothing on the pull request. What touches rights, credentials, stored data, a public API, a price or a workflow is never small, and `builder` gives such a ticket back.
*   **A pull request that changes only tests or docs** skips `qa`, since nobody could see a difference. `flow.py` decides it by the list of files and the patterns in `flow.json`, and says so on the ticket. What changes how agents or the server work, such as `AGENTS.md`, `.claude/`, `.github/` or `deploy/`, is no doc. A comment can still ask for `qa`.
*   **A comment** that mentions the bot goes to the agent whose work it asks for, or to the run that does this work right now. When the model is not sure, `po` takes it.

An agent that got the wrong ticket passes it on. `scoper` splits a large ticket into 2 to 5 issues. They are worked on one after the other, and the first ticket waits at `stage:parts`.

A fail returns the ticket to `spec` or `build`, twice at most. The third fail, the same finding a second time, checks that contradict each other, or a call that is not an agent's to make, sets `needs:human` and names a person. `watcher` looks for tickets that stand still, every hour from 8 to 22, starts them again once and then asks a person. It also starts the next part when the one before it is closed.

## Use it

*   **Begin:** assign an issue of keelgate to `keelgate-bot`. The factory takes it from there to a pull request that is ready to merge, and asks you only when it must. It takes triage rights, so an issue of an outsider starts nothing until one of you assigns it. Assign it again to begin again after you stopped it. The label `stage:triage` does the same, and `stage:spec` goes to `scoper` without a choice.
*   **Have a pull request checked:** choose `keelgate-bot` as its reviewer or its assignee. It goes through the build check, QA and the review, also when it is your own and names no issue. The results are comments: the bot never approves on GitHub, so its review stays open there. If a check fails, `builder` corrects the branch.
*   **Begin without anyone:** turn on the trigger `factory-new`. Then each new issue of a member begins at once. Leave it off if you also file issues that nobody should work on yet.
*   **Answer or decide:** write a comment that mentions `@keelgate-bot`, such as "@keelgate-bot yes, go on" or "@keelgate-bot send it back, the list needs a search". "@keelgate-bot review this" on any pull request has it checked, also on one of your own. It takes requests from the people in `senderRestriction` of `factory-comment` in [`triggers.yaml`](keelgate/triggers.yaml) who can write to the repository.
*   **Stop:** remove the stage label, and stop the run in keelgate.

## How it works

`flow.py` is the only one that moves a label. An agent posts its verdict with it, `flow.py` sets the next label, GitHub sends the event, and a trigger starts the next agent.

A label such as `stage:build` starts the agent of that stage. `doing:build` says that it works already, since a comment or a new issue started it.

*   **The heading of a comment names the agent**, such as "🛡️ Risk reviewer: build-check passed". All agents write with the account of the bot.
*   **The comments are the state.** The last line of each comment of a bot holds a record that GitHub does not show. Records in comments of anyone else do not count.
*   **A verdict is for one revision:** the spec comment, or the head commit. A new commit goes through every check again.
*   **The rules come from here,** from the default branch: `flow.py` and [the stations](stations/README.md). The agents can read this repository and not write it, so no ticket and no pull request of keelgate can change the rules it is judged by. [keelstack](https://github.com/evoelsewhere/keelgate/blob/main/.claude/rules/keelstack.md), how code is written, stays with the code.

All agents write as one bot, so a record says which agent wrote it and does not prove it. That is why the last step is a person's.

| File | Holds |
| --- | --- |
| [`flow.json`](flow.json) | the stages, their agents and limits, the label of a bug, the bots, the people to ask and the project |
| [`flow.py`](flow.py) | the moves. `python3 flow.py --help` lists them |
| [`stations/`](stations/README.md) | what each agent does |
| [`lessons/`](lessons/README.md) | what earlier tickets taught. `lessons.py` gives each run the few that fit |
| [`keelgate/`](keelgate/agents.yaml) | the agents, their sandboxes and the triggers |
| [`keelgate.yml`](keelgate.yml) | what keelgate imports from here, and `flow`, the picture of the stages in the console. Change it with `flow.json` |

`python3 -m unittest` runs the tests. They need PyYAML.

## What the factory learns

Every run starts without knowledge of the ones before it. Three things carry something over:

*   **On one ticket:** `flow.py status` prints its `history`: each failed verdict with its cause, and what people decided. An agent that finds the same thing again says so with `--again`, and a person settles it at once.
*   **From ticket to ticket:** the files in [`lessons/`](lessons/README.md). `status --as <agent>` adds the few that fit the agent and the files of the ticket. Agents read them and say which one helped or was wrong. A person merges each change.
*   **For people:** `python3 flow.py retro` measures the tickets of the last 7 days: the minutes at each stage, the time a ticket waited for a person, the causes of fails, what people sent back or overruled, and what was merged before its checks had passed. It names what happened more than once. `retro 59` measures one ticket, and `--json` is for programs. Each record holds the commit of this repository that its run worked by, as `rules`, so the tickets before and after a change can be compared. It reads GitHub only, and no model runs.

What a script, a test or a station rule can hold belongs there and not into a lesson.

## Pictures

`builder` and `qa` show what they built and saw. `flow.py picture` uploads a picture to GitHub as a person does by dropping it into a comment, and prints the Markdown for it. GitHub takes an upload only from a user account that can write to the repository, not from an App, so it goes out with the comment token of the bot. Everyone with the address sees a picture of a public repository, and an upload cannot be deleted, so the agents use invented data. When the upload fails, they describe what they saw.

## Turn it on

Do the steps in this order. Until step 5 nothing starts by itself.

1.  **Protect `main`, in both repositories.** In keelgate the right to push branches is also the right to merge. A merge here changes the agents and what they may do. Add a ruleset for `main` on GitHub: a pull request is required, with one approval, dismissed by new commits, from someone other than the last pusher, with the checks of CI, and without a bypass for the App.
2.  **Give the GitHub App what it needs.** Repository permissions: contents, issues, pull requests and commit statuses to write, checks and actions to read. Organization permission: projects to write. Events: `issues`, `issue_comment` and `pull_request`. An App that the console made lacks the projects permission. Leave `workflows` out. Install it on both repositories, since the import and the agents read this one.
3.  **Fill in `flow.json`:** `bots` are the accounts whose comments count as records: the user account that writes them, and the App's login with `[bot]` at the end, which writes them without a comment token. `mention` is the account that people name in a comment. GitHub does not suggest an App's name while you type, so it is a user account of its own. `factory-comment` in `keelgate/triggers.yaml` names it too, and lists in `senderRestriction.ids` everyone who may ask the bot. Add a person there when one joins. Do not use `roles` there: the bot's account is a member as well, and its own comments would start runs. When the comment token expires, comments fail and tickets stand still, so replace it before that day. `people` are the logins to ask.
4.  **Make the labels,** with `gh` signed in as someone who may write to the repository:

    ```bash
    python3 flow.py labels
    ```
5.  **Import the agents.** In `keelgate/agents.yaml`, set `model` to virtual models that your keelgate has, and the budgets to what you want to spend. Then, in the console, open **Factories**, choose **Import factory** and pick this repository. It reads [`keelgate.yml`](keelgate.yml), shows what would change and imports it. The triggers use the GitHub integration of the console with the name `github-evoelsewhere`. New triggers are turned off: turn them on under **Triggers**.

    With **Sync automatically**, a merge into the default branch changes the agents within about a minute, up to the rights of the person who turned it on. So do step 1 first.

    `keelgate apply` works too. The files then need an `Integration` named `github-evoelsewhere` that is declared in a file as well. Copy the three files into the directory that you apply already, beside your tenant: it deletes what its directory no longer declares. It leaves items that came from a repository alone.
6.  **Try it** with a small issue, and read what each station wrote before you give it a second one.

The sizes in `keelgate/environments.yaml` fit a host with 7.2 GiB for agents. A workshop run takes 5.6 GiB with its agent and its services, a desk run 1.5, so one of each fits. A run that finds no room waits in the queue, for a day if it must, and starts when a finished run gave its memory back. So tickets on such a host are worked on one after the other. On a larger one, raise `size`, let `risk-reviewer` use `factory-dev` too, and raise `maxConcurrentRuns`.

## What people see beside an issue

| Field | Who fills it in |
| --- | --- |
| Type | the first agent, from the labels: `bug` is a Bug, `enhancement` a Feature, anything else a Task |
| Priority, Effort | the first agent. `stations/README.md` says what the values mean. A value that a person set stays |
| Status on the project board | `flow.py`, with each move: In progress until the build is handed on, In review until it is merged. The board moves a closed issue to Done itself |
| Relationships | `flow.py`, when `scoper` splits an issue: the parts are its sub-issues, and each is blocked by the one before |
| Development | GitHub, from `Closes #<issue>` in the pull request |
| Assignees, Milestone, dates | a person. The parts of a split issue take over its milestone |

`flow.json` holds the ids of the fields, and the number and the columns of the board. The labels stay the state: moving a card by hand moves nothing. If the board cannot be written, `flow.py` prints a warning and the ticket goes on. That is so until the GitHub App has the organization permission for projects.
