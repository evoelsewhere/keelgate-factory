#!/usr/bin/env python3
"""Moves a ticket from station to station. The factory's agents call it, and nothing else moves a stage label.

Each verdict is a comment of the bot. Its last line holds a record that only this script writes and reads, so the
comments are the whole state. A verdict counts for one revision: the spec comment on an issue, the head commit on a
pull request. See README.md in this folder.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "stage:"
HUMAN = "needs:human"
MARK = "<!-- keelgate-flow "
RECORD = re.compile(r"<!-- keelgate-flow (\{.*\}) -->\s*\Z")
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.IGNORECASE)
MAX_COMMENT = 60000
PICTURES = {".png", ".jpg", ".jpeg", ".gif"}
MAX_PICTURE = 3_000_000


class Refused(Exception):
    """The ticket is not in a state that allows the command. The agent stops and changes nothing."""


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(f"GitHub answered {status}: {message}")
        self.status = status


class GitHub:
    """GitHub's REST API through gh, which the sandbox's proxy signs in."""

    def call(self, method, path, body=None):
        cmd = ["gh", "api", "--method", method, path]
        if body is not None:
            cmd += ["--input", "-"]
        done = subprocess.run(cmd, input=None if body is None else json.dumps(body), capture_output=True,
                              text=True, encoding="utf-8", timeout=60)
        if done.returncode != 0:
            found = re.search(r"HTTP (\d{3})", done.stderr)
            raise ApiError(int(found.group(1)) if found else 0, done.stderr.strip()[:500])
        return json.loads(done.stdout) if done.stdout.strip() else None

    def pages(self, path):
        page, out = 1, []
        while True:
            got = self.call("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            out += got
            if len(got) < 100:
                return out
            page += 1


class Ticket:
    """An issue or a pull request, with the records its comments hold."""

    def __init__(self, flow, number):
        self.flow, self.number = flow, number
        item = flow.gh.call("GET", f"{flow.repo}/issues/{number}")
        self.id, self.open, self.title, self.body = item["id"], item["state"] == "open", item["title"], item["body"] or ""
        self.url = item["html_url"]
        self.labels = [label["name"] for label in item["labels"]]
        self.kind = "pull" if item.get("pull_request") else "issue"
        pull = flow.gh.call("GET", f"{flow.repo}/pulls/{number}") if self.kind == "pull" else None
        self.author = item["user"]["login"]
        self.records, self.spec = [], None
        for comment in flow.gh.pages(f"{flow.repo}/issues/{number}/comments"):
            # Anyone can write a comment that looks like a record. Only the bot's count.
            if comment["user"]["login"] != flow.config["bot"]:
                continue
            found = RECORD.search(comment["body"] or "")
            if not found:
                continue
            record = json.loads(found.group(1))
            self.records.append(record)
            if record["t"] == "spec" or record.get("spec"):
                self.spec = {"id": comment["id"], "url": comment["html_url"], "body": comment["body"][:found.start()].strip()}
        self.rev = pull["head"]["sha"] if pull else str(self.spec["id"]) if self.spec else None
        self.base = pull["base"]["ref"] if pull else None
        closes = CLOSES.search(self.body) if pull else None
        self.issue = int(closes.group(1)) if closes else None if pull else number

    @property
    def stage(self):
        stages = [name[len(PREFIX):] for name in self.labels if name.startswith(PREFIX)]
        if len(stages) > 1:
            raise Refused(f"#{self.number} has more than one stage label: {', '.join(stages)}. A person must remove one.")
        return stages[0] if stages else None

    @property
    def needs_human(self):
        return HUMAN in self.labels

    @property
    def part_of(self):
        """The issue that this one was split from. Only the bot's own issue can say so."""
        found = RECORD.search(self.body) if self.author == self.flow.config["bot"] else None
        return json.loads(found.group(1))["of"] if found else None

    @property
    def parts(self):
        return next((r["parts"] for r in reversed(self.records) if r["t"] == "split"), [])

    @property
    def stuck(self):
        """Its checks failed more often than flow.json allows."""
        return len(self.failed_revisions()) > self.flow.config["returns"]

    def rerouted(self):
        """The coordinator changed its direction once since a person last sent it on."""
        since = []
        for record in self.records:
            since = [] if record["t"] == "sent" else [*since, record]
        return any(r["t"] == "route" and r["stuck"] for r in since)

    def verdicts(self, stage):
        """The verdicts of a stage that still count, oldest first. Sending a ticket to a stage clears that stage and
        the ones after it."""
        out = []
        for record in self.records:
            if record["t"] == "sent" and self.flow.index(record["stage"]) <= self.flow.index(stage):
                out = []
            elif record["t"] == "verdict" and record["stage"] == stage:
                out.append(record)
        return out

    def results(self, stage):
        """Result by agent for the present revision. A person's word stands for the agents it was given for."""
        return {agent: v["result"] for v in self.verdicts(stage) if v["rev"] == self.rev
                for agent in v.get("for", [v["agent"]])}

    def passed(self, stage):
        results = self.results(stage)
        return all(results.get(agent) == "pass" for agent in self.flow.stage(stage)["agents"])

    def failed_revisions(self):
        """The revisions that failed since a person last sent the ticket on. Two agents that fail one revision count
        once."""
        revs = set()
        for record in self.records:
            if record["t"] == "sent":
                revs = set()
            elif record["t"] == "verdict" and record["result"] == "fail":
                revs.add(record["rev"])
        return revs

    def restarts(self, stage):
        count = 0
        for record in self.records:
            if record["t"] == "sent":
                count = 0
            elif record["t"] == "restart" and record["stage"] == stage and record["rev"] == self.rev:
                count += 1
        return count


