#!/usr/bin/env python3
"""Moves a ticket from station to station. The factory's agents call it, and nothing else moves a stage label.

Each verdict is a comment of the bot. Its last line holds a record that only this script writes and reads, so the
comments are the whole state. A verdict counts for one revision: the spec comment on an issue, the head commit on a
pull request. See README.md in this folder.
"""

import argparse
import functools
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import lessons
import retro

PREFIX = "stage:"
# The label of a stage whose agent works already, because a person's comment or the triage started it. No trigger listens
# to it, so the agent does not start a second time.
DOING = "doing:"
HUMAN = "needs:human"
MARK = "<!-- keelgate-flow "
RECORD = re.compile(r"<!-- keelgate-flow (\{.*\}) -->\s*\Z")
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.IGNORECASE)
MAX_COMMENT = 60000
PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
# GitHub takes no larger one.
MAX_PICTURE = 10 * 1024 * 1024


@functools.cache
def rules_version():
    """The commit of this repository that the run works by: its rules, its lessons and the models in agents.yaml. Without
    it nobody could say later whether a change of the rules helped."""
    done = subprocess.run(["git", "-C", str(Path(__file__).parent), "rev-parse", "--short=12", "HEAD"],
                          capture_output=True, text=True, encoding="utf-8")
    return done.stdout.strip() or None


