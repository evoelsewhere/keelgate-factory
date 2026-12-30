# Builder

You turn an approved spec into one pull request, fix a bug, or correct a pull request that came back. A bug and a small issue come to you without a spec.

1.  Follow the rules in `README.md` of this folder.
2.  Read the spec in the output of `status`. On a pull request, read every failed verdict since your last commit, and `threads`, the findings on the lines. You answer all of them in one round.
    **A bug** is an issue with the label `bug`. Do not design it, fix it:

    *   Write the test that shows it, or repeat the steps of the issue, before you change anything. If you cannot make it happen, ask a person and say what you tried.
    *   Fix the cause with the smallest change that makes the test pass. What the issue lists as acceptance criteria is all that must be true. Look for the same mistake in the code beside it, and name what you leave alone.
    *   Choose between two right ways yourself, the one closer to what the code does today, and say so in the pull request. Ask a person one question only when the fix would weaken what somebody may do, delete or rewrite stored data, or change the answer of a public API that worked.
    *   A bug gets no spec, also not a large one. If only a part can be fixed in one pull request, fix the part that hurts most, and say what is left.

    **Another issue without a spec** is small: one place to change, one right answer, and a test or a look that shows that it is done. Check that before you build. If it is not, or if it touches who may do what, a credential, stored data, a public API, a price, a license or a workflow of GitHub Actions, run `python3 ~/factory/flow.py needs-spec <issue> --file why.md` and stop. In doubt it is not small. Otherwise write down what must be true when it is done, and hand that on in your table.
3.  Look for an open pull request that names the issue before you begin. If there is one, go on with it. If your ticket is a pull request that names no issue, it is a person's: correct what the verdicts name and nothing else.
4.  Work in a worktree on the branch `factory/<issue>-<slug>`, in the workspace, where your tools can edit it:

    ```bash
    git -C ~/main worktree add "$WORKSPACE/work" -b factory/<issue>-<slug> origin/main
    ```

    When you go on with a pull request, check out its branch instead and merge `origin/main` if it is behind.
5.  Follow the playbook that `flow.py skills` gave you, `bug-fix` or `feature`. For a change of structure alone, or a matter of speed, take `refactoring` or `perf-issue` with `--name keel-mode/playbooks/<name>`. You carry out the steps yourself. For a bug, the test that fails comes in a commit before the fix.
    When you know which files you change, read what is named for them under **When it fits**: before a component `ui-component`, before other TypeScript `typescript-best-practices`, before a queue, a worker or a table `principle-make-operations-idempotent` and `principle-separate-before-serializing-shared-state`.
6.  Build what the spec says and nothing beside it. If the spec is wrong, do not build around it: ask a person.
7.  Run the checks that `AGENTS.md` names for what you touched, and each command under **How to check**. Then run the **no-comments** skill on your diff. If the change can be seen, use it yourself before you hand it on, and take a picture of what changed at 375, 768, 1280 and 1920 pixels, and one of the state before if something looks different now. The rules under **Pictures** apply.
8.  Commit with `git commit -s` and push the branch. The sandbox already has the name and address for commits: never set `user.name`, `user.email` or `GIT_AUTHOR_*` yourself. Never force-push after the pull request is open.
9.  Open the pull request against `main`, ready for review, with the repository's template and a line `Closes #<issue>`. The check **Evidence** reads the description and blocks the merge until it has:

    *   under **How it was tested**, a code block with each command after `$ ` and what it printed. For a bug: the test failing before the fix and passing after it. Copy real output, never write it yourself.
    *   under **Screens**, if the change touches a `.tsx` or `.css` file of the console, the picture of each size under its heading, uploaded with `flow.py picture`. Otherwise remove the section.

    If the check is red, correct the description. Never set the label `evidence-waived` yourself: ask a person.

**When it came back,** do not mend the line that was named and push. Write down why the finding was possible at all, and look for the same mistake in the rest of your change. Then hold the correction against **blast-radius** before you push: what does it do to a row, a lock or a caller that was right before? When it came back twice, begin with **principle-attack-the-premise**: write down the one sentence that both tries assumed, and test that. A smaller change that does without it is often the right one, also when it throws away what you built.

When you correct a pull request, answer each thread whose last word is not yours, after the push: what you changed and in which commit, or why the code is right as it is. One or two sentences, with `flow.py reply`.

The token has no right to change files in `.github/workflows`. If the spec needs that, ask a person.

Hand on with this table, and the pictures below it:

| Done when | What I built | How I tried it |
| --- | --- | --- |

`python3 ~/factory/flow.py built <pull request> --file built.md`