class Flow:
    def __init__(self, config, gh, say=print):
        self.config, self.gh, self.say = config, gh, say
        self.repo = f"/repos/{config['repo']}"
        self.names = [s["name"] for s in config["stages"]]

    # ── the stations ────────────────────────────────────────────────────────

    def index(self, name):
        return self.names.index(name)

    def stage(self, name):
        if name not in self.names:
            raise Refused(f"There is no stage {name}. The stages are {', '.join(self.names)}.")
        return self.config["stages"][self.index(name)]

    def checks(self, kind):
        """The stages that judge the work of the first one, in order: on an issue the spec, on a pull request the
        build."""
        return [s["name"] for s in self.config["stages"] if s["on"] == kind and s["agents"]][1:]

    def work(self, kind):
        return next(s["name"] for s in self.config["stages"] if s["on"] == kind and s["agents"])

    def target(self, ticket):
        """The first check the present revision has not passed, or the stage after the last check."""
        for name in self.checks(ticket.kind):
            if not ticket.passed(name):
                return name
        return self.names[self.index(self.checks(ticket.kind)[-1]) + 1]

    # ── writing ─────────────────────────────────────────────────────────────

    def comment(self, ticket, text, record):
        # A quoted record must not read as one.
        text = text.strip().replace(MARK, "<!- keelgate-flow ")
        if len(text) > MAX_COMMENT:
            raise Refused(f"The text has {len(text)} characters. A comment holds {MAX_COMMENT}. Shorten it.")
        body = f"{text}\n\n{MARK}{json.dumps(record, sort_keys=True)} -->"
        made = self.gh.call("POST", f"{self.repo}/issues/{ticket.number}/comments", {"body": body})
        if made["user"]["login"] != self.config["bot"]:
            raise Refused(f"The comment came from {made['user']['login']}, and flow.json names {self.config['bot']} as the "
                          "bot. Records of another account do not count. Correct flow.json.")
        return made

    def label(self, ticket, stage, again=False):
        """Makes stage the ticket's only stage label, in one call. GitHub sends the event that starts the next agent
        only when a label is new, so a second run of a stage takes the label off first."""
        others = [name for name in ticket.labels if not name.startswith(PREFIX) and name != HUMAN]
        new = PREFIX + stage
        if new in ticket.labels and again:
            self.gh.call("PUT", f"{self.repo}/issues/{ticket.number}/labels", {"labels": others})
        self.gh.call("PUT", f"{self.repo}/issues/{ticket.number}/labels", {"labels": [*others, new]})
        ticket.labels = [*others, new]
        agents = self.stage(stage)["agents"]
        self.say(f"#{ticket.number} is now at {new}. " + (f"Next: {' and '.join(agents)}." if agents else "No agent starts."))
        self.project(ticket, self.stage(stage)["status"])

    def ask_person(self, ticket, why):
        people = " ".join("@" + p for p in self.config["people"])
        self.comment(ticket, f"**This needs a person.** {why}\n\n{people} Reply with a comment that mentions the bot, "
                             "and say what to do.", {"t": "human", "stage": ticket.stage, "rev": ticket.rev})
        self.gh.call("POST", f"{self.repo}/issues/{ticket.number}/labels", {"labels": [HUMAN]})
        self.say(f"#{ticket.number} waits for a person.")
        self.project(ticket, self.config["human_status"])

    def project(self, ticket, status):
        """Shows the station on the project board. The labels are the state, so a board that cannot be written stops
        nothing."""
        project = self.config["project"]
        if not project["number"] or not ticket.issue:
            return
        base = f"/orgs/{project['org']}/projectsV2/{project['number']}"
        try:
            field = next(f for f in self.gh.pages(f"{base}/fields") if f["name"] == project["field"])
            option = next(o["id"] for o in field["options"] if o["name"]["raw"].lower() == status.lower())
            issue = ticket.id if ticket.kind == "issue" else self.gh.call("GET", f"{self.repo}/issues/{ticket.issue}")["id"]
            item = self.gh.call("POST", f"{base}/items", {"type": "Issue", "id": issue})
            self.gh.call("PATCH", f"{base}/items/{item['id']}", {"fields": [{"id": field["id"], "value": option}]})
        except StopIteration:
            self.say(f"warning: the project has no option {status!r} in its field {project['field']!r}.")
        except (ApiError, KeyError, TypeError) as err:
            self.say(f"warning: the project was not updated: {err}")

    # ── moving ──────────────────────────────────────────────────────────────

    def settle(self, number, stage):
        """Moves the ticket when every agent of its stage has judged the present revision."""
        ticket = Ticket(self, number)
        if ticket.stage != stage or ticket.needs_human:
            return False
        results = ticket.results(stage)
        waiting = [a for a in self.stage(stage)["agents"] if a not in results]
        if waiting:
            self.say(f"#{number} stays at {stage}. It waits for {', '.join(waiting)}.")
            return False
        if ticket.passed(stage):
            self.label(ticket, self.target(ticket))
        elif not ticket.issue:
            # A person asked for checks of a pull request that is no ticket. Its branch is theirs.
            self.ask_person(ticket, f"{stage} found something, and this pull request belongs to no issue. Correct it, or "
                                    "tell the bot to have it corrected.")
        elif ticket.stuck and not ticket.rerouted():
            self.label(ticket, "triage")
        elif ticket.stuck:
            self.ask_person(ticket, f"It failed {len(ticket.failed_revisions())} times, last at {stage}.")
        else:
            self.label(ticket, self.work(ticket.kind))
        return True

    # ── commands ────────────────────────────────────────────────────────────

    def status(self, number):
        ticket = Ticket(self, number)
        out = {
            "number": number, "kind": ticket.kind, "url": ticket.url, "title": ticket.title, "open": ticket.open,
            "stage": ticket.stage, "needs_human": ticket.needs_human, "rev": ticket.rev, "issue": ticket.issue,
            "failed_revisions": len(ticket.failed_revisions()), "returns_allowed": self.config["returns"],
            "stuck": ticket.stuck, "part_of": ticket.part_of, "parts": ticket.parts,
            "verdicts": {name: ticket.results(name) for name in self.checks(ticket.kind)},
        }
        spec = ticket.spec if ticket.kind == "issue" else Ticket(self, ticket.issue).spec if ticket.issue else None
        out["spec"] = spec
        self.say(json.dumps(out, indent=2, ensure_ascii=False))

    def to_route(self, number):
        """The ticket, if the coordinator may decide where it goes: at triage, or an issue that a person who can write
        just opened."""
        ticket = Ticket(self, number)
        if ticket.needs_human:
            raise Refused(f"#{number} waits for a person.")
        if not ticket.open:
            raise Refused(f"#{number} is closed.")
        if ticket.stage == "triage":
            return ticket
        if ticket.stage or ticket.records or ticket.kind == "pull":
            raise Refused(f"#{number} is at {ticket.stage}, not at triage.")
        if ticket.part_of:
            raise Refused(f"#{number} is a part of #{ticket.part_of}, and its turn has not come.")
        if not self.may_write(ticket.author):
            raise Refused(f"@{ticket.author} opened #{number} and cannot write to the repository. A person who can must "
                          f"set {PREFIX}triage.")
        return ticket

    def route(self, number, stage, text):
        """Sends a ticket from triage to the station that works on it next."""
        ticket = self.to_route(number)
        if stage not in ("spec", "build"):
            raise Refused(f"A ticket goes from triage to spec or to build, not to {stage}.")
        small = ticket.kind == "issue" and stage == "build"
        if small and ticket.spec:
            raise Refused(f"#{number} has a spec, and only its checks lead from there to build.")
        issue = ticket
        if ticket.kind == "pull" and stage == "spec":
            if not ticket.issue:
                raise Refused(f"The description of #{number} names no issue, so there is no spec to write again.")
            issue = Ticket(self, ticket.issue)
            if issue.stage or issue.needs_human or not issue.open:
                raise Refused(f"#{issue.number} is closed, waits for a person or is at a stage already.")
        way = self.names[self.index(stage):]
        agents = " and ".join(self.stage(stage)["agents"])
        text = f"**Routed to `{agents}`** (coordinator)\n\n{text}\n\nThe way from here: {', '.join(way)}."
        # On the short way the text is the builder's whole order, so it stands in for the spec.
        self.comment(ticket, text, {"t": "route", "to": stage, "stuck": ticket.stuck, "spec": small})
        if issue is not ticket:
            self.comment(issue, f"From #{number}:\n\n{text}", {"t": "route", "to": stage, "stuck": issue.stuck, "spec": False})
        self.label(issue, stage)
        if issue is not ticket:
            self.unstage(ticket)

    def unstage(self, ticket):
        rest = [name for name in ticket.labels if not name.startswith(PREFIX)]
        self.gh.call("PUT", f"{self.repo}/issues/{ticket.number}/labels", {"labels": rest})
        ticket.labels = rest

    def split(self, number, parts, text):
        """Makes an issue of each part and starts the first one. The others follow one after the other."""
        ticket = self.to_route(number)
        if ticket.kind == "pull":
            raise Refused(f"#{number} is a pull request. Route it to spec, and split the issue there.")
        if ticket.part_of:
            raise Refused(f"#{number} is a part of #{ticket.part_of}. A part is not split again. Ask a person if it is too large.")
        if ticket.parts:
            raise Refused(f"#{number} was split before.")
        if not 2 <= len(parts) <= self.config["parts"]:
            raise Refused(f"A ticket is split into 2 to {self.config['parts']} parts, not {len(parts)}. Ask a person if it needs more.")
        drafts = []
        for part in parts:
            title, _, body = part.strip().partition("\n")
            if not title.startswith("# ") or not body.strip():
                raise Refused("A part begins with its title as `# Title`, and its text follows.")
            drafts.append((title[2:].strip(), body.strip().replace(MARK, "<!- keelgate-flow ")))
        kinds = [name for name in ticket.labels if not name.startswith(PREFIX) and name != HUMAN]
        made = []
        try:
            for title, body in drafts:
                record = json.dumps({"t": "part", "of": number}, sort_keys=True)
                issue = self.gh.call("POST", f"{self.repo}/issues", {
                    "title": title, "body": f"{body}\n\nPart of #{number}.\n\n{MARK}{record} -->", "labels": kinds})
                made.append(issue["number"])
            rows = "\n".join(f"{i}. #{n}" for i, n in enumerate(made, 1))
            self.comment(ticket, f"**Split into {len(made)} parts** (coordinator)\n\n{text}\n\n{rows}\n\nThey are worked on "
                                 "in this order. Each begins when the one before it is closed.", {"t": "split", "parts": made})
        except ApiError:
            if made:
                # A second try would make the same issues again.
                self.ask_person(ticket, f"GitHub failed while this was split. Made so far: {', '.join(f'#{n}' for n in made)}.")
            raise
        self.label(ticket, "parts")
        self.next_part(Ticket(self, number))

    def next_part(self, parent):
        """Starts the first open part, unless it was started before. Returns whether it changed something."""
        for number in parent.parts:
            part = Ticket(self, number)
            if not part.open:
                continue
            events = self.gh.pages(f"{self.repo}/issues/{number}/events")
            if part.needs_human or any(e["event"] == "labeled" and e["label"]["name"].startswith(PREFIX) for e in events):
                return False
            self.label(part, "triage")
            return True
        self.ask_person(parent, "All its parts are closed. Close it, or say what is missing.")
        return True

    def give_spec(self, number, text):
        ticket = self.at(number, "spec")
        self.comment(ticket, text, {"t": "spec"})
        ticket = Ticket(self, number)
        self.label(ticket, self.target(ticket))

    def built(self, number, text):
        ticket = Ticket(self, number)
        if ticket.kind != "pull" or not ticket.open:
            raise Refused(f"#{number} is not an open pull request.")
        if not ticket.issue and ticket.stage != "build":
            raise Refused(f"The description of #{number} names no issue. Add a line `Closes #<issue>`.")
        issue = Ticket(self, ticket.issue) if ticket.issue else None
        if ticket.needs_human or issue and issue.needs_human:
            raise Refused("The ticket waits for a person.")
        if ticket.stage != "build" and not (ticket.stage is None and issue.stage == "build"):
            raise Refused(f"#{number} is at {ticket.stage} and #{issue.number} at {issue.stage}. Neither is at build.")
        if any("fail" in ticket.results(name).values() for name in self.checks("pull")):
            raise Refused(f"The commit {ticket.rev} already failed. Push the correction first.")
        self.comment(ticket, text, {"t": "built", "rev": ticket.rev})
        self.label(ticket, self.target(ticket))
        if issue and issue.stage:
            # The pull request carries the ticket from here.
            self.unstage(issue)

    def verdict(self, number, agent, result, rev, text):
        ticket = Ticket(self, number)
        stage = ticket.stage
        if stage not in self.checks(ticket.kind) or agent not in self.stage(stage)["agents"]:
            raise Refused(f"#{number} is at {stage}, which is not a station of {agent}.")
        if rev != ticket.rev:
            self.say(f"#{number} changed while you worked: you judged {rev}, and it is at {ticket.rev}.")
            if not ticket.needs_human:
                target = self.target(ticket)
                self.label(ticket, target, again=target == stage)
            raise Refused("Your verdict was not recorded. The new revision gets its own run.")
        if agent not in ticket.results(stage):
            title = "passed" if result == "pass" else "did not pass"
            self.comment(ticket, f"**{stage}: {title}** ({agent}, `{rev[:12]}`)\n\n{text}",
                         {"t": "verdict", "stage": stage, "agent": agent, "result": result, "rev": rev})
        self.settle(number, stage)

    def human(self, number, why):
        ticket = Ticket(self, number)
        if ticket.needs_human:
            raise Refused(f"#{number} already waits for a person.")
        self.ask_person(ticket, why)

    def send(self, number, stage, comment, text):
        """Carries out what a person asked: the ticket goes to a stage and starts with clean counts."""
        ticket = Ticket(self, number)
        by = self.asked(ticket, comment)
        target = self.stage(stage)
        if stage == "merge":
            raise Refused("A ticket reaches merge through its checks. Use approve for a check a person overrules.")
        if stage == "parts":
            raise Refused("Send it to triage. The coordinator splits it there.")
        if target["on"] not in (ticket.kind, "both") and not (ticket.kind == "issue" and stage == "build"):
            raise Refused(f"{stage} is a stage of {'a pull request' if target['on'] == 'pull' else 'an issue'}, and "
                          f"#{number} is not one.")
        self.comment(ticket, f"Sent to {stage} for @{by}.\n\n{text}", {"t": "sent", "stage": stage, "by": by, "comment": comment})
        self.label(ticket, stage, again=True)

    def approve(self, number, comment, text, instead=()):
        """Records a person's yes in place of the verdicts it accepts. The other agents of the stage still judge."""
        ticket = Ticket(self, number)
        by = self.asked(ticket, comment)
        stage = ticket.stage
        if stage not in self.checks(ticket.kind):
            raise Refused(f"#{number} is at {stage}, where there is nothing to approve. If the person answered a question, "
                          f"use send --stage {stage}, which starts the station again with the answer.")
        agents = self.stage(stage)["agents"]
        if not instead and len(agents) > 1:
            raise Refused(f"{stage} has {' and '.join(agents)}. Name with --agent whose finding the person accepts.")
        instead = list(instead or agents)
        for agent in instead:
            if agent not in agents:
                raise Refused(f"{stage} is not a station of {agent}.")
        self.comment(ticket, f"**{stage}: approved by @{by}** in place of {' and '.join(instead)}\n\n{text}",
                     {"t": "verdict", "stage": stage, "agent": "person", "for": instead, "result": "pass", "rev": ticket.rev,
                      "by": by, "comment": comment})
        ticket = Ticket(self, number)
        rest = [name for name in ticket.labels if name != HUMAN]
        self.gh.call("PUT", f"{self.repo}/issues/{number}/labels", {"labels": rest})
        self.project(ticket, self.stage(stage)["status"])
        self.settle(number, stage)

    def picture(self, number, path, alt):
        """Stores a picture in the evidence repository and prints the Markdown that shows it. GitHub's API takes no
        attachment, and a commit in the developed repository would need the right that also merges."""
        path = Path(path)
        if path.suffix.lower() not in PICTURES:
            raise Refused(f"{path.name} is not a picture. Take {', '.join(sorted(PICTURES))}.")
        data = path.read_bytes()
        if len(data) > MAX_PICTURE:
            raise Refused(f"{path.name} has {len(data)} bytes. A picture may have {MAX_PICTURE}. Make it smaller.")
        # The same picture gets the same name, so a second run stores nothing twice.
        name = f"{number}/{hashlib.sha256(data).hexdigest()[:12]}{path.suffix.lower()}"
        repo = self.config["evidence"]
        try:
            self.gh.call("PUT", f"/repos/{repo}/contents/{name}", {
                "message": f"Evidence for #{number}", "content": base64.b64encode(data).decode("ascii")})
        except ApiError as err:
            if err.status != 422:
                raise
        alt = alt.replace("[", "(").replace("]", ")")
        self.say(f"![{alt}](https://github.com/{repo}/blob/main/{name}?raw=true)")

    def asked(self, ticket, comment):
        """The login of the comment's author, who must be allowed to write to the repository. An agent cannot say that
        a person asked for something: it has to name the comment, and each comment counts once."""
        if any(record.get("comment") == comment for record in ticket.records):
            raise Refused(f"Comment {comment} was carried out before.")
        found = self.gh.call("GET", f"{self.repo}/issues/comments/{comment}")
        login = found["user"]["login"]
        if not found["issue_url"].endswith(f"/issues/{ticket.number}"):
            raise Refused(f"Comment {comment} is not on #{ticket.number}.")
        if found["user"]["type"] != "User":
            raise Refused(f"Comment {comment} is not from a person.")
        if "@" + self.config["mention"] not in found["body"]:
            raise Refused(f"Comment {comment} does not mention @{self.config['mention']}.")
        if not self.may_write(login):
            raise Refused(f"@{login} cannot write to the repository.")
        return login

    def may_write(self, login):
        found = self.gh.call("GET", f"{self.repo}/collaborators/{login}/permission")
        return found["permission"] in ("admin", "write")

    def watch(self, now=None):
        """Settles, restarts once or hands to a person every ticket that stands still."""
        now = now or datetime.now(timezone.utc)
        quiet = True
        for stage in self.config["stages"]:
            for item in self.gh.pages(f"{self.repo}/issues?state=open&labels={PREFIX}{stage['name']}"):
                quiet = not self.look(item["number"], stage, now) and quiet
        if quiet:
            self.say("Nothing stands still.")

    def look(self, number, stage, now):
        ticket = Ticket(self, number)
        name = stage["name"]
        if ticket.stage != name or ticket.needs_human:
            return False
        if name == "parts":
            return self.next_part(ticket)
        if not stage["agents"]:
            if self.target(ticket) == name:
                return False
            self.say(f"#{number} got a new commit after its review.")
            self.label(ticket, self.target(ticket))
            return True
        since = [e["created_at"] for e in self.gh.pages(f"{self.repo}/issues/{number}/events")
                 if e["event"] == "labeled" and e["label"]["name"] == PREFIX + name]
        minutes = (now - datetime.fromisoformat(max(since).replace("Z", "+00:00"))).total_seconds() / 60 if since else 0
        if minutes < stage["stuck_minutes"]:
            return False
        if name in self.checks(ticket.kind) and self.settle(number, name):
            return True
        if ticket.restarts(name) >= self.config["restarts"]:
            self.ask_person(ticket, f"It stood still at {name} again after a restart.")
            return True
        self.comment(ticket, f"No result at {name} for {int(minutes)} minutes. Started again.",
                     {"t": "restart", "stage": name, "rev": ticket.rev})
        self.label(ticket, name, again=True)
        return True

    def labels(self):
        wanted = [(PREFIX + s["name"], "1D76DB" if s["agents"] else "0E8A16", f"Factory: {s['status']}")
                  for s in self.config["stages"]]
        for name, color, description in [*wanted, (HUMAN, "D93F0B", "Factory: a person must answer")]:
            try:
                self.gh.call("POST", f"{self.repo}/labels", {"name": name, "color": color, "description": description})
                self.say(f"made {name}")
            except ApiError as err:
                if err.status != 422:
                    raise
                self.say(f"kept {name}")

    def at(self, number, stage):
        ticket = Ticket(self, number)
        if ticket.stage != stage:
            raise Refused(f"#{number} is at {ticket.stage}, not at {stage}.")
        if ticket.needs_human:
            raise Refused(f"#{number} waits for a person.")
        return ticket


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = top.add_subparsers(dest="command", required=True)

    def add(name, about, *, number=True, text=True):
        cmd = sub.add_parser(name, help=about)
        if number:
            cmd.add_argument("number", type=int, help="the issue or the pull request")
        if text:
            cmd.add_argument("--file", required=True, help="a Markdown file with the text of the comment")
        return cmd

    add("status", "print the ticket, its spec and its verdicts as JSON", text=False)
    cmd = add("route", "coordinator: send a ticket from triage to spec or build")
    cmd.add_argument("--to", required=True, choices=("spec", "build"))
    cmd = add("split", "coordinator: make an issue of each part and start the first")
    cmd.add_argument("--part", action="append", required=True, metavar="FILE",
                     help="a Markdown file with `# Title` in its first line. Repeat it for each part, in the order of work")
    add("spec", "scoper: post the spec and send it to its check")
    add("built", "builder: hand over the pull request")
    cmd = add("verdict", "a checking agent: post a verdict")
    cmd.add_argument("--agent", required=True)
    cmd.add_argument("--result", required=True, choices=("pass", "fail"))
    cmd.add_argument("--rev", required=True, help="the rev that status printed when you began")
    add("human", "any agent: stop and ask a person")
    cmd = add("send", "coordinator: send the ticket to a stage for a person")
    cmd.add_argument("--stage", required=True)
    cmd.add_argument("--comment", required=True, type=int, help="the id of the person's comment")
    cmd = add("approve", "coordinator: record a person's yes in place of an agent's verdict")
    cmd.add_argument("--comment", required=True, type=int, help="the id of the person's comment")
    cmd.add_argument("--agent", action="append", default=[],
                     help="whose finding the person accepts, where a stage has more than one agent. Repeat it for both")
    cmd = add("picture", "store a picture and print the Markdown that shows it in a comment", text=False)
    cmd.add_argument("picture", help="a PNG, JPEG or GIF")
    cmd.add_argument("--alt", required=True, help="what it shows, in a few words")
    add("watch", "watcher: move, restart or hand over what stands still", number=False, text=False)
    add("labels", "make the labels in the repository", number=False, text=False)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    config = json.loads(Path(os.environ.get("FLOW_CONFIG", Path(__file__).with_name("flow.json"))).read_text("utf-8"))
    flow = Flow(config, GitHub())
    try:
        text = Path(args.file).read_text("utf-8").strip() if getattr(args, "file", None) else ""
        if getattr(args, "file", None) and not text:
            raise Refused(f"{args.file} is empty.")
        match args.command:
            case "status": flow.status(args.number)
            case "route": flow.route(args.number, args.to, text)
            case "split": flow.split(args.number, [Path(p).read_text("utf-8") for p in args.part], text)
            case "spec": flow.give_spec(args.number, text)
            case "built": flow.built(args.number, text)
            case "verdict": flow.verdict(args.number, args.agent, args.result, args.rev, text)
            case "human": flow.human(args.number, text)
            case "send": flow.send(args.number, args.stage, args.comment, text)
            case "approve": flow.approve(args.number, args.comment, text, args.agent)
            case "picture": flow.picture(args.number, args.picture, args.alt)
            case "watch": flow.watch()
            case "labels": flow.labels()
    except Refused as err:
        print(f"refused: {err}", file=sys.stderr)
        return 3
    except (ApiError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
