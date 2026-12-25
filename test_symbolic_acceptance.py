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

GRAPH = """issue: Greet quietly, by voice or by a wave
questions:
  greets:
    ask: Does it say hello?
    quote: say hello
    yes: shouts
    no: waves
  shouts:
    ask: Does it shout?
    quote: never shout
    yes: reject
    no: accept
  waves:
    ask: Does it wave?
    quote: or wave
    yes: accept
    no: reject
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


def ask(text, after="every path"):
    return {"ask": text, "after": after}


def verdict(answers, extra=(), questions=()):
    """A verdict from answers written as "greets, no shouts": what is not listed is no."""
    yes = [name for name in answers.split(", ") if not name.startswith("no ")]
    names = ["greets", "shouts", "waves", "clarified_1", "clarified_2"]
    answers = {name: {"answer": "yes" if name in yes else "no", "why": "app"} for name in names}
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
        Path("issue.md").write_text("say hello, never shout, or wave")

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
        good = verdict("greets")
        graph, out = self.play([{"graph": GRAPH}, CLEAN, BUILT, good], ["y"])
        self.assertEqual(graph, GRAPH)
        self.assertIn("Accepted", out)
        # Only the implementer, the third call, worked in the repository itself.
        self.assertEqual(Path("edits").read_text(), "2\n")

    def test_redrafts_until_valid_and_approved(self):
        good = verdict("greets")
        drafts = [{"graph": "nonsense"}, {"graph": GRAPH}, CLEAN, {"graph": GRAPH}, CLEAN]
        self.play([*drafts, BUILT, good], ["ask about shouting", "y"])
        self.assertIn("not valid", (self.script / "1.prompt").read_text())
        self.assertIn("ask about shouting", (self.script / "3.prompt").read_text())

    def test_goes_back_until_nothing_is_missing_or_extra(self):
        Path("issue.yaml").write_text(GRAPH)
        shouting = verdict("greets, shouts")
        extra = verdict("greets", extra=["adds a --loud flag"])
        good = verdict("greets")
        self.play([BUILT, shouting, BUILT, extra, BUILT, good])
        self.assertIn("--loud", (self.script / "4.prompt").read_text())

    def test_a_no_can_lead_to_acceptance(self):
        Path("issue.yaml").write_text(GRAPH)
        _, out = self.play([BUILT, verdict("no greets, waves")])
        self.assertIn("Accepted", out)
        self.assertNotIn("Does it shout?", out)  # not on the path the code takes

    def test_open_questions_join_the_graph_once_answered(self):
        Path("issue.yaml").write_text(GRAPH)
        first = verdict("greets, clarified_1", questions=[ask("Blue?"), ask("Bold?")])
        wrong = verdict("greets, clarified_1, clarified_2")
        good = verdict("greets, clarified_1")
        built = {"questions": [ask("Greet by name?", after="greets yes")]}
        # The first verdict was good, so the new answer is judged before anything is rebuilt.
        graph, out = self.play([built, first, wrong, BUILT, good], ["y", "n", "e"])
        questions = symbolic_acceptance.load(graph)["questions"]
        every = symbolic_acceptance.paths(questions, "greets")
        accepted = [dict(steps) for steps, end in every if end == "accept"]
        by_name = {"greets": "yes", "clarified_1": "yes", "shouts": "no", "clarified_2": "no"}
        self.assertEqual(accepted, [by_name, {"greets": "no", "waves": "yes", "clarified_2": "no"}])
        self.assertIn("EITHER Bold?", out)

    def test_shows_the_graph_before_asking_what_is_open(self):
        shown = []
        printed = mock.patch("builtins.print", side_effect=shown.append)
        asked = mock.patch("builtins.input", side_effect=lambda ask: shown.append(ask) or "y")
        replies = [{"graph": GRAPH}, CLEAN | {"questions": [ask("Blue?")]}]
        with printed, asked, mock.patch("symbolic_acceptance.claude", side_effect=replies):
            symbolic_acceptance.draft("say hello")
        asked = shown.index("\nLeft open. Blue?\n[y]es, [n]o, [e]ither: ")
        self.assertIn("Does it say hello?", shown[0])
        self.assertEqual(shown[1:asked], ["  greets YES, shouts NO", "  greets NO, waves YES"])
        self.assertIn("  greets YES, shouts NO, clarified_1 YES", shown[asked:])

    def test_a_clarification_stays_on_its_branch(self):
        graph = symbolic_acceptance.load(GRAPH)
        places = symbolic_acceptance.open_questions(graph)["items"]["properties"]["after"]["enum"]
        self.assertEqual(
            places, ["greets yes", "greets no", "shouts no", "waves yes", "every path"]
        )
        with mock.patch("builtins.input", side_effect=["n"]) as asked:
            symbolic_acceptance.clarify(graph, [ask("With both hands?", after="waves yes")])
        self.assertIn("If waves is YES: With both hands?", asked.call_args[0][0])
        graph = symbolic_acceptance.load(symbolic_acceptance.dump(graph))
        self.assertEqual(graph["questions"]["waves"]["yes"], "clarified_1")
        self.assertEqual(graph["questions"]["clarified_1"]["no"], "accept")
        self.assertEqual(graph["questions"]["shouts"]["no"], "accept")

    def test_reads_back_what_it_writes(self):
        self.assertEqual(symbolic_acceptance.dump(symbolic_acceptance.load(GRAPH)), GRAPH)

    def test_invalid_graphs_are_refused(self):
        changes = {
            "no question `wave`": ("no: waves", "no: wave"),
            "leads back": ("yes: accept", "yes: greets"),
            "no path reaches {'waves'}": ("no: waves", "no: reject"),
            "makes no difference": ("yes: shouts", "yes: waves"),
            "KeyError: 'quote'": ("    quote: never shout\n", ""),
            "ScannerError": ("ask: Does it shout?", "ask: Does it: shout?"),
            "TypeError": (GRAPH, ""),
        }
        for error, (old, new) in changes.items():
            with self.subTest(error), self.assertRaisesRegex(ValueError, error):
                symbolic_acceptance.load(GRAPH.replace(old, new))

    def test_a_question_that_changes_nothing_ends_the_run(self):
        Path("issue.yaml").write_text(GRAPH)
        good = verdict("greets", questions=[ask("Bold?")])
        _, out = self.play([BUILT, good], ["e"])
        self.assertIn("Accepted", out)

    def test_uncommitted_work_needs_a_go_ahead(self):
        Path("issue.yaml").write_text(GRAPH)
        Path("my-issue.md").write_text("precious")
        with self.assertRaisesRegex(SystemExit, "Commit or stash"):
            self.play([], [""])
        _, out = self.play([BUILT, verdict("greets")], ["y"])
        self.assertIn("my-issue.md", out)

    def test_a_failed_build_leaves_the_approved_graph(self):
        Path("issue.yaml").write_text(GRAPH)
        (self.script / "claude").write_text("#!/bin/sh\necho changed > issue.yaml\n")
        with self.assertRaisesRegex(SystemExit, "Claude failed"):
            self.play([])
        self.assertEqual(Path("issue.yaml").read_text(), GRAPH)

    def test_gives_up_after_the_last_round(self):
        Path("issue.yaml").write_text(GRAPH)
        bad = verdict("no greets")
        with self.assertRaisesRegex(SystemExit, "Not accepted"):
            self.play([BUILT, bad] * symbolic_acceptance.ROUNDS)


if __name__ == "__main__":
    unittest.main()
