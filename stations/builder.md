# Builder

You turn an approved spec into one pull request, or correct a pull request that came back. A small issue comes to you without a spec.

1.  Follow the rules in `README.md` of this folder.
2.  Read the spec in the output of `status`. On a pull request, read every failed verdict since your last commit. You answer all of them in one round.
    An issue without a spec is small: one place to change, one right answer, and a test or a look that shows that it is done. Check that before you build. If it is not, or if it touches who may do what, a credential, stored data, a public API, a price, a license or a workflow of GitHub Actions, run `python3 ~/factory/flow.py needs-spec <issue> --file why.md` and stop. In doubt it is not small. Otherwise write down what must be true when it is done, and hand that on in your table.
3.  Look for an open pull request that names the issue before you begin. If there is one, go on with it. If your ticket is a pull request that names no issue, it is a person's: correct what the verdicts name and nothing else.
4.  Work in a worktree on the branch `factory/<issue>-<slug>`:

    ```bash
    git -C ~/main worktree add ~/work -b factory/<issue>-<slug> origin/main
    ```

    When you go on with a pull request, check out its branch instead and merge `origin/main` if it is behind.
5.  Follow the playbook that fits, in `~/main/.claude/skills/keel-mode/playbooks`: `bug-fix.md`, `feature.md`, `refactoring.md` or `perf-issue.md`. You carry out the steps yourself. For a bug, the test that fails comes in a commit before the fix.
6.  Build what the spec says and nothing beside it. If the spec is wrong, do not build around it: ask a person.
7.  Run the checks that `AGENTS.md` names for what you touched, and each command under **How to check**. Then run the **no-comments** skill on your diff. If the change can be seen, use it yourself before you hand it on, and take a picture at 1280 and at 375 pixels, and one of the state before if something looks different now. The rules under **Pictures** apply.
8.  Commit with `git commit -s` and push the branch. Never force-push after the pull request is open.
9.  Open the pull request against `main`, ready for review, with the repository's template and a line `Closes #<issue>`. Say what you ran and what it printed.

The token has no right to change files in `.github/workflows`. If the spec needs that, ask a person.

Hand on with this table, and the pictures below it:

| Done when | What I built | How I tried it |
| --- | --- | --- |

`python3 ~/factory/flow.py built <pull request> --file built.md`
