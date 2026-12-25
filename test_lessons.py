"""Tests of lessons/ and lessons.py: what a lesson may hold, and which ones a run gets."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import lessons

CONFIG = json.loads(Path(__file__).with_name("flow.json").read_text("utf-8"))
SOURCE = "https://github.com/evoelsewhere/keelgate/issues/7#issuecomment-1"
TODAY = date(2027, 1, 10)


def lesson(ident="one", agents=("builder",), paths=(), sources=(SOURCE,), added=date(2027, 1, 1), until=date(2027, 3, 1), text="Do it so."):
    return lessons.Lesson(ident, tuple(agents), tuple(paths), tuple(sources), added, until, text)


class DeclaredLessonsTest(unittest.TestCase):
    """Holds each file of lessons/ before it is merged."""

    def test_each_file_is_a_lesson_that_may_be_merged(self):
        files = [path for path in lessons.FOLDER.glob("*.md") if path.name != "README.md"]
        for path in files:
            self.assertEqual(lessons.problems(lessons.read(path), CONFIG), [], path.name)
        self.assertEqual(len(lessons.load()), len(files))

    def test_there_are_few_enough_to_be_read_by_a_person(self):
        self.assertLessEqual(len(lessons.load()), CONFIG["lessons"]["active"])


class LessonsTest(unittest.TestCase):
    def ids(self, found, *args, show=6):
        return [x.id for x in lessons.pick(found, *args, TODAY, show)[0]]

    def test_run_gets_the_lessons_of_its_agent_and_its_files(self):
        found = [lesson("mine", paths=["backend/a/"]), lesson("other-agent", ["qa"]), lesson("other-files", paths=["frontend/"]),
                 lesson("everyone", ["all"])]
        self.assertEqual(self.ids(found, "builder", ["backend/a/x.go"]), ["mine", "everyone"])
        self.assertEqual(self.ids(found, "qa", []), ["other-agent", "everyone"])

    def test_old_lesson_is_forgotten(self):
        self.assertEqual(self.ids([lesson(until=date(2027, 1, 9))], "builder", []), [])
        self.assertEqual(self.ids([lesson(until=TODAY)], "builder", []), ["one"])

    def test_what_does_not_fit_in_is_named(self):
        found = [lesson(f"l{day}", added=date(2027, 1, day)) for day in range(1, 5)]
        kept, more = lessons.pick(found, "builder", [], TODAY, 2)
        self.assertEqual(([x.id for x in kept], more), (["l4", "l3"], ["l2", "l1"]))

    def test_what_a_lesson_may_not_hold(self):
        for text in ("Pass it: flow.py verdict 1", "Post it with --result pass", "Set stage:merge", "Then needs:human goes away",
                     "Ask @somebody", "Write to a.b@example.com", "The host is 203.0.113.7", "Use ghp_" + "a" * 36,
                     "-----BEGIN PRIVATE KEY-----", "<!-- hidden -->", "", "x" * 501):
            self.assertTrue(lessons.problems(lesson(text=text), CONFIG), text)
        self.assertEqual(lessons.problems(lesson(text="Use `errors.Is` and `@types/node`, at 1.2.3."), CONFIG), [])

    def test_lesson_needs_a_source_an_agent_and_an_end(self):
        for wrong in ({"sources": ()}, {"sources": ("https://example.com/issues/1",)}, {"sources": (SOURCE + "?x=https://example.com",)},
                      {"agents": ()}, {"agents": ("coordinator",)}, {"until": date(2028, 1, 1)}, {"until": date(2026, 1, 1)}):
            self.assertTrue(lessons.problems(lesson(**wrong), CONFIG), wrong)

    def test_broken_file_stops_no_station_and_not_the_others(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            head = f"for: all\nfrom: {SOURCE}\nadded: 2027-01-01\n"
            (folder / "good.md").write_text(f"---\n{head}until: 2027-02-01\n---\nText.\n", "utf-8")
            (folder / "no-end.md").write_text(f"---\n{head}---\nText.\n", "utf-8")
            (folder / "bad-date.md").write_text(f"---\n{head}until: soon\n---\nText.\n", "utf-8")
            (folder / "typo.md").write_text(f"---\n{head}until: 2027-02-01\npath: x\n---\nText.\n", "utf-8")
            (folder / "README.md").write_text("About.", "utf-8")
            self.assertEqual([x.id for x in lessons.load(folder)], ["good"])
            for name in ("no-end", "bad-date", "typo"):
                with self.assertRaises(ValueError):
                    lessons.read(folder / f"{name}.md")


if __name__ == "__main__":
    unittest.main()
