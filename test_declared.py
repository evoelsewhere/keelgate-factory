"""Holds the declared agents and triggers to flow.json. A stage without its trigger would stop every ticket there."""

import json
import os
import re
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).parent
FLOW = json.loads((HERE / "flow.json").read_text("utf-8"))


def load(name):
    return [doc for doc in yaml.safe_load_all((HERE / "keelgate" / name).read_text("utf-8")) if doc]


AGENTS = {a["metadata"]["name"]: a["spec"] for a in load("agents.yaml")}
TRIGGERS = {t["metadata"]["name"]: t["spec"] for t in load("triggers.yaml")}


def agents_of(trigger):
    return trigger["routing"]["candidates"] if "routing" in trigger else [trigger["agent"]]


class DeclaredTest(unittest.TestCase):
    def test_comments_call_an_agent_as_the_console_does(self):
        self.assertEqual({name: called.split(" ", 1)[1] for name, called in FLOW["agents"].items()},
                         {name: spec["displayName"] for name, spec in AGENTS.items()})

    def test_each_agent_has_the_harness_of_its_model(self):
        for name, spec in AGENTS.items():
            harness = {"anthropic": "claude-code", "openai": "codex"}.get(spec["model"]["family"], "evo")
            self.assertEqual(spec["framework"], harness, name)
            self.assertIn(spec["model"].get("reasoningEffort"), ("medium", "high"), name)

    def test_a_run_may_spend_20_to_50_dollars(self):
        for name, spec in AGENTS.items():
            budget = spec["budget"]
            self.assertTrue(20 <= budget["perRunLimitUSD"] <= 50, name)
            self.assertLessEqual(budget["perRunLimitUSD"], budget["limitUSD"], name)

    def test_what_an_agent_reads_first_fits_into_one_output(self):
        """Claude Code shows 30000 characters of a command, and only the beginning of one that prints more."""
        for name in AGENTS:
            texts = [(HERE / "stations" / f"{file}.md").read_text("utf-8") for file in ("README", name)]
            self.assertLess(sum(map(len, texts)), 30000, name)

    def test_each_agent_opens_its_sandbox_before_it_reads_its_rules(self):
        """keelgate keeps the home folder of a sandbox for days, so the rules in it are old until they are pulled."""
        for name, spec in AGENTS.items():
            prompt = " ".join(spec["systemPrompt"].split())
            opens, reads = prompt.find("provision_sandbox"), prompt.find("`git -C ~/factory pull -q --ff-only; cat ~/factory/stations/README.md")
            self.assertTrue(0 <= opens < reads, name)
            self.assertIn(f"~/factory/stations/{name}.md`", prompt)
            self.assertTrue((HERE / "stations" / f"{name}.md").exists(), name)

    def test_each_stage_runs_again_when_keelgate_cut_it_off(self):
        for name, spec in TRIGGERS.items():
            if "label.name" in spec.get("match", {}) and "agent" in spec:
                self.assertTrue(spec.get("runAgainOnLoss"), name)

    def test_each_stage_starts_its_agents(self):
        started = {(t["match"]["label.name"][0], t["eventType"], agent)
                   for t in TRIGGERS.values() if "label.name" in t.get("match", {}) for agent in agents_of(t)}
        wanted = {("stage:" + s["name"], {"issue": "issues", "pull": "pull_request"}[s["on"]], agent)
                  for s in FLOW["stages"] for agent in s["agents"]}
        # The first build starts on the issue, where there is no pull request yet.
        wanted.add(("stage:build", "issues", "builder"))
        self.assertEqual(started, wanted)

    def test_webhooks_listen_to_the_developed_repository_only(self):
        for name, spec in TRIGGERS.items():
            if spec.get("kind") != "scheduled":
                self.assertEqual(spec["match"]["repository.full_name"], [FLOW["repo"]], name)

    def test_comment_trigger_names_the_bot_and_takes_listed_people_only(self):
        self.assertEqual(TRIGGERS["factory-comment"]["matchContains"]["comment.body"], ["@" + FLOW["mention"]])
        # An answer in a thread needs no mention.
        self.assertNotIn("matchContains", TRIGGERS["factory-line-comment"])
        for name in ("factory-comment", "factory-line-comment"):
            # The bot is a member of the organization. A role would let its own comments start runs.
            restriction = TRIGGERS[name]["senderRestriction"]
            self.assertNotIn("roles", restriction)
            self.assertEqual(restriction["ids"], TRIGGERS["factory-comment"]["senderRestriction"]["ids"])
            self.assertFalse({i.lower() for i in restriction["ids"]} & {b.lower() for b in FLOW["bots"]})
            self.assertLessEqual({p.lower() for p in FLOW["people"]}, {i.lower() for i in restriction["ids"]})

    def test_who_gives_work_to_the_bot_is_listed(self):
        """keelgate knows the cause of a run by the list. What a run remembers waits for a person without a known cause."""
        people = TRIGGERS["factory-comment"]["senderRestriction"]
        for name in ("factory-assigned", "factory-pull-assigned", "factory-pull-review-requested"):
            self.assertEqual(TRIGGERS[name]["senderRestriction"], people, name)

    def test_new_issue_of_a_member_is_routed_as_one_at_triage(self):
        spec = TRIGGERS["factory-new"]
        self.assertEqual((spec["eventType"], spec["match"]["action"]), ("issues", ["opened"]))
        self.assertEqual(spec["senderRestriction"]["roles"], ["OWNER", "MEMBER", "COLLABORATOR"])
        self.assertEqual(spec["routing"], TRIGGERS["factory-triage"]["routing"])
        self.assertTrue([s for s in FLOW["stages"] if s["name"] == "triage"][0]["one"])

    def test_issue_assigned_to_the_bot_is_routed_as_one_at_triage(self):
        spec = TRIGGERS["factory-assigned"]
        self.assertEqual((spec["eventType"], spec["match"]["action"]), ("issues", ["assigned"]))
        self.assertEqual(spec["match"]["assignee.login"], [FLOW["mention"]])
        self.assertEqual(spec["routing"], TRIGGERS["factory-triage"]["routing"])

    def test_pull_request_given_to_the_bot_starts_one_agent(self):
        for name, action, person in (("factory-pull-assigned", "assigned", "assignee"),
                                     ("factory-pull-review-requested", "review_requested", "requested_reviewer")):
            spec = TRIGGERS[name]
            self.assertEqual((spec["eventType"], spec["match"]["action"]), ("pull_request", [action]))
            self.assertEqual(spec["match"][f"{person}.login"], [FLOW["mention"]])
            self.assertEqual(agents_of(spec), ["risk-reviewer"])

    def test_only_a_choice_of_one_is_routed(self):
        """A stage of two agents needs both, and a model must not leave one out."""
        self.assertEqual({n for n, t in TRIGGERS.items() if "routing" in t}, {"factory-assigned", "factory-new", "factory-triage", "factory-comment", "factory-line-comment"})
        for name, spec in TRIGGERS.items():
            if "routing" in spec:
                self.assertIn(spec["routing"]["fallback"], spec["routing"]["candidates"], name)
                self.assertNotIn("multiple", spec["routing"], name)

    def test_comment_can_reach_every_agent_with_a_station(self):
        spec = TRIGGERS["factory-comment"]
        self.assertEqual(set(spec["routing"]["candidates"]), set(AGENTS) - {"watcher"})
        self.assertIn("comments.md", spec["promptTemplate"])
        self.assertIn("{{ comment.body }}", spec["promptTemplate"], "the model sees nothing else")

    def test_comment_on_a_line_can_reach_every_agent_of_a_pull_request(self):
        spec = TRIGGERS["factory-line-comment"]
        self.assertEqual((spec["eventType"], spec["match"]["action"]), ("pull_request_review_comment", ["created"]))
        self.assertEqual(set(spec["routing"]["candidates"]), {a for s in FLOW["stages"] if s["on"] == "pull" for a in s["agents"]})
        for need in ("comments.md", "r{{ comment.id }}", "{{ comment.body }}", "{{ comment.path }}", "{{ comment.diff_hunk }}"):
            self.assertIn(need, spec["promptTemplate"])

    def test_every_agent_has_a_station_and_a_trigger(self):
        self.assertEqual({agent for t in TRIGGERS.values() for agent in agents_of(t)}, set(AGENTS))
        for name, spec in AGENTS.items():
            self.assertTrue((HERE / "stations" / f"{name}.md").is_file(), name)
            self.assertIn(f"~/factory/stations/{name}.md", spec["systemPrompt"])

    def test_finished_runs_give_their_memory_back(self):
        """A run that is kept open holds its sandbox, and on a small host the next station waits for just that."""
        for name, spec in TRIGGERS.items():
            self.assertNotIn("idleTimeoutSecs", spec, name)

    def test_environments_exist(self):
        names = {e["metadata"]["name"] for e in load("environments.yaml")}
        for name, spec in AGENTS.items():
            self.assertIn(spec["environments"][0]["name"], names, name)

    def test_each_sandbox_has_the_code_and_the_rules(self):
        for environment in load("environments.yaml"):
            script = environment["spec"]["setupScript"]
            self.assertIn(f"https://github.com/{FLOW['repo']} ~/main\n", script)
            self.assertIn(f"https://github.com/{FLOW['repo']}-factory ~/factory\n", script)

    def test_commits_belong_to_the_account_of_the_bot(self):
        """GitHub links a commit to an account by its address. Without one, each agent makes up its own."""
        login = FLOW["mention"].lstrip("@")
        for environment in load("environments.yaml"):
            script = environment["spec"]["setupScript"]
            self.assertIn(f"git config --global user.name {login}\n", script)
            self.assertRegex(script, rf"git config --global user\.email \d+\+{login}@users\.noreply\.github\.com\n")

    def test_a_write_comes_with_its_read(self):
        """keelgate matches an action exactly: issues:write alone cannot read an issue."""
        for name, spec in AGENTS.items():
            for connector in spec["connectors"]:
                for action in connector["actions"]:
                    self.assertIn(action.replace(":write", ":read"), connector["actions"], name)

    def test_who_acts_on_a_pull_request_may_write_on_it(self):
        """GitHub refuses a comment and a label there with issues:write alone."""
        on_pull = {agent for s in FLOW["stages"] if s["on"] == "pull" for agent in s["agents"]} | {"watcher"}
        for name, spec in AGENTS.items():
            self.assertEqual("pulls:write" in spec["connectors"][0]["actions"], name in on_pull, name)

    def test_only_the_builder_writes_code_and_nobody_writes_workflows(self):
        for name, spec in AGENTS.items():
            for connector in spec["connectors"]:
                self.assertEqual("contents:write" in connector["actions"], name == "builder", name)
                self.assertNotIn("workflows:write", connector["actions"])
                self.assertEqual(connector["resources"], [FLOW["repo"].split("/")[1]], name)
            self.assertGreater(spec["budget"]["perRunLimitUSD"], 0, name)

    def test_every_sandbox_can_open_the_pictures_of_a_comment(self):
        for environment in load("environments.yaml"):
            self.assertLessEqual({"github.com", "github-production-user-asset-6210df.s3.amazonaws.com"},
                                 set(environment["spec"]["egressHosts"]), environment["metadata"]["name"])

    def test_agents_read_the_rules_and_cannot_change_them(self):
        repo = FLOW["repo"].split("/")[1] + "-factory"
        for name, spec in AGENTS.items():
            connection = spec["connectors"][0]["connection"]
            here = [s for s in spec["scopes"] if f":{repo}:" in s]
            self.assertEqual(here, [f"connection:{connection}:contents:{repo}:read"], name)

    def test_each_station_but_the_watcher_has_skills(self):
        rules = FLOW["skills"]
        self.assertEqual({agent for rule in rules["read"] for agent in rule["agents"]}, set(AGENTS) - {"watcher"})
        self.assertLessEqual({agent for group in rules["fits"] for agent in group["agents"]}, set(AGENTS))
        for rule in rules["read"]:
            self.assertLessEqual(set(rule), {"agents", "names", "on", "bug", "failed", "files"})
            self.assertLessEqual(rule.get("failed", 0), FLOW["returns"], "a ticket never comes back that often")

    def test_a_station_names_only_skills_that_its_agent_gets(self):
        rules = FLOW["skills"]
        known = {n for r in rules["read"] for n in r["names"]} | {n for g in rules["fits"] for n in g["names"]} | set(rules["aside"])
        for agent in AGENTS:
            text = (HERE / "stations" / f"{agent}.md").read_text("utf-8")
            own = {n for r in rules["read"] if agent in r["agents"] for n in r["names"]}
            own |= {n for g in rules["fits"] if agent in g["agents"] for n in g["names"]}
            named = {n for n in re.findall(r"[*`]{1,2}([a-z]+(?:-[a-z]+)*)[*`]{1,2}", text) if n in known}
            self.assertLessEqual(named, own, agent)

    @unittest.skipUnless(os.environ.get("KEELGATE"), "set KEELGATE to a checkout of keelgate")
    def test_every_skill_of_keelgate_has_its_place(self):
        """A new one is given to a station, or put aside with the reason. Otherwise nobody would ever read it."""
        folder = Path(os.environ["KEELGATE"]) / ".claude/skills"
        there = {p.parent.name for p in folder.glob("*/SKILL.md")}
        rules = FLOW["skills"]
        used = {n for r in rules["read"] for n in r["names"]} | {n for g in rules["fits"] for n in g["names"]}
        for name in used:
            self.assertTrue((folder / (f"{name}.md" if "/" in name else f"{name}/SKILL.md")).is_file(), name)
        self.assertEqual({n for n in used if "/" not in n} | set(rules["aside"]), there)
        self.assertFalse(used & set(rules["aside"]))


if __name__ == "__main__":
    unittest.main()
