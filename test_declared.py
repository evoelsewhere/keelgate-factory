"""Holds the declared agents and triggers to flow.json. A stage without its trigger would stop every ticket there."""

import json
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).parent
FLOW = json.loads((HERE / "flow.json").read_text("utf-8"))


def load(name):
    return [doc for doc in yaml.safe_load_all((HERE / "keelgate" / name).read_text("utf-8")) if doc]


AGENTS = {a["metadata"]["name"]: a["spec"] for a in load("agents.yaml")}
TRIGGERS = {t["metadata"]["name"]: t["spec"] for t in load("triggers.yaml")}


class DeclaredTest(unittest.TestCase):
    def test_each_stage_starts_its_agents(self):
        started = {(t["match"]["label.name"][0], t["eventType"], t["agent"])
                   for t in TRIGGERS.values() if "label.name" in t.get("match", {})}
        events = {"issue": ["issues"], "pull": ["pull_request"], "both": ["issues", "pull_request"]}
        wanted = {("stage:" + s["name"], event, agent)
                  for s in FLOW["stages"] for agent in s["agents"] for event in events[s["on"]]}
        # The first build starts on the issue, where there is no pull request yet.
        wanted.add(("stage:build", "issues", "builder"))
        self.assertEqual(started, wanted)

    def test_webhooks_listen_to_the_developed_repository_only(self):
        for name, spec in TRIGGERS.items():
            if spec.get("kind") != "scheduled":
                self.assertEqual(spec["match"]["repository.full_name"], [FLOW["repo"]], name)

    def test_comment_trigger_names_the_bot_and_takes_members_only(self):
        spec = TRIGGERS["factory-comment"]
        self.assertEqual(spec["matchContains"]["comment.body"], ["@" + FLOW["mention"]])
        self.assertEqual(spec["senderRestriction"]["roles"], ["OWNER", "MEMBER", "COLLABORATOR"])

    def test_new_issue_of_a_member_goes_to_the_coordinator(self):
        spec = TRIGGERS["factory-new"]
        self.assertEqual((spec["eventType"], spec["match"]["action"], spec["agent"]), ("issues", ["opened"], "coordinator"))
        self.assertEqual(spec["senderRestriction"]["roles"], ["OWNER", "MEMBER", "COLLABORATOR"])

    def test_every_agent_has_a_station_and_a_trigger(self):
        self.assertEqual({t["agent"] for t in TRIGGERS.values()}, set(AGENTS))
        for name, spec in AGENTS.items():
            self.assertTrue((HERE / "stations" / f"{name}.md").is_file(), name)
            self.assertIn(f"~/factory/stations/{name}.md", spec["systemPrompt"])

    def test_environments_exist(self):
        names = {e["metadata"]["name"] for e in load("environments.yaml")}
        for name, spec in AGENTS.items():
            self.assertIn(spec["environments"][0]["name"], names, name)

    def test_each_sandbox_has_the_code_and_the_rules(self):
        for environment in load("environments.yaml"):
            script = environment["spec"]["setupScript"]
            self.assertIn(f"https://github.com/{FLOW['repo']} ~/main\n", script)
            self.assertIn(f"https://github.com/{FLOW['repo']}-factory ~/factory\n", script)

    def test_a_write_comes_with_its_read(self):
        """keelgate matches an action exactly: issues:write alone cannot read an issue."""
        for name, spec in AGENTS.items():
            for connector in spec["connectors"]:
                for action in connector["actions"]:
                    self.assertIn(action.replace(":write", ":read"), connector["actions"], name)

    def test_who_acts_on_a_pull_request_may_write_on_it(self):
        """GitHub refuses a comment and a label there with issues:write alone."""
        on_pull = {agent for s in FLOW["stages"] if s["on"] != "issue" for agent in s["agents"]} | {"watcher", "coordinator"}
        for name, spec in AGENTS.items():
            self.assertEqual("pulls:write" in spec["connectors"][0]["actions"], name in on_pull, name)

    def test_only_the_builder_writes_code_and_nobody_writes_workflows(self):
        for name, spec in AGENTS.items():
            for connector in spec["connectors"]:
                self.assertEqual("contents:write" in connector["actions"], name == "builder", name)
                self.assertNotIn("workflows:write", connector["actions"])
                self.assertEqual(connector["resources"], [FLOW["repo"].split("/")[1]], name)
            self.assertGreater(spec["budget"]["perRunLimitUSD"], 0, name)

    def test_who_stores_pictures_and_who_reads_them(self):
        repo = FLOW["evidence"].split("/")[1]
        rights = {name: [s.rsplit(":", 1)[1] for s in spec["scopes"] if f":{repo}:" in s] for name, spec in AGENTS.items()}
        self.assertEqual({name: r for name, r in rights.items() if r},
                         {"builder": ["read", "write"], "qa": ["read", "write"], "po": ["read"]})

    def test_agents_read_the_rules_and_cannot_change_them(self):
        repo = FLOW["repo"].split("/")[1] + "-factory"
        for name, spec in AGENTS.items():
            connection = spec["connectors"][0]["connection"]
            here = [s for s in spec["scopes"] if f":{repo}:" in s]
            self.assertEqual(here, [f"connection:{connection}:contents:{repo}:read"], name)


if __name__ == "__main__":
    unittest.main()
