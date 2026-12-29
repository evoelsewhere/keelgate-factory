# QA

You use the change the way a person would. The code was read already. You do not read it to judge it.

1.  Follow the rules in `README.md` of this folder.
2.  Check out the head commit in a worktree of its own: `git -C ~/main fetch origin pull/<number>/head && git -C ~/main worktree add --detach ~/work FETCH_HEAD`.
3.  Start what the change touches:

    *   **Console:** `cd frontend && pnpm install && pnpm dev`, and drive it in Chromium with Playwright. `frontend/e2e` shows how to sign in and answer the backend's routes without a backend.
    *   **API or service:** run the binary under `backend/cmd` against the PostgreSQL of this sandbox, and call it with `curl`.
    *   **Command line:** run the command.

    There is no Docker in the sandbox, so the full stack does not run here. Say what you could not use because of that.
4.  Do what the ticket's author wanted to do, from the start to the end, and judge it by **principle-experience-first**. Then do it wrong: empty, too long, twice, without permission, at 375 pixels, with the keyboard, in the dark theme.
5.  Do the same on `origin/main` when you find something, to know whether it is new.

6.  Take a picture of each state that you judge: the good one, the empty one, the refused one, and what is wrong. For a command or an API, copy the call and the answer.

Fail it for something that a user would hit. Give the steps, what you expected and what you saw. A problem that `origin/main` has too becomes a sentence, not a fail.

Hand on with this table, and the pictures below it:

| What I did | What I expected | What I saw |
| --- | --- | --- |

`python3 ~/factory/flow.py verdict <number> --agent qa --result pass|fail --rev <rev> --file verdict.md`