def is_stage(label):
    return label.startswith((PREFIX, DOING))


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
        return self.run(cmd, None if body is None else json.dumps(body))

    def upload(self, repo_id, path, kind):
        """Uploads a picture for a comment and returns its address, as a person does by dropping a file. GitHub documents
        no route for it. `gh issue comment --attach` calls this one."""
        query = urlencode({"name": path.name, "content_type": kind, "repository_id": repo_id})
        return self.run(["gh", "api", "--method", "POST", f"https://uploads.github.com/user-attachments/assets?{query}",
                         "-H", "Content-Type: application/octet-stream", "--input", str(path)])["url"]

    def run(self, cmd, text=None):
        done = subprocess.run(cmd, input=text, capture_output=True, text=True, encoding="utf-8", timeout=60)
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
        self.url, self.closed = item["html_url"], item.get("closed_at")
        self.labels = [label["name"] for label in item["labels"]]
        self.kind = "pull" if item.get("pull_request") else "issue"
        pull = flow.gh.call("GET", f"{flow.repo}/pulls/{number}") if self.kind == "pull" else None
        self.merged = bool(pull and pull.get("merged_at"))
        self.author = item["user"]["login"]
        # GitHub lets only people with triage rights assign a ticket, so the bot beside it is a person's order. A pull
        # request can name it as the reviewer too.
        given = item["assignees"] + (pull.get("requested_reviewers", []) if pull else [])
        self.assigned = flow.config["mention"] in [user["login"] for user in given]
        self.type = (item.get("type") or {}).get("name")
        self.milestone = (item.get("milestone") or {}).get("number")
        self.records, self.spec = [], None
        # The paths a pull request changes, read when a stage asks for them.
        self.files = None
        for comment in flow.gh.pages(f"{flow.repo}/issues/{number}/comments"):
            # Anyone can write a comment that looks like a record. Only a bot's count.
            if comment["user"]["login"] not in flow.config["bots"]:
                continue
            found = RECORD.search(comment["body"] or "")
            if not found:
                continue
            record = {**json.loads(found.group(1)), "at": comment["created_at"], "url": comment["html_url"]}
            self.records.append(record)
            if record["t"] == "spec":
                self.spec = {"id": comment["id"], "url": comment["html_url"], "body": comment["body"][:found.start()].strip()}
        self.rev = pull["head"]["sha"] if pull else str(self.spec["id"]) if self.spec else None
        self.base = pull["base"]["ref"] if pull else None
        closes = CLOSES.search(self.body) if pull else None
        self.issue = int(closes.group(1)) if closes else None if pull else number

    @property
    def stages(self):
        return [name.split(":", 1)[1] for name in self.labels if is_stage(name)]

    @property
    def stage(self):
        if len(self.stages) > 1:
            raise Refused(f"#{self.number} has more than one stage label: {', '.join(self.stages)}. A person must remove one.")
        return self.stages[0] if self.stages else None

    @property
    def needs_human(self):
        return HUMAN in self.labels

    @property
    def part_of(self):
        """The issue that this one was split from. Only a bot's own issue can say so."""
        found = RECORD.search(self.body) if self.author in self.flow.config["bots"] else None
        return json.loads(found.group(1))["of"] if found else None

    @property
    def parts(self):
        return next((r["parts"] for r in reversed(self.records) if r["t"] == "split"), [])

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

    def repeated(self, stage):
        """The agents whose fail of the present revision names a finding that an earlier revision failed for."""
        results = self.results(stage)
        return [v["agent"] for v in self.verdicts(stage)
                if v["rev"] == self.rev and v.get("again") and results[v["agent"]] == "fail"]

    def history(self):
        """What failed on the ticket and what people decided, oldest first. A run knows nothing of the runs before it,
        so without this it asks a settled question again."""
        out = []
        for r in self.records:
            match r["t"]:
                case "verdict" if r["agent"] == "person":
                    what = {"what": "a person approved", "by": r["by"], "for": r["for"]}
                case "verdict" if r["result"] == "fail":
                    what = {"what": "failed", "by": r["agent"], "cause": r.get("cause"), "again": r.get("again", False)}
                case "sent":
                    what = {"what": "a person sent it here", "by": r["by"]}
                case "human":
                    what = {"what": "a person was asked"}
                case _:
                    continue
            out.append({**what, "stage": r["stage"], "at": r["at"], "url": r["url"]})
        return out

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
        # The agent that runs the command. Its name heads each comment.
        self.who = None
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
        return self.stations(kind)[1:]

    def work(self, kind):
        return self.stations(kind)[0]

    def stations(self, kind):
        """The stages where agents work. At triage one of its agents is chosen, and the work begins after it."""
        return [s["name"] for s in self.config["stages"] if s["on"] == kind and s["agents"] and not s.get("one")]

    def station_of(self, agent, ticket):
        """Where an agent works on a ticket. po has one station on the issue and one on the pull request."""
        for name in self.stations(ticket.kind):
            if agent in self.stage(name)["agents"]:
                return name
        if ticket.kind == "issue" and agent in self.stage("build")["agents"]:
            return "build"
        raise Refused(f"{agent} has no station on {'a pull request' if ticket.kind == 'pull' else 'an issue'}.")

    def target(self, ticket):
        """The first check the present revision has not passed, or the stage after the last check."""
        for name in self.checks(ticket.kind):
            if not ticket.passed(name) and not self.skips(ticket, name):
                return name
        return self.names[self.index(self.checks(ticket.kind)[-1]) + 1]

    def skips(self, ticket, name):
        """Why a check is left out, or nothing: every file of the pull request is of the kind that flow.json names for the
        stage. The list of files decides, no agent does, and a person who sent the ticket to the stage gets it."""
        rule = self.stage(name).get("skip")
        if not rule or ticket.kind != "pull" or any(r["t"] == "sent" and r["stage"] == name for r in ticket.records):
            return None
        if ticket.files is None:
            found = self.gh.pages(f"{self.repo}/pulls/{ticket.number}/files")
            ticket.files = {path for f in found for path in (f["filename"], f.get("previous_filename")) if path}
        plain = all(any(re.search(where, path) for where in rule["where"]) for path in ticket.files)
        return rule["files"] if ticket.files and plain else None

    def is_bug(self, ticket):
        """A bug gets no spec and begins at build. The label is on the issue."""
        labels = ticket.labels
        if ticket.kind == "pull" and ticket.issue:
            item = self.gh.call("GET", f"{self.repo}/issues/{ticket.issue}")
            labels = [label["name"] for label in item["labels"]]
        return self.config["bug"] in labels

    # ── writing ─────────────────────────────────────────────────────────────

    def called(self, agents):
        return " and ".join(self.config["agents"][agent] for agent in agents)

    def comment(self, ticket, title, text, record=None):
        """Posts text under a heading that names the agent. All agents write with one account, so only the heading tells
        a reader who speaks. A comment without a record moves nothing."""
        text = f"### {self.config['agents'][self.who]}{': ' + title if title else ''}\n\n{text.strip()}"
        # A quoted record must not read as one.
        text = text.replace(MARK, "<!- keelgate-flow ")
        if len(text) > MAX_COMMENT:
            raise Refused(f"The text has {len(text)} characters. A comment holds {MAX_COMMENT}. Shorten it.")
        if record and rules_version():
            record = {**record, "rules": rules_version()}
        body = f"{text}\n\n{MARK}{json.dumps(record, sort_keys=True)} -->" if record else text
        made = self.gh.call("POST", f"{self.repo}/issues/{ticket.number}/comments", {"body": body})
        if made["user"]["login"] not in self.config["bots"]:
            raise Refused(f"The comment came from {made['user']['login']}, and flow.json names {' and '.join(self.config['bots'])} "
                          "as the bots. Records of another account do not count. Correct flow.json.")
        return made

    def label(self, ticket, stage, again=False, doing=False):
        """Makes stage the ticket's only stage label, in one call. GitHub sends the event that starts the next agent
        only when a label is new, so a second run of a stage takes the label off first. The other label of the stage
        stands in for it, which starts nobody and keeps the ticket in sight of the watcher if the second call fails.
        doing says that its agent works already."""
        others = [name for name in ticket.labels if not is_stage(name) and name != HUMAN]
        new = (DOING if doing else PREFIX) + stage
        if new in ticket.labels and again and not doing:
            self.gh.call("PUT", f"{self.repo}/issues/{ticket.number}/labels", {"labels": [*others, DOING + stage]})
        self.gh.call("PUT", f"{self.repo}/issues/{ticket.number}/labels", {"labels": [*others, new]})
        ticket.labels = [*others, new]
        agents = f" {'or' if self.stage(stage).get('one') else 'and'} ".join(self.stage(stage)["agents"])
        self.say(f"#{ticket.number} is now at {new}. " + ("Go on." if doing else f"Next: {agents}." if agents else "No agent starts."))
        self.project(ticket, self.stage(stage)["status"])

    def ask_person(self, ticket, why):
        people = " ".join("@" + p for p in self.config["people"])
        self.comment(ticket, "needs a person", f"{why}\n\n{people} Reply with a comment that mentions the bot, "
                             "and say what to do.", {"t": "human", "stage": next(iter(ticket.stages), None), "rev": ticket.rev})
        self.gh.call("POST", f"{self.repo}/issues/{ticket.number}/labels", {"labels": [HUMAN]})
        self.say(f"#{ticket.number} waits for a person.")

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

    # ── the fields of an issue ──────────────────────────────────────────────

    def fields(self, number):
        """The values people see beside the issue, by the names in flow.json. None is not set."""
        names = {ident: name for name, ident in self.config["fields"].items()}
        found = {names[v["issue_field_id"]]: (v.get("single_select_option") or {}).get("name")
                 for v in self.gh.call("GET", f"{self.repo}/issues/{number}/issue-field-values")
                 if v["issue_field_id"] in names}
        return {name: found.get(name) for name in self.config["fields"]}

    def fill(self, number, **values):
        """Sets the fields that are empty. What a person set stays."""
        now = self.fields(number)
        new = [{"field_id": self.config["fields"][name], "value": value} for name, value in values.items()
               if value and not now[name]]
        if new:
            self.gh.call("POST", f"{self.repo}/issues/{number}/issue-field-values", {"issue_field_values": new})

    def describe(self, number, priority, effort):
        """Fills in the type, the priority and the effort of an issue."""
        ticket = Ticket(self, number)
        if ticket.kind == "pull":
            raise Refused(f"#{number} is a pull request. The fields are on its issue.")
        if not ticket.type:
            types = self.config["types"]
            name = next((types[label] for label in ticket.labels if label in types), types[""])
            self.gh.call("PATCH", f"{self.repo}/issues/{number}", {"type": name})
        self.fill(number, Priority=priority, Effort=effort)
        self.say(f"#{number}: {', '.join(f'{k} {v}' for k, v in self.fields(number).items())}.")

    def relate(self, parent, parts):
        """Shows the parts under their parent and in their order. They are found by their numbers too, so a failure here
        stops nothing."""
        try:
            priority = self.fields(parent.number).get("Priority")
            for i, part in enumerate(parts):
                path = f"{self.repo}/issues/{part['number']}"
                self.gh.call("POST", f"{self.repo}/issues/{parent.number}/sub_issues", {"sub_issue_id": part["id"]})
                if i:
                    self.gh.call("POST", f"{path}/dependencies/blocked_by", {"issue_id": parts[i - 1]["id"]})
                same = {"type": parent.type, "milestone": parent.milestone}
                if any(same.values()):
                    self.gh.call("PATCH", path, {k: v for k, v in same.items() if v})
                self.fill(part["number"], Priority=priority)
        except ApiError as err:
            self.say(f"warning: the parts were not linked: {err}")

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
            self.advance(ticket)
        elif not ticket.issue:
            # A person asked for checks of a pull request that is no ticket. Its branch is theirs.
            self.ask_person(ticket, f"{stage} found something, and this pull request belongs to no issue. Correct it, or "
                                    "tell the bot to have it corrected.")
        elif ticket.repeated(stage):
            self.ask_person(ticket, f"{self.called(ticket.repeated(stage))} found the same thing again after a correction, "
                                    "or fails what an earlier check asked for. Another round will not settle it. Say who is right, "
                                    "or what to do instead.")
        elif len(ticket.failed_revisions()) > self.config["returns"]:
            self.ask_person(ticket, f"It failed {len(ticket.failed_revisions())} times, last at {stage}.")
        else:
            self.label(ticket, self.work(ticket.kind))
        return True

    def advance(self, ticket):
        """Moves a ticket that passed its check to the next stage. It says which check is left out, and names the people
        when only they can go on, since GitHub tells nobody about a label."""
        stage = self.target(ticket)
        checks = self.checks(ticket.kind)
        left_out = [f"**{name} was skipped:** {why}. A comment that mentions the bot can still ask for it."
                    for name in checks if not ticket.passed(name) and (why := self.skips(ticket, name))
                    and self.index(name) < self.index(stage)]
        people = [] if self.stage(stage)["agents"] or ticket.kind != "pull" else self.config["people"]
        said = {"t": "ready" if people else "skipped", "stage": stage, "rev": ticket.rev}
        # A retry after a failed move must not say it again.
        if (left_out or people) and not any(said.items() <= r.items() for r in ticket.records):
            if people:
                left_out.append(f"{' '.join('@' + p for p in people)} **{ticket.title}** passed every check. It waits for "
                                "you to merge it.")
            self.comment(ticket, "ready to merge" if people else f"goes to {stage}", "\n\n".join(left_out), said)
        self.label(ticket, stage)

    # ── commands ────────────────────────────────────────────────────────────

    def touched(self, ticket):
        """The files of a pull request. An issue has none yet, so the paths that its text names stand for them."""
        if ticket.kind == "pull":
            return [item["filename"] for item in self.gh.pages(f"{self.repo}/pulls/{ticket.number}/files")]
        return re.findall(r"[\w.()\[\]-]+(?:/[\w.()\[\]-]+)+", ticket.body + "\n" + (ticket.spec["body"] if ticket.spec else ""))

    def lessons(self, agent, touched, today=None):
        """The few lessons that fit, for the prompt of a run."""
        self.known(agent)
        today = today or datetime.now(timezone.utc).date()
        found, more = lessons.pick(lessons.load(), agent, touched, today, self.config["lessons"]["show"])
        return {"lessons": [lessons.shown(lesson) for lesson in found], "more_lessons": more}

    def known(self, agent):
        if agent not in self.config["agents"]:
            raise Refused(f"{agent} is no agent of the factory. Its agents are {', '.join(self.config['agents'])}.")

    def noted(self, used, wrong):
        """What an agent says about the lessons it got, for its record. This is how a bad lesson is found."""
        there = {lesson.id for lesson in lessons.load()}
        for name in [*used, *wrong]:
            if name not in there:
                raise Refused(f"There is no lesson {name}. status and lessons print the ids.")
        return {key: sorted(set(names)) for key, names in (("used", used), ("wrong", wrong)) if names}

    def status(self, number, agent=None):
        ticket = Ticket(self, number)
        out = {
            "number": number, "kind": ticket.kind, "url": ticket.url, "title": ticket.title, "open": ticket.open,
            "stage": ticket.stage, "needs_human": ticket.needs_human, "rev": ticket.rev, "issue": ticket.issue,
            "failed_revisions": len(ticket.failed_revisions()), "returns_allowed": self.config["returns"],
            "fields": self.fields(ticket.issue) if ticket.issue else None,
            "bug": self.is_bug(ticket), "part_of": ticket.part_of, "parts": ticket.parts,
            "verdicts": {name: ticket.results(name) for name in self.checks(ticket.kind)},
        }
        issue = ticket if ticket.kind == "issue" else Ticket(self, ticket.issue) if ticket.issue else None
        out["history"] = [*(issue.history() if issue and issue is not ticket else []), *ticket.history()]
        if agent:
            out |= self.lessons(agent, self.touched(ticket))
        out["spec"] = issue.spec if issue else None
        self.say(json.dumps(out, indent=2, ensure_ascii=False))

    def take(self, number, agent, comment=None):
        """Begins the station of the agent that a trigger chose, for a person's comment or a new ticket. The label it
        sets starts nobody, since the agent works already."""
        self.who = agent
        ticket = Ticket(self, number)
        if comment is None and ticket.kind == "pull":
            self.begin_checks(ticket)
        if comment is None:
            self.new_for(ticket, agent)
            stage = self.station_of(agent, ticket)
            if stage == "spec" and self.is_bug(ticket):
                self.label(ticket, "build")
                raise Refused(f"#{number} is a bug, and a bug gets no spec. builder starts by itself now. Stop here.")
            self.label(ticket, stage, doing=True)
            return
        stage = self.station_of(agent, ticket)
        agents = self.stage(stage)["agents"]
        alone = len(agents) == 1
        if not self.half_done(ticket, comment, stage):
            by = self.asked(ticket, comment)
            self.comment(ticket, f"begins {stage}" if alone else f"starts {stage}",
                         f"@{by} asked for it." + ("" if alone else f" {self.called(agents)} work on it now. Each posts its own result."),
                         {"t": "sent", "stage": stage, "by": by, "comment": comment})
        self.label(ticket, stage, again=True, doing=alone)
        if not alone:
            raise Refused(f"{stage} has more than one agent. Each one starts by itself now, you too. Stop here.")

    def begin_checks(self, ticket):
        """Starts the checks of a pull request that a person gave to the bot. It always ends the run, since the agents
        of the stage start by the label."""
        number = ticket.number
        if ticket.needs_human:
            raise Refused(f"#{number} waits for a person.")
        if not ticket.open:
            raise Refused(f"#{number} is closed.")
        if ticket.stage:
            raise Refused(f"#{number} is at {ticket.stage} already.")
        if not ticket.assigned:
            raise Refused(f"#{number} names {self.config['mention']} neither as assignee nor as reviewer.")
        if ticket.issue and Ticket(self, ticket.issue).stage == "build":
            raise Refused(f"builder still works on #{number} for #{ticket.issue}. It hands it over itself.")
        if any("fail" in ticket.results(name).values() for name in self.checks("pull")):
            raise Refused(f"The commit {ticket.rev} already failed. It takes a new commit, or a person's comment.")
        stage = self.target(ticket)
        agents = self.stage(stage)["agents"]
        if agents:
            self.comment(ticket, f"starts {stage}", f"This pull request was given to the bot. Next: {self.called(agents)}. "
                         + ("Each posts its own result." if len(agents) > 1 else ""), {"t": "begun", "stage": stage, "rev": ticket.rev})
            self.label(ticket, stage)
        else:
            self.advance(ticket)
        raise Refused("The agents of the stage start by themselves now, you too if you are one. Stop here.")

    def new_for(self, ticket, agent):
        """Refuses a ticket that is not new, and one that nobody who can write asked for."""
        number = ticket.number
        if ticket.needs_human:
            raise Refused(f"#{number} waits for a person.")
        if not ticket.open:
            raise Refused(f"#{number} is closed.")
        if agent not in self.stage("triage")["agents"]:
            raise Refused(f"{agent} does not begin a ticket.")
        if agent in self.stage("build")["agents"] and ticket.spec and not self.is_bug(ticket):
            raise Refused(f"#{number} has a spec, and only its checks lead from there to build.")
        if ticket.stage == "triage":
            return
        if ticket.stage or ticket.records and not ticket.assigned:
            raise Refused(f"#{number} is at {ticket.stage}, not at triage.")
        if ticket.part_of:
            raise Refused(f"#{number} is a part of #{ticket.part_of}, and its turn has not come.")
        if not ticket.assigned and not self.may_write(ticket.author):
            raise Refused(f"@{ticket.author} opened #{number} and cannot write to the repository. A person who can must "
                          f"assign it to {self.config['mention']}.")

    def needs_spec(self, number, why):
        """Builder found that a ticket that came to it without a spec is not small."""
        self.who = "builder"
        ticket = self.at(number, "build")
        if self.is_bug(ticket):
            raise Refused(f"#{number} is a bug, and a bug gets no spec. If nobody can know what is right, ask a person one "
                          "question.")
        if ticket.kind != "issue" or ticket.spec:
            raise Refused(f"#{number} has a spec. If it is wrong, ask a person.")
        self.comment(ticket, "this needs a spec", why, {"t": "needs-spec"})
        self.label(ticket, "spec")

    def unstage(self, ticket):
        rest = [name for name in ticket.labels if not is_stage(name)]
        self.gh.call("PUT", f"{self.repo}/issues/{ticket.number}/labels", {"labels": rest})
        ticket.labels = rest

    def split(self, number, parts, text):
        """Makes an issue of each part and starts the first one. The others follow one after the other."""
        self.who = "scoper"
        ticket = self.at(number, "spec")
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
        kinds = [name for name in ticket.labels if not is_stage(name) and name != HUMAN]
        made, issues = [], []
        try:
            for title, body in drafts:
                record = json.dumps({"t": "part", "of": number}, sort_keys=True)
                issue = self.gh.call("POST", f"{self.repo}/issues", {
                    "title": title, "body": f"{body}\n\nPart of #{number}.\n\n{MARK}{record} -->", "labels": kinds})
                made.append(issue["number"])
                issues.append(issue)
            rows = "\n".join(f"{i}. #{n}" for i, n in enumerate(made, 1))
            self.comment(ticket, f"split into {len(made)} parts", f"{text}\n\n{rows}\n\nThey are worked on in this order. "
                         "Each begins when the one before it is closed.", {"t": "split", "parts": made})
        except ApiError:
            if made:
                # A second try would make the same issues again.
                self.ask_person(ticket, f"GitHub failed while this was split. Made so far: {', '.join(f'#{n}' for n in made)}.")
            raise
        self.relate(ticket, issues)
        self.label(ticket, "parts")
        self.next_part(Ticket(self, number))

    def next_part(self, parent):
        """Starts the first open part, unless it was started before. Returns whether it changed something."""
        for number in parent.parts:
            part = Ticket(self, number)
            if not part.open:
                continue
            events = self.gh.pages(f"{self.repo}/issues/{number}/events")
            if part.needs_human or any(e["event"] == "labeled" and is_stage(e["label"]["name"]) for e in events):
                return False
            self.label(part, "triage")
            return True
        self.ask_person(parent, "All its parts are closed. Close it, or say what is missing.")
        return True

    def give_spec(self, number, text, used=(), wrong=()):
        self.who = "scoper"
        ticket = self.at(number, "spec")
        self.comment(ticket, "spec", text, {"t": "spec", **self.noted(used, wrong)})
        ticket = Ticket(self, number)
        self.label(ticket, self.target(ticket))

    def built(self, number, text, used=(), wrong=()):
        self.who = "builder"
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
        self.comment(ticket, "built", text, {"t": "built", "rev": ticket.rev, **self.noted(used, wrong)})
        self.label(ticket, self.target(ticket))
        if issue and issue.stage:
            # The pull request carries the ticket from here.
            self.unstage(issue)

    def verdict(self, number, agent, result, rev, text, cause=None, again=False, used=(), wrong=()):
        self.who = agent
        causes = self.config["causes"]
        if result == "fail" and cause not in causes:
            raise Refused("A fail names the cause of its worst finding with --cause: "
                          + "; ".join(f"{name} ({about})" for name, about in causes.items()) + ".")
        if result == "pass" and (cause or again):
            raise Refused("A pass has no cause, and nothing of it is found again.")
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
            if again and not any(v["agent"] == agent and v["result"] == "fail" for v in ticket.verdicts(stage)):
                raise Refused(f"You failed nothing at {stage} before this revision, so nothing is found again. Leave --again out.")
            title = "passed" if result == "pass" else "did not pass"
            record = {"t": "verdict", "stage": stage, "agent": agent, "result": result, "rev": rev, **self.noted(used, wrong)}
            if cause:
                record |= {"cause": cause, "again": again}
            self.comment(ticket, f"{stage} {title}", f"{text}\n\n<sub>Judged `{rev[:12]}`.</sub>", record)
        self.settle(number, stage)

    def note(self, number, text):
        """A comment that moves nothing, such as an answer."""
        self.say(self.comment(Ticket(self, number), "", text)["html_url"])

    def human(self, number, why):
        ticket = Ticket(self, number)
        if ticket.needs_human:
            raise Refused(f"#{number} already waits for a person.")
        self.ask_person(ticket, why)

    def send(self, number, stage, comment, text):
        """Carries out what a person asked: the ticket goes to a stage and starts with clean counts."""
        ticket = Ticket(self, number)
        if self.half_done(ticket, comment, stage):
            return self.label(ticket, stage, again=True)
        by = self.asked(ticket, comment)
        target = self.stage(stage)
        if stage == "merge":
            raise Refused("A ticket reaches merge through its checks. Use approve for a check a person overrules.")
        if stage == "parts":
            raise Refused("Send it to spec. scoper splits it there.")
        if target["on"] != ticket.kind and not (ticket.kind == "issue" and stage == "build"):
            raise Refused(f"{stage} is a stage of {'a pull request' if target['on'] == 'pull' else 'an issue'}, and "
                          f"#{number} is not one.")
        self.comment(ticket, f"sent to {stage}", f"@{by} asked for it.\n\n{text}", {"t": "sent", "stage": stage, "by": by, "comment": comment})
        self.label(ticket, stage, again=True)

    def half_done(self, ticket, comment, stage):
        """Whether the comment was recorded and GitHub failed before the ticket moved, so that a retry goes on there."""
        last = ticket.records[-1] if ticket.records else {}
        return (last.get("t") == "sent" and (last["comment"], last["stage"]) == (comment, stage)
                and (ticket.stage != stage or ticket.needs_human))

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
        self.comment(ticket, f"{stage} approved by a person", f"@{by} said yes, in place of {self.called(instead)}.\n\n{text}",
                     {"t": "verdict", "stage": stage, "agent": "person", "for": instead, "result": "pass", "rev": ticket.rev,
                      "by": by, "comment": comment})
        ticket = Ticket(self, number)
        rest = [name for name in ticket.labels if name != HUMAN]
        self.gh.call("PUT", f"{self.repo}/issues/{number}/labels", {"labels": rest})
        self.project(ticket, self.stage(stage)["status"])
        self.settle(number, stage)

    def picture(self, path, alt):
        """Uploads a picture to GitHub and prints the Markdown that shows it. An upload cannot be taken back."""
        path = Path(path)
        kind = PICTURES.get(path.suffix.lower())
        if not kind:
            raise Refused(f"{path.name} is not a picture. Take {', '.join(sorted(PICTURES))}.")
        size = path.stat().st_size
        if size > MAX_PICTURE:
            raise Refused(f"{path.name} has {size} bytes. A picture may have {MAX_PICTURE}. Make it smaller.")
        url = self.gh.upload(self.gh.call("GET", self.repo)["id"], path, kind)
        alt = alt.replace("[", "(").replace("]", ")")
        self.say(f"![{alt}]({url})")

    def asked(self, ticket, comment):
        """The login of the comment's author, who must be allowed to write to the repository. An agent cannot say that
        a person asked for something: it has to name the comment, and each comment counts once."""
        if any(record.get("comment") == comment for record in ticket.records):
            raise Refused(f"Comment {comment} was carried out before.")
        found = self.gh.call("GET", f"{self.repo}/issues/comments/{comment}")
        login = found["user"]["login"]
        if not found["issue_url"].endswith(f"/issues/{ticket.number}"):
            raise Refused(f"Comment {comment} is not on #{ticket.number}.")
        # GitHub calls the account that posts the comments a user, as it does a person.
        if found["user"]["type"] != "User" or login in self.config["bots"]:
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
        self.who = "watcher"
        now = now or datetime.now(timezone.utc)
        quiet, seen = True, set()
        for stage in self.config["stages"]:
            for prefix in (PREFIX, DOING):
                for item in self.gh.pages(f"{self.repo}/issues?state=open&labels={prefix}{stage['name']}"):
                    if item["number"] in seen:
                        continue
                    seen.add(item["number"])
                    # One broken ticket must not keep the others from their turn.
                    try:
                        quiet = not self.look(item["number"], stage, now) and quiet
                    except (Refused, ApiError) as err:
                        self.say(f"#{item['number']} was left as it is: {err}")
                        quiet = False
        if quiet:
            self.say("Nothing stands still.")

    def look(self, number, stage, now):
        ticket = Ticket(self, number)
        name = stage["name"]
        if ticket.needs_human:
            return False
        if len(ticket.stages) > 1:
            self.ask_person(ticket, f"It has more than one stage label: {', '.join(ticket.stages)}. Remove all but one.")
            return True
        if ticket.stage != name:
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
                 if e["event"] == "labeled" and e["label"]["name"] in (PREFIX + name, DOING + name)]
        since += [r["at"] for r in ticket.records if r["t"] == "sent" and r["stage"] == name]
        minutes = (now - datetime.fromisoformat(max(since).replace("Z", "+00:00"))).total_seconds() / 60 if since else 0
        if minutes < stage["stuck_minutes"]:
            return False
        if name in self.checks(ticket.kind) and self.settle(number, name):
            return True
        if ticket.restarts(name) >= self.config["restarts"]:
            self.ask_person(ticket, f"It stood still at {name} again after a restart.")
            return True
        self.comment(ticket, f"started {name} again", f"There was no result for {int(minutes)} minutes.",
                     {"t": "restart", "stage": name, "rev": ticket.rev})
        self.label(ticket, name, again=True)
        return True

    def retro(self, numbers=(), days=7, as_json=False, now=None):
        """Measures tickets: those named, or all that the factory wrote on in the last days."""
        now = now or datetime.now(timezone.utc)
        if not numbers:
            found = self.gh.pages(f"{self.repo}/issues/comments?since={retro.since(now, days)}")
            numbers = {int(c["issue_url"].rsplit("/", 1)[1]) for c in found
                       if c["user"]["login"] in self.config["bots"] and RECORD.search(c["body"] or "")}
        # A pull request carries on the ticket of its issue, so the two are one row.
        tickets, pulls = {}, {}
        for number in sorted(numbers):
            ticket = Ticket(self, number)
            tickets[ticket.issue or number] = ticket
            if ticket.kind == "pull":
                pulls.setdefault(ticket.issue or number, []).append(ticket)
        rows = [self.measured(key, tickets[key], pulls.get(key, []), now) for key in sorted(tickets)]
        used = {}
        for name in sorted(name for row in rows for name in row["used"]):
            used[name] = used.get(name, 0) + 1
        result = {"tickets": rows, "patterns": retro.patterns(rows), "lessons_used": used}
        self.say(json.dumps(result, indent=2) if as_json else retro.table(result))

    def measured(self, number, last, pulls, now):
        parts = pulls if last.number == number and last.kind == "pull" else [
            last if last.number == number else Ticket(self, number), *pulls]
        events = [e for part in parts for e in self.gh.pages(f"{self.repo}/issues/{part.number}/events")]
        end = max((retro.when(part.closed) for part in parts), default=now) if not any(part.open for part in parts) else now
        unattended = {s["name"] for s in self.config["stages"] if not s["agents"]}
        time = retro.minutes(events, end, lambda name: name.split(":", 1)[1] if is_stage(name) else None, HUMAN, unattended)
        return {"ticket": number, "pull": pulls[-1].number if pulls else None,
                "end": "merged" if any(part.merged for part in pulls) else "open" if any(part.open for part in parts) else "closed",
                "not_passed": [name for name in self.checks("pull") if not pulls[-1].passed(name)]
                              if pulls and pulls[-1].merged else [],
                "minutes": time, **retro.measure(sorted((r for part in parts for r in part.records), key=lambda r: r["at"]))}

    def labels(self):
        wanted = [(PREFIX + s["name"], "1D76DB" if s["agents"] else "0E8A16", f"Factory: {s['status']}")
                  for s in self.config["stages"]]
        wanted += [(DOING + s["name"], "FBCA04", f"Factory: {s['status']}, at work") for s in self.config["stages"]
                   if s["agents"]]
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

    cmd = add("status", "print the ticket, its history, its spec and its verdicts as JSON", text=False)
    cmd.add_argument("--as", dest="agent", metavar="AGENT", help="your own name. It adds the lessons that fit you and the ticket")
    cmd = add("lessons", "print the lessons for an agent and the paths it works on", number=False, text=False)
    cmd.add_argument("--as", dest="agent", required=True, metavar="AGENT")
    cmd.add_argument("--path", action="append", default=[], help="a file or a folder of the work. Repeat it")
    cmd = add("take", "the agent that a trigger chose: begin with your station, or start the checks of a pull request", text=False)
    cmd.add_argument("--agent", required=True)
    cmd.add_argument("--comment", type=int, help="the id of the person's comment that asks for it")
    cmd = add("describe", "scoper and builder: fill in the type, priority and effort of an issue", text=False)
    cmd.add_argument("--priority", required=True, choices=("Urgent", "High", "Medium", "Low"))
    cmd.add_argument("--effort", required=True, choices=("High", "Medium", "Low"))
    add("needs-spec", "builder: a ticket without a spec is not small. Give it to scoper")
    cmd = add("split", "scoper: make an issue of each part and start the first")
    cmd.add_argument("--part", action="append", required=True, metavar="FILE",
                     help="a Markdown file with `# Title` in its first line. Repeat it for each part, in the order of work")
    noting = [add("spec", "scoper: post the spec and send it to its check"), add("built", "builder: hand over the pull request")]
    cmd = add("verdict", "a checking agent: post a verdict")
    noting.append(cmd)
    cmd.add_argument("--agent", required=True)
    cmd.add_argument("--result", required=True, choices=("pass", "fail"))
    cmd.add_argument("--rev", required=True, help="the rev that status printed when you began")
    cmd.add_argument("--cause", help="for a fail: the kind of its worst finding, from `causes` in flow.json")
    cmd.add_argument("--again", action="store_true",
                     help="for a fail: you failed an earlier revision for the same finding, or your station asked for what you fail "
                          "now. It goes to a person at once")
    for cmd in noting:
        cmd.add_argument("--used", action="append", default=[], metavar="LESSON", help="a lesson that changed what you did")
        cmd.add_argument("--wrong", action="append", default=[], metavar="LESSON", help="a lesson that is not true any more")
    signed = [add("comment", "any agent: post an answer that moves nothing"), add("human", "any agent: stop and ask a person")]
    cmd = add("send", "any agent: send the ticket to the stage that a person asks for")
    signed.append(cmd)
    cmd.add_argument("--stage", required=True)
    cmd.add_argument("--comment", required=True, type=int, help="the id of the person's comment")
    cmd = add("approve", "any agent: record a person's yes in place of an agent's verdict")
    signed.append(cmd)
    cmd.add_argument("--comment", required=True, type=int, help="the id of the person's comment")
    cmd.add_argument("--agent", action="append", default=[],
                     help="whose finding the person accepts, where a stage has more than one agent. Repeat it for both")
    for cmd in signed:
        cmd.add_argument("--as", dest="who", required=True, metavar="AGENT", help="your own name. It heads the comment")
    cmd = add("picture", "upload a picture and print the Markdown that shows it in a comment", number=False, text=False)
    cmd.add_argument("picture", help="a PNG, JPEG, GIF or WebP")
    cmd.add_argument("--alt", required=True, help="what it shows, in a few words")
    add("watch", "watcher: move, restart or hand over what stands still", number=False, text=False)
    cmd = add("retro", "measure tickets from their records: time, fails and what people corrected", number=False, text=False)
    cmd.add_argument("numbers", nargs="*", type=int, help="pull requests, each with its issue, or issues that have none. Without one, all of the last days")
    cmd.add_argument("--days", type=int, default=7)
    cmd.add_argument("--json", action="store_true", dest="as_json")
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
        flow.who = getattr(args, "who", None)
        if flow.who:
            flow.known(flow.who)
        match args.command:
            case "status": flow.status(args.number, args.agent)
            case "lessons": print(json.dumps(flow.lessons(args.agent, args.path), indent=2, ensure_ascii=False))
            case "take": flow.take(args.number, args.agent, args.comment)
            case "describe": flow.describe(args.number, args.priority, args.effort)
            case "needs-spec": flow.needs_spec(args.number, text)
            case "split": flow.split(args.number, [Path(p).read_text("utf-8") for p in args.part], text)
            case "spec": flow.give_spec(args.number, text, args.used, args.wrong)
            case "built": flow.built(args.number, text, args.used, args.wrong)
            case "verdict": flow.verdict(args.number, args.agent, args.result, args.rev, text, args.cause, args.again,
                                         args.used, args.wrong)
            case "comment": flow.note(args.number, text)
            case "human": flow.human(args.number, text)
            case "send": flow.send(args.number, args.stage, args.comment, text)
            case "approve": flow.approve(args.number, args.comment, text, args.agent)
            case "picture": flow.picture(args.picture, args.alt)
            case "watch": flow.watch()
            case "retro": flow.retro(args.numbers, args.days, args.as_json)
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
