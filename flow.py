#!/usr/bin/env python3
"""Moves a ticket from station to station. The factory's agents call it, and nothing else moves a stage label.

Each verdict is a comment of the bot. Its last line holds a record that only this script writes and reads, so the
comments are the whole state. A verdict counts for one revision: the spec comment on an issue, the head commit on a
pull request. See README.md in this folder.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

PREFIX = "stage:"
# The label of a stage whose agent works already, because a person's comment or the triage started it. No trigger listens
# to it, so the agent does not start a second time.
DOING = "doing:"
HUMAN = "needs:human"
MARK = "<!-- keelgate-flow "
RECORD = re.compile(r"<!-- keelgate-flow (\{.*\}) -->\s*\Z")
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.IGNORECASE)
HUNK = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
MAX_COMMENT = 60000
PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
# GitHub takes no larger one.
MAX_PICTURE = 10 * 1024 * 1024
# Claude Code shows an agent at most 30000 characters of what a command prints, Evo Harness the last 50 KB. What the end of
# the list says comes on top of this.
MAX_SHOWN = 25000


def is_stage(label):
    return label.startswith((PREFIX, DOING))


def shown(patch):
    """The lines of a file that its diff shows, as (side, number). GitHub takes a comment on no other line."""
    out, old, new = set(), 0, 0
    for line in (patch or "").split("\n"):
        if found := HUNK.match(line):
            old, new = int(found[1]), int(found[2])
        elif line.startswith("-"):
            out.add(("LEFT", old))
            old += 1
        elif line.startswith("+"):
            out.add(("RIGHT", new))
            new += 1
        elif line.startswith(" "):
            out |= {("LEFT", old), ("RIGHT", new)}
            old, new = old + 1, new + 1
    return out


def comment_id(text):
    """123 is a comment of the ticket, and r123 one on a line of a pull request, as in GitHub's #discussion_r123."""
    if not re.fullmatch(r"r?\d+", text):
        raise argparse.ArgumentTypeError(f"{text} is no id of a comment")
    return text if text.startswith("r") else int(text)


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
        self.url = item["html_url"]
        self.labels = [label["name"] for label in item["labels"]]
        self.kind = "pull" if item.get("pull_request") else "issue"
        pull = flow.gh.call("GET", f"{flow.repo}/pulls/{number}") if self.kind == "pull" else None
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
            record = {**json.loads(found.group(1)), "at": comment["created_at"]}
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

    def restarts(self, stage):
        count = 0
        for record in self.records:
            if record["t"] == "sent":
                count = 0
            elif record["t"] == "restart" and record["stage"] == stage and record["rev"] == self.rev:
                count += 1
        return count


class Skills:
    """The skills of the developed repository, and which of them this sandbox has read. flow.json says who reads what."""

    def __init__(self, config, home=None):
        home = home or Path.home()
        self.folder = Path(config["from"].replace("~", str(home), 1))
        self.log = home / ".factory-skills"

    def file(self, name):
        """A name with a slash is a file of a skill, such as a playbook."""
        return self.folder / (f"{name}.md" if "/" in name else f"{name}/SKILL.md")

    def exists(self, name):
        return self.file(name).is_file()

    def text(self, name):
        return re.sub(r"\A---\n.*?\n---\n", "", self.file(name).read_text("utf-8"), flags=re.DOTALL).strip()

    def seen(self):
        return set(self.log.read_text("utf-8").split()) if self.log.exists() else set()

    def saw(self, names):
        with self.log.open("a", encoding="utf-8") as log:
            log.writelines(f"{name}\n" for name in names)

    @staticmethod
    def pause():
        """Gives `head` the time to close the pipe, so that the next write fails."""
        time.sleep(0.05)


