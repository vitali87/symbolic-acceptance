"""The whole loop, with a stand-in `claude` program and scripted answers from the person."""

import contextlib
import io
import itertools
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import symbolic_acceptance

GRAPH = """issue: Greet quietly
questions:
  greets:
    ask: Does it greet?
    quote: greet the user
  shouts:
    ask: Does it shout?
    quote: never shout
accept:
  all:
  - greets
  - not: shouts
"""

# Saves its prompt, tries to edit the repository, and prints the next scripted reply.
CLAUDE = """#!/bin/sh
n=$(ls "$SCRIPT" | grep -c prompt)
cat > "$SCRIPT/$n.prompt"
echo "$n" >> edits
cat "$SCRIPT/$n.reply"
"""

CLEAN = {"missing": [], "invented": [], "questions": []}
BUILT = {"questions": []}


def verdict(extra=(), questions=(), **answers):
    answers = {name: {"yes": yes, "why": "app.py:1"} for name, yes in answers.items()}
    return {"answers": answers, "extra": list(extra), "questions": list(questions)}


class Loop(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.script = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.script / "claude").write_text(CLAUDE)
        (self.script / "claude").chmod(0o755)
        path = f"{self.script}:{os.environ['PATH']}"
        self.enterContext(mock.patch.dict(os.environ, PATH=path, SCRIPT=str(self.script)))
        self.enterContext(contextlib.chdir(self.repo))
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        Path("issue.md").write_text("greet the user, never shout")

    def play(self, replies, person=()):
        """Run on the issue; return the graph it ends with and everything it printed."""
        for number, reply in enumerate(replies):
            text = json.dumps({"structured_output": reply})
            (self.script / f"{number}.reply").write_text(text)
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=person), contextlib.redirect_stdout(out):
            symbolic_acceptance.run(Path("issue.md"))
        self.assertEqual(len(list(self.script.glob("*.prompt"))), len(replies))
        return Path("issue.yaml").read_text(), out.getvalue()

    def test_from_issue_to_accepted(self):
        good = verdict(greets=True, shouts=False)
        graph, out = self.play([{"graph": GRAPH}, CLEAN, BUILT, good], ["y"])
        self.assertEqual(graph, GRAPH)
        self.assertIn("Accepted", out)
        # Only the implementer, the third call, worked in the repository itself.
        self.assertEqual(Path("edits").read_text(), "2\n")

    def test_redrafts_until_valid_and_approved(self):
        good = verdict(greets=True, shouts=False)
        drafts = [{"graph": "nonsense"}, {"graph": GRAPH}, CLEAN, {"graph": GRAPH}, CLEAN]
        self.play([*drafts, BUILT, good], ["ask about shouting", "y"])
        self.assertIn("not valid", (self.script / "1.prompt").read_text())
        self.assertIn("ask about shouting", (self.script / "3.prompt").read_text())

    def test_goes_back_until_nothing_is_missing_or_extra(self):
        Path("issue.yaml").write_text(GRAPH)
        shouting = verdict(greets=True, shouts=True)
        extra = verdict(greets=True, shouts=False, extra=["adds a --loud flag"])
        good = verdict(greets=True, shouts=False)
        self.play([BUILT, shouting, BUILT, extra, BUILT, good])
        self.assertIn("--loud", (self.script / "4.prompt").read_text())

    def test_open_questions_join_the_graph_once_answered(self):
        Path("issue.yaml").write_text(GRAPH)
        first = verdict(greets=True, shouts=False, clarified_1=True, questions=["Blue?", "Bold?"])
        wrong = verdict(greets=True, shouts=False, clarified_1=True, clarified_2=True)
        good = verdict(greets=True, shouts=False, clarified_1=True, clarified_2=False)
        built = {"questions": ["Greet by name?"]}
        # The first verdict was good, so the new answer is judged before anything is rebuilt.
        graph, out = self.play([built, first, wrong, BUILT, good], ["y", "n", "e"])
        graph = symbolic_acceptance.load(graph)
        accept = ["greets", {"not": "shouts"}, "clarified_1", {"not": "clarified_2"}]
        self.assertEqual(graph["accept"], {"all": accept})
        self.assertEqual(graph["either"], ["Bold?"])
        self.assertIn("EITHER Bold?", out)

    def test_shows_the_graph_before_asking_what_is_open(self):
        shown = []
        printed = mock.patch("builtins.print", side_effect=shown.append)
        asked = mock.patch("builtins.input", side_effect=lambda ask: shown.append(ask) or "y")
        replies = [{"graph": GRAPH}, CLEAN | {"questions": ["Blue?"]}]
        with printed, asked, mock.patch("symbolic_acceptance.claude", side_effect=replies):
            symbolic_acceptance.draft("greet the user")
        self.assertIn("Does it greet?", shown[0])
        self.assertIn("Left open: Blue?", shown[1])
        self.assertIn("clarified_1", shown[2])

    def test_accept_decides(self):
        accept = {"all": [{"any": ["a", "b"]}, {"not": "c"}]}
        for a, b, c in itertools.product([True, False], repeat=3):
            answers = {"a": a, "b": b, "c": c}
            self.assertEqual(symbolic_acceptance.holds(accept, answers), (a or b) and not c)

    def test_a_clarification_joins_any_accept(self):
        graph = {"questions": {"a": {}, "b": {}, "clarified_1": {}}, "accept": {"any": ["a", "b"]}}
        with mock.patch("builtins.input", side_effect=["n"]):
            symbolic_acceptance.clarify(graph, ["Blue?"])
        self.assertEqual(graph["accept"], {"all": [{"any": ["a", "b"]}, {"not": "clarified_2"}]})

    def test_invalid_graphs_are_refused(self):
        changes = [
            ("- greets", "- greetz"),  # no such question
            ("  - greets\n", ""),  # a question `accept` ignores
            ("not: shouts", "none: [shouts]"),
            ("    quote: never shout\n", ""),
            ("ask: Does it greet?", "ask: Does it: greet?"),
            ("ask: Does it greet?", "ask: yes"),
            ("accept:", "accepted:"),
            (GRAPH, ""),
        ]
        for old, new in changes:
            with self.subTest(new=new), self.assertRaises(ValueError):
                symbolic_acceptance.load(GRAPH.replace(old, new))

    def test_a_question_that_changes_nothing_ends_the_run(self):
        Path("issue.yaml").write_text(GRAPH)
        good = verdict(greets=True, shouts=False, questions=["Bold?"])
        _, out = self.play([BUILT, good], ["e"])
        self.assertIn("Accepted", out)

    def test_uncommitted_work_needs_a_go_ahead(self):
        Path("issue.yaml").write_text(GRAPH)
        Path("my-issue.md").write_text("precious")
        with self.assertRaisesRegex(SystemExit, "Commit or stash"):
            self.play([], [""])
        _, out = self.play([BUILT, verdict(greets=True, shouts=False)], ["y"])
        self.assertIn("my-issue.md", out)

    def test_a_failed_build_leaves_the_approved_graph(self):
        Path("issue.yaml").write_text(GRAPH)
        (self.script / "claude").write_text("#!/bin/sh\necho changed > issue.yaml\n")
        with self.assertRaisesRegex(SystemExit, "Claude failed"):
            self.play([])
        self.assertEqual(Path("issue.yaml").read_text(), GRAPH)

    def test_gives_up_after_the_last_round(self):
        Path("issue.yaml").write_text(GRAPH)
        bad = verdict(greets=False, shouts=False)
        with self.assertRaisesRegex(SystemExit, "Not accepted"):
            self.play([BUILT, bad] * symbolic_acceptance.ROUNDS)


if __name__ == "__main__":
    unittest.main()
