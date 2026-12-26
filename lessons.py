"""The lessons of the factory: short files in lessons/ that say what earlier tickets taught. A run gets the few that fit
its agent and its ticket. A person merges each one, so an agent cannot remember something by itself. See
lessons/README.md."""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

FOLDER = Path(__file__).with_name("lessons")
FIELDS = {"for", "paths", "from", "added", "until"}
NEEDED = FIELDS - {"paths"}
# What no lesson may hold. The rules and the moves are in stations/ and flow.py, so a lesson that names a verdict or a
# label wants to steer the ticket. The rest would show a secret or a person to every later run.
FORBIDDEN = {
    "a command of flow.py": re.compile(r"flow\.py|--(?:result|cause|again)\b"),
    "a label of the flow": re.compile(r"\b(?:stage|doing):[a-z]|needs:human"),
    "an account": re.compile(r"(?<![\w/`])@[A-Za-z0-9][\w-]*"),
    "an e-mail address": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "an IP address": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    "a secret": re.compile(r"gh[a-z]_\w{16,}|github_pat_\w+|\bsk-[\w-]{16,}|AKIA[0-9A-Z]{12,}|-----BEGIN|eyJ[\w-]{20,}"),
    "a hidden comment": re.compile(r"<!--"),
}


@dataclass(frozen=True)
class Lesson:
    id: str
    agents: tuple
    paths: tuple
    sources: tuple
    added: date
    until: date
    text: str

    def fits(self, touched):
        """Whether the ticket touches what the lesson is about. A lesson without paths is about every ticket."""
        return not self.paths or any(name.startswith(path) for name in touched for path in self.paths)


def words(value):
    return tuple(part for part in re.split(r"[,\s]+", value) if part)


def read(path):
    """Reads one file, or says with a ValueError what is wrong with its form."""
    head, found, text = path.read_text("utf-8").removeprefix("---\n").partition("\n---\n")
    fields = dict(re.findall(r"^(\w+): *(.*?) *$", head, re.MULTILINE))
    if not found or set(fields) - FIELDS or NEEDED - set(fields):
        raise ValueError(f"{path.name} needs the fields {', '.join(sorted(NEEDED))} between two lines of ---, and may have paths.")
    return Lesson(path.stem, words(fields["for"]), words(fields.get("paths", "")), words(fields["from"]),
                  date.fromisoformat(fields["added"]), date.fromisoformat(fields["until"]), text.strip())


def load(folder=FOLDER):
    """Every lesson that can be read. A broken file must not stop a station, and the tests find it before a merge."""
    out = []
    for path in sorted(folder.glob("*.md")):
        if path.name == "README.md":
            continue
        try:
            out.append(read(path))
        except ValueError:
            continue
    return out


def problems(lesson, config):
    """What keeps a lesson from being merged."""
    limits, owner = config["lessons"], config["repo"]
    source = re.compile(rf"https://github\.com/{re.escape(owner)}(?:-factory)?/(?:issues|pull|commit)/\w+(?:#[\w-]+)?\Z")
    out = [f"it holds {what}" for what, found in FORBIDDEN.items() if found.search(lesson.text)]
    if not lesson.text or len(lesson.text) > limits["length"]:
        out.append(f"it has {len(lesson.text)} characters, and 1 to {limits['length']} are allowed")
    if not lesson.agents or set(lesson.agents) - {"all", *config["agents"]}:
        out.append("`for` names no agent, or one that the factory does not have")
    if not lesson.sources or not all(source.match(link) for link in lesson.sources):
        out.append("`from` must hold the addresses of the tickets, comments or commits that taught it")
    if not 0 < (lesson.until - lesson.added).days <= limits["days"]:
        out.append(f"`until` must be 1 to {limits['days']} days after `added`")
    return out


def pick(lessons, agent, touched, today, show):
    """The lessons for a run, the closest first, and the ids of those that did not fit in. A lesson about a path counts
    as closer than one about everything, and a newer one as closer than an older one."""
    mine = [lesson for lesson in lessons
            if {"all", agent} & set(lesson.agents) and lesson.until >= today and lesson.fits(touched)]
    mine.sort(key=lambda lesson: (bool(lesson.paths), lesson.added), reverse=True)
    return mine[:show], [lesson.id for lesson in mine[show:]]


def shown(lesson):
    return {"id": lesson.id, "lesson": lesson.text, "from": list(lesson.sources)}