class Flow:
    def __init__(self, config, gh, say=print, skills=None):
        self.config, self.gh, self.say, self.skills = config, gh, say, skills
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
        files = self.files_of(ticket)
        plain = all(any(re.search(where, path) for where in rule["where"]) for path in files)
        return rule["files"] if files and plain else None

    def files_of(self, ticket):
        """The paths a pull request changes. An issue has none."""
        if ticket.files is None:
            found = self.gh.pages(f"{self.repo}/pulls/{ticket.number}/files") if ticket.kind == "pull" else []
            ticket.files = {path for f in found for path in (f["filename"], f.get("previous_filename")) if path}
        return ticket.files

    def is_bug(self, ticket):
        """A bug gets no spec and begins at build. The label is on the issue."""
        labels = ticket.labels
        if ticket.kind == "pull" and ticket.issue:
            item = self.gh.call("GET", f"{self.repo}/issues/{ticket.issue}")
            labels = [label["name"] for label in item["labels"]]
        return self.config["bug"] in labels

    # ── skills ──────────────────────────────────────────────────────────────

    def skills_for(self, ticket, agent):
        """The skills an agent must read for a ticket, in the order of flow.json."""
        names = {}
        for rule in self.config["skills"]["read"]:
            if (agent in rule["agents"] and rule.get("on", ticket.kind) == ticket.kind
                    and len(ticket.failed_revisions()) >= rule.get("failed", 0)
                    and ("files" not in rule or any(re.search(rule["files"], path) for path in self.files_of(ticket)))
                    and ("bug" not in rule or rule["bug"] == self.is_bug(ticket))):
                names.update(dict.fromkeys(rule["names"]))
        return list(names)

    def unread(self, ticket, agent):
        """What is left to read. A skill that the developed repository dropped holds up nobody."""
        seen = self.skills.seen()
        return [name for name in self.skills_for(ticket, agent) if name not in seen and self.skills.exists(name)]

    def ready(self, ticket, agent):
        """Refuses to take work from an agent that left out a skill of its station."""
        if self.skills and (left := self.unread(ticket, agent)):
            raise Refused(f"You have not read {', '.join(left)}. Run `python3 ~/factory/flow.py skills {ticket.number} --agent {agent}`, "
                          "hold your work against them and correct it. Then run this command again.")

    def show_skills(self, number, agent, names=()):
        """Prints the skills an agent has not read yet, as many as it can see at once, or those it names."""
        if agent not in self.config["agents"]:
            raise Refused(f"{agent} is no agent of the factory. Its agents are {', '.join(self.config['agents'])}.")
        if gone := [name for name in names if not self.skills.exists(name)]:
            raise Refused(f"There is no skill {', '.join(gone)}.")
        ticket = Ticket(self, number)
        left = list(names) or self.unread(ticket, agent)
        rules = Path(__file__).with_name("stations").joinpath("skills.md").read_text("utf-8").strip()
        out = [] if names or self.skills.seen() else [rules]
        first = len(out)
        shown = []
        for name in left:
            text = f"===== {name} =====\n\n{self.skills.text(name)}"
            if shown and len("\n\n".join([*out, text]).encode()) > MAX_SHOWN:
                break
            out.append(text)
            shown.append(name)
        again = f"python3 ~/factory/flow.py skills {number} --agent {agent}"
        if rest := left[len(shown):]:
            out.append(f"===== {len(rest)} more =====\n\nRun `{again}{''.join(f' --name {name}' for name in rest) if names else ''}` again for {', '.join(rest)}.")
        elif not names:
            fits = {name: when for group in self.config["skills"]["fits"] if agent in group["agents"] for name, when in group["names"].items()}
            fits = {name: when for name, when in fits.items() if name not in self.skills_for(ticket, agent) and self.skills.exists(name)}
            if not shown:
                out.append("You have read every skill of your station for this ticket.")
            if fits:
                out.append(f"===== When it fits =====\n\nRead one with `{again} --name <name>` as soon as its case comes up:\n\n"
                           + "\n".join(f"- {name}: {when}" for name, when in fits.items()))
        out.append(f"===== End of {len(shown)} skills =====\n\n"
                   f"Printed: {', '.join(shown) or 'none'}. If one of them is not above in full, run `{again} --name <name>`.")
        # Agents like to add `| head -60`. A skill counts as read only once what follows it was taken as well.
        for i, text in enumerate([*out, ""]):
            self.say(text + "\n" if text else text)
            self.skills.pause()
            if 0 < i - first <= len(shown):
                self.skills.saw([shown[i - first - 1]])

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
        body = f"{text}\n\n{MARK}{json.dumps(record, sort_keys=True)} -->" if record else text
        made = self.gh.call("POST", f"{self.repo}/issues/{ticket.number}/comments", {"body": body})
        if made["user"]["login"] not in self.config["bots"]:
            raise Refused(f"The comment came from {made['user']['login']}, and flow.json names {' and '.join(self.config['bots'])} "
                          "as the bots. Records of another account do not count. Correct flow.json.")
        return made

    # ── comments on lines ───────────────────────────────────────────────────

    def signed(self, text):
        return f"**{self.config['agents'][self.who]}**\n\n{text.strip()}".replace(MARK, "<!- keelgate-flow ")

    def on_lines(self, ticket, remarks):
        """Posts each remark on its line, all in one review that neither approves nor blocks. Returns those that GitHub
        takes no comment for, since the diff does not show their line."""
        files = {f["filename"]: shown(f.get("patch")) for f in self.gh.pages(f"{self.repo}/pulls/{ticket.number}/files")}
        there = {(c["path"], c["body"]) for c in self.gh.pages(f"{self.repo}/pulls/{ticket.number}/comments")
                 if c["user"]["login"] in self.config["bots"] and c["original_commit_id"] == ticket.rev}
        fit, rest = [], []
        for remark in remarks:
            path, line, side = remark["path"], remark["line"], remark.get("side", "RIGHT")
            if (side, line) not in files.get(path, ()):
                rest.append(remark)
                continue
            made = {"path": path, "line": line, "side": side, "body": self.signed(remark["body"])}
            start = remark.get("start_line", line)
            if start < line and all((side, n) in files[path] for n in range(start, line)):
                made |= {"start_line": start, "start_side": side}
            # A retry after a failed verdict must not say it again.
            if (path, made["body"]) not in there:
                fit.append(made)
        if fit:
            try:
                self.gh.call("POST", f"{self.repo}/pulls/{ticket.number}/reviews", {
                    "commit_id": ticket.rev, "event": "COMMENT", "comments": fit,
                    "body": self.signed("What I found is on the lines. The verdict is in a comment below.")})
            except ApiError as err:
                self.say(f"warning: the remarks are in the verdict, since GitHub did not take them on the lines: {err}")
                return remarks
        return rest

    def threads(self, number):
        """The talk on the lines of a pull request, oldest first. What someone who cannot write to the repository says is
        left out."""
        out, trusted = {}, {}
        for c in self.gh.pages(f"{self.repo}/pulls/{number}/comments"):
            login = c["user"]["login"]
            if login not in trusted:
                trusted[login] = login in self.config["bots"] or self.may_write(login)
            if not trusted[login]:
                continue
            top = c.get("in_reply_to_id") or c["id"]
            thread = out.setdefault(top, {"id": f"r{top}", "path": c["path"], "line": c.get("line") or c.get("original_line"),
                                          "outdated": c.get("line") is None, "comments": []})
            by = next((agent for agent, name in self.config["agents"].items() if c["body"].startswith(f"**{name}**")), login)
            thread["comments"].append({"id": f"r{c['id']}", "by": by if login in self.config["bots"] else login, "body": c["body"]})
        return list(out.values())

    def line_comment(self, number, comment):
        """A comment on a line and the first one of its thread. The thread has to be the factory's: a bot began it, or the
        comment names the bot. What people say to each other on a line is no order."""
        found = self.gh.call("GET", f"{self.repo}/pulls/comments/{comment[1:]}")
        if not found["pull_request_url"].endswith(f"/pulls/{number}"):
            raise Refused(f"Comment {comment} is not on #{number}.")
        top = found
        if found.get("in_reply_to_id"):
            top = self.gh.call("GET", f"{self.repo}/pulls/comments/{found['in_reply_to_id']}")
        if top["user"]["login"] not in self.config["bots"] and "@" + self.config["mention"] not in found["body"]:
            raise Refused(f"Comment {comment} does not mention @{self.config['mention']}, and no agent began its thread.")
        return found, top

    def reply(self, number, comment, text):
        """Answers in the thread of a comment on a line. It moves nothing."""
        if not isinstance(comment, str):
            raise Refused(f"{comment} is a comment of the ticket. Answer it with `comment`. One on a line begins with r.")
        _, top = self.line_comment(number, comment)
        made = self.gh.call("POST", f"{self.repo}/pulls/{number}/comments/{top['id']}/replies", {"body": self.signed(text)})
        self.say(made["html_url"])

    def tell(self, ticket, comment, made):
        """Shows in the thread what became of a comment on a line, since the ticket's own comments are far from it."""
        if isinstance(comment, str):
            try:
                self.reply(ticket.number, comment, f"See {made['html_url']}")
            except ApiError as err:
                self.say(f"warning: the thread was not answered: {err}")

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

    def status(self, number):
        ticket = Ticket(self, number)
        out = {
            "number": number, "kind": ticket.kind, "url": ticket.url, "title": ticket.title, "open": ticket.open,
            "stage": ticket.stage, "needs_human": ticket.needs_human, "rev": ticket.rev, "issue": ticket.issue,
            "failed_revisions": len(ticket.failed_revisions()), "returns_allowed": self.config["returns"],
            "fields": self.fields(ticket.issue) if ticket.issue else None,
            "bug": self.is_bug(ticket), "part_of": ticket.part_of, "parts": ticket.parts,
            "verdicts": {name: ticket.results(name) for name in self.checks(ticket.kind)},
        }
        if ticket.kind == "pull":
            out["threads"] = self.threads(number)
        spec = ticket.spec if ticket.kind == "issue" else Ticket(self, ticket.issue).spec if ticket.issue else None
        out["spec"] = spec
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
            made = self.comment(ticket, f"begins {stage}" if alone else f"starts {stage}",
                                f"@{by} asked for it." + ("" if alone else f" {self.called(agents)} work on it now. Each posts its own result."),
                                {"t": "sent", "stage": stage, "by": by, "comment": comment})
            self.tell(ticket, comment, made)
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

    def give_spec(self, number, text):
        self.who = "scoper"
        ticket = self.at(number, "spec")
        self.ready(ticket, "scoper")
        self.comment(ticket, "spec", text, {"t": "spec"})
        ticket = Ticket(self, number)
        self.label(ticket, self.target(ticket))

    def built(self, number, text):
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
        self.ready(ticket, "builder")
        self.comment(ticket, "built", text, {"t": "built", "rev": ticket.rev})
        self.label(ticket, self.target(ticket))
        if issue and issue.stage:
            # The pull request carries the ticket from here.
            self.unstage(issue)

    def verdict(self, number, agent, result, rev, text, remarks=()):
        self.who = agent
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
            self.ready(ticket, agent)
            title = "passed" if result == "pass" else "did not pass"
            if remarks and ticket.kind != "pull":
                raise Refused(f"#{number} is an issue, which has no lines. Say it all in the verdict.")
            if rest := self.on_lines(ticket, remarks) if remarks else []:
                text += "\n\n**On lines that the diff does not show**\n\n" + "\n\n".join(
                    f"`{r['path']}:{r['line']}`: {r['body'].strip()}" for r in rest)
            self.comment(ticket, f"{stage} {title}", f"{text}\n\n<sub>Judged `{rev[:12]}`.</sub>",
                         {"t": "verdict", "stage": stage, "agent": agent, "result": result, "rev": rev})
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
        made = self.comment(ticket, f"sent to {stage}", f"@{by} asked for it.\n\n{text}", {"t": "sent", "stage": stage, "by": by, "comment": comment})
        self.tell(ticket, comment, made)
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
        made = self.comment(ticket, f"{stage} approved by a person", f"@{by} said yes, in place of {self.called(instead)}.\n\n{text}",
                            {"t": "verdict", "stage": stage, "agent": "person", "for": instead, "result": "pass", "rev": ticket.rev,
                             "by": by, "comment": comment})
        self.tell(ticket, comment, made)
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
        on_line = isinstance(comment, str)
        if on_line:
            found, _ = self.line_comment(ticket.number, comment)
        else:
            found = self.gh.call("GET", f"{self.repo}/issues/comments/{comment}")
            if not found["issue_url"].endswith(f"/issues/{ticket.number}"):
                raise Refused(f"Comment {comment} is not on #{ticket.number}.")
        login = found["user"]["login"]
        # GitHub calls the account that posts the comments a user, as it does a person.
        if found["user"]["type"] != "User" or login in self.config["bots"]:
            raise Refused(f"Comment {comment} is not from a person.")
        if not on_line and "@" + self.config["mention"] not in found["body"]:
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

    add("status", "print the ticket, its spec and its verdicts as JSON", text=False)
    cmd = add("skills", "print the skills that your station needs for this ticket and that you have not read yet", text=False)
    cmd.add_argument("--agent", required=True)
    cmd.add_argument("--name", action="append", default=[], help="print this skill instead. Repeat it for more")
    cmd = add("take", "the agent that a trigger chose: begin with your station, or start the checks of a pull request", text=False)
    cmd.add_argument("--agent", required=True)
    cmd.add_argument("--comment", type=comment_id, help="the id of the person's comment that asks for it, r123 for one on a line")
    cmd = add("describe", "scoper and builder: fill in the type, priority and effort of an issue", text=False)
    cmd.add_argument("--priority", required=True, choices=("Urgent", "High", "Medium", "Low"))
    cmd.add_argument("--effort", required=True, choices=("High", "Medium", "Low"))
    add("needs-spec", "builder: a ticket without a spec is not small. Give it to scoper")
    cmd = add("split", "scoper: make an issue of each part and start the first")
    cmd.add_argument("--part", action="append", required=True, metavar="FILE",
                     help="a Markdown file with `# Title` in its first line. Repeat it for each part, in the order of work")
    add("spec", "scoper: post the spec and send it to its check")
    add("built", "builder: hand over the pull request")
    cmd = add("verdict", "a checking agent: post a verdict")
    cmd.add_argument("--agent", required=True)
    cmd.add_argument("--result", required=True, choices=("pass", "fail"))
    cmd.add_argument("--rev", required=True, help="the rev that status printed when you began")
    cmd.add_argument("--lines", metavar="FILE", help="a JSON list of what you found on lines of the pull request, each with path, line "
                     "and body, and start_line for more than one line, or side LEFT for a deleted one")
    signed = [add("comment", "any agent: post an answer that moves nothing"), add("human", "any agent: stop and ask a person")]
    cmd = add("reply", "any agent: answer in the thread of a comment on a line. It moves nothing")
    signed.append(cmd)
    cmd.add_argument("--comment", required=True, type=comment_id, help="the id of a comment of the thread, such as r123")
    cmd = add("send", "any agent: send the ticket to the stage that a person asks for")
    signed.append(cmd)
    cmd.add_argument("--stage", required=True)
    cmd.add_argument("--comment", required=True, type=comment_id, help="the id of the person's comment, r123 for one on a line")
    cmd = add("approve", "any agent: record a person's yes in place of an agent's verdict")
    signed.append(cmd)
    cmd.add_argument("--comment", required=True, type=comment_id, help="the id of the person's comment, r123 for one on a line")
    cmd.add_argument("--agent", action="append", default=[],
                     help="whose finding the person accepts, where a stage has more than one agent. Repeat it for both")
    for cmd in signed:
        cmd.add_argument("--as", dest="who", required=True, metavar="AGENT", help="your own name. It heads the comment")
    cmd = add("picture", "upload a picture and print the Markdown that shows it in a comment", number=False, text=False)
    cmd.add_argument("picture", help="a PNG, JPEG, GIF or WebP")
    cmd.add_argument("--alt", required=True, help="what it shows, in a few words")
    add("watch", "watcher: move, restart or hand over what stands still", number=False, text=False)
    add("labels", "make the labels in the repository", number=False, text=False)
    return top


