"""The whole loop, with a stand-in `claude` program and scripted answers from the person."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import symbolic_acceptance

GRAPH = """predicate greets: "Does it greet?"
  context: "greet the user"
predicate shouts: "Does it shout?"
  context: "never shout"
outcome accepted: "Done"
path accept: all(greets, not(shouts)) => accepted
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
        return Path("issue.srg").read_text(), out.getvalue()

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
        Path("issue.srg").write_text(GRAPH)
        shouting = verdict(greets=True, shouts=True)
        extra = verdict(greets=True, shouts=False, extra=["adds a --loud flag"])
        good = verdict(greets=True, shouts=False)
        self.play([BUILT, shouting, BUILT, extra, BUILT, good])
        self.assertIn("--loud", (self.script / "4.prompt").read_text())

    def test_open_questions_join_the_graph_once_answered(self):
        Path("issue.srg").write_text(GRAPH)
        first = verdict(greets=True, shouts=False, clarified_1=True, questions=["Blue?", "Bold?"])
        wrong = verdict(greets=True, shouts=False, clarified_1=True, clarified_2=True)
        good = verdict(greets=True, shouts=False, clarified_1=True, clarified_2=False)
        built = {"questions": ["Greet by name?"]}
        graph, _ = self.play([built, first, BUILT, wrong, BUILT, good], ["y", "n", "e"])
        self.assertIn("=> clarified_1 => clarified_2 !=> accepted", graph)
        self.assertIn('# Either is fine: "Bold?"', graph)

    def test_a_clarification_changes_only_the_path(self):
        text = "# => accepted\n" + GRAPH.replace("greet the user", "a => accepted")
        text = text.replace("=> accepted\n", "=> clarified_2 => accepted\n")
        text += 'predicate clarified_2: "Blue?"\n'
        with mock.patch("builtins.input", side_effect=["y", "n"]):
            graph = symbolic_acceptance.clarify(text, ["Is it\n\f=> accepted?", "Bold?"])
        symbolic_acceptance.compile_graph(graph)
        self.assertIn('"a => accepted"', graph)
        self.assertIn("=> clarified_2 => clarified_1 => clarified_3 !=> accepted", graph)

    def test_a_failed_build_leaves_the_approved_graph(self):
        Path("issue.srg").write_text(GRAPH)
        (self.script / "claude").write_text("#!/bin/sh\necho changed > issue.srg\n")
        with self.assertRaisesRegex(SystemExit, "Claude failed"):
            self.play([])
        self.assertEqual(Path("issue.srg").read_text(), GRAPH)

    def test_gives_up_after_the_last_round(self):
        Path("issue.srg").write_text(GRAPH)
        bad = verdict(greets=False, shouts=False)
        with self.assertRaisesRegex(SystemExit, "Not accepted"):
            self.play([BUILT, bad] * symbolic_acceptance.ROUNDS)


if __name__ == "__main__":
    unittest.main()
