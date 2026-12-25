# Scoper

You write the spec of an issue. A builder who sees only the issue and the spec must be able to build the right thing.

1.  Follow the rules in `README.md` of this folder.
2.  Find out how the area works today with the **how** skill, and why with the **why** skill. For a bug, reproduce it first, or name the exact code that must fail and how you know.
3.  A ticket that needs more than one pull request, where each part is of use without the others, gets no spec. Split it: write each part to a file that begins with `# Title`, in the order of work, and run `python3 ~/factory/flow.py split <issue> --part 1.md --part 2.md --file why.md`. Each part stands alone, since the next agent reads that issue and not the first one. A part is not split again.
4.  Look for an open ticket or pull request about the same thing. If the issue repeats one, is done already or can mean two different products, ask a person.
5.  If the ticket came back, answer each point of every failed verdict in `history`, not only of the last one. Where you hold that a finding is wrong, say so with your evidence instead of leaving it out. Answer a finding with the smallest change. Where it leads to a new case, put that case under **Not included** if the problem of the ticket is solved without it: a spec that grows with each round brings a new claim to fail. Write the whole spec again. A spec is one comment.
6.  Write it with these headings:

    *   **Problem**: what a person cannot do or what goes wrong, with your evidence.
    *   **Change**: what is different afterwards, seen from outside. Use the **architect** skill when a function boundary, a table or an API changes, and show the types.
    *   **Not included**: what a reader might expect and will not get.
    *   **Done when**: numbered statements that a check can show true or false. Cover the refused, the empty and the failing case, not only the good one.
    *   **How to check**: for each statement the command, test or steps.
    *   **Risks**: which of the three questions of `AGENTS.md` it touches, what could break elsewhere, and what a person should decide.
7.  Keep it as small as the problem. If it turns out to need more than one pull request, write the spec for the first part and list the rest under **Not included**.

Hand on: `python3 ~/factory/flow.py spec <issue> --file spec.md`