def remarks(file):
    """What an agent found on lines, from its file."""
    if not file:
        return []
    try:
        found = json.loads(Path(file).read_text("utf-8"))
    except ValueError as err:
        raise Refused(f"{file} is no JSON: {err}") from err
    kinds = {"path": str, "line": int, "body": str}
    if not isinstance(found, list) or not all(isinstance(r, dict) and all(isinstance(r.get(k), t) and r[k] for k, t in kinds.items())
                                              and isinstance(r.get("start_line", 1), int) for r in found):
        raise Refused(f"{file} must be a list of objects with path, line and body.")
    return found


def main(argv=None):
    args = parser().parse_args(argv)
    config = json.loads(Path(os.environ.get("FLOW_CONFIG", Path(__file__).with_name("flow.json"))).read_text("utf-8"))
    flow = Flow(config, GitHub(), say=lambda text: print(text, flush=True), skills=Skills(config["skills"]))
    try:
        text = Path(args.file).read_text("utf-8").strip() if getattr(args, "file", None) else ""
        if getattr(args, "file", None) and not text:
            raise Refused(f"{args.file} is empty.")
        flow.who = getattr(args, "who", None)
        if flow.who and flow.who not in config["agents"]:
            raise Refused(f"{flow.who} is no agent of the factory. Its agents are {', '.join(config['agents'])}.")
        match args.command:
            case "status": flow.status(args.number)
            case "skills": flow.show_skills(args.number, args.agent, args.name)
            case "take": flow.take(args.number, args.agent, args.comment)
            case "describe": flow.describe(args.number, args.priority, args.effort)
            case "needs-spec": flow.needs_spec(args.number, text)
            case "split": flow.split(args.number, [Path(p).read_text("utf-8") for p in args.part], text)
            case "spec": flow.give_spec(args.number, text)
            case "built": flow.built(args.number, text)
            case "verdict": flow.verdict(args.number, args.agent, args.result, args.rev, text, remarks(args.lines))
            case "comment": flow.note(args.number, text)
            case "reply": flow.reply(args.number, args.comment, text)
            case "human": flow.human(args.number, text)
            case "send": flow.send(args.number, args.stage, args.comment, text)
            case "approve": flow.approve(args.number, args.comment, text, args.agent)
            case "picture": flow.picture(args.picture, args.alt)
            case "watch": flow.watch()
            case "labels": flow.labels()
    except Refused as err:
        print(f"refused: {err}", file=sys.stderr)
        return 3
    except BrokenPipeError:
        # The reader took a part and left. Python would complain once more when it closes the output.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except (ApiError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
