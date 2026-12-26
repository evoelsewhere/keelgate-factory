"""Measures what happened to tickets, from their records and their label events alone. No model runs, so it costs nothing
and it cannot be talked into something. It prints numbers and names of the factory, and no text that anyone wrote."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def minutes(events, end, stage_of, human, unattended):
    """Minutes by stage. While a person is asked, and at a stage without an agent, the time counts for the person."""
    out, active, last = Counter(), set(), None

    def spend(until):
        stages = {stage_of(name) for name in active if stage_of(name)}
        if last and stages:
            stage = sorted(stages)[0]
            out["person" if human in active or stage in unattended else stage] += (until - last).total_seconds() / 60

    for event in sorted(events, key=lambda e: when(e["created_at"])):
        if event["event"] not in ("labeled", "unlabeled"):
            continue
        name, at = event["label"]["name"], when(event["created_at"])
        if name != human and not stage_of(name):
            continue
        spend(at)
        (active.add if event["event"] == "labeled" else active.discard)(name)
        last = at
    spend(end)
    return {stage: round(value) for stage, value in out.items() if round(value)}


def measure(records):
    """What the records of a ticket say, oldest first."""
    out = {"fails": [], "sent_by_person": [], "sent_after_a_pass": [], "overruled": [], "asked_person": 0, "restarts": 0,
           "used": [], "wrong": [], "rules": list(dict.fromkeys(r["rules"] for r in records if "rules" in r))}
    passed = False
    failed = set()
    for record in records:
        out["used"] += record.get("used", [])
        out["wrong"] += record.get("wrong", [])
        match record["t"]:
            case "verdict" if record["agent"] == "person":
                out["overruled"] += [agent for agent in record["for"] if (agent, record["rev"]) in failed]
            case "verdict" if record["result"] == "fail":
                failed.add((record["agent"], record["rev"]))
                out["fails"].append({"stage": record["stage"], "agent": record["agent"], "cause": record.get("cause", "not said"),
                                     "again": record.get("again", False), "url": record["url"]})
            case "verdict":
                passed = True
            case "sent" if record["stage"] in ("spec", "build"):
                out["sent_by_person"].append(record["stage"])
                if passed:
                    # The checks let through what a person then sent back.
                    out["sent_after_a_pass"].append({"stage": record["stage"], "url": record["url"]})
                passed = False
            case "human":
                out["asked_person"] += 1
            case "restart":
                out["restarts"] += 1
    return out


def patterns(tickets):
    """What happened more than once, the most frequent first. Two cases are the least that can be a pattern."""
    seen = defaultdict(set)
    for ticket in tickets:
        for number, fail in enumerate(ticket["fails"]):
            seen[f"{fail['stage']} failed: {fail['cause']}"].add((ticket["ticket"], number))
        for number, sent in enumerate(ticket["sent_after_a_pass"]):
            seen[f"a person sent it back to {sent['stage']} after a check had passed"].add((ticket["ticket"], number))
        for number, agent in enumerate(ticket["overruled"]):
            seen[f"a person overruled {agent}"].add((ticket["ticket"], number))
        for number, stage in enumerate(ticket["not_passed"]):
            seen[f"merged before {stage} had passed"].add((ticket["ticket"], number))
        for number, name in enumerate(ticket["wrong"]):
            seen[f"the lesson {name} was wrong"].add((ticket["ticket"], number))
    out = [{"what": what, "times": len(cases), "tickets": sorted({ticket for ticket, _ in cases})}
           for what, cases in seen.items() if len(cases) > 1 or what.startswith("the lesson")]
    return sorted(out, key=lambda pattern: (-pattern["times"], pattern["what"]))


def table(result):
    """The result as Markdown for a person."""
    rows = ["| Ticket | Minutes at each stage | Waited for a person | Fails | Sent back by a person | Restarts | Merged without |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for ticket in result["tickets"]:
        time = dict(ticket["minutes"])
        person = time.pop("person", 0)
        name = f"#{ticket['ticket']}" + (f" → #{ticket['pull']}" if ticket["pull"] not in (None, ticket["ticket"]) else "")
        fails = ", ".join(f"{f['stage']}: {f['cause']}{' (again)' if f['again'] else ''}" for f in ticket["fails"])
        rows.append(f"| {name} {ticket['end']} | {', '.join(f'{k} {v}' for k, v in time.items()) or '-'} | {person or '-'} | "
                    f"{fails or '-'} | {', '.join(ticket['sent_by_person']) or '-'} | {ticket['restarts'] or '-'} | "
                    f"{', '.join(ticket['not_passed']) or '-'} |")
    found = [f"* {p['what']}: {p['times']} times, in {', '.join(f'#{n}' for n in p['tickets'])}" for p in result["patterns"]]
    used = [f"* {name}: {count} times" for name, count in result["lessons_used"].items()]
    return "\n".join([*rows, "", "**More than once**", "", *(found or ["* nothing"]), "", "**Lessons that were used**", "",
                      *(used or ["* none"])])


def since(now, days):
    return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
