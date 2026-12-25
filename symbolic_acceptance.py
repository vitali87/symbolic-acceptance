"""Turn an issue into Yes/No questions a person approves, then have Claude build exactly that."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from itertools import count
from pathlib import Path

import symbolic_reasoning as sr

ROUNDS = 5
# The arrow into `accepted`, or a string or comment, whose arrows are only text.
ARROW = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|#.*|(!?=>)\s*accepted\b')

OPEN = """
questions: Yes/No questions left open, whose answer changes what gets built. Only real ambiguities,
never one the graph already settles. Ask each of the finished code, as the graph's own questions
are: "Is a long name cut between words?", not "Should it be?"."""

DRAFT = """Turn this issue into Yes/No questions, as a graph in the .srg language. Do not implement it.
Map it one to one: every requirement in the issue is a question, and every question comes from the
issue. Each question asks one thing that can be checked on the finished code. If there is a previous
graph, change only what the feedback asks for. Read the repository if it helps. The format:

policy_context: "What the issue asks for, in one sentence"
predicate locks: "Is an account locked after 5 failed logins?"
  context: "The exact words of the issue this comes from"
predicate backs_off: "Does the delay between failed logins grow?"
  context: "..."
predicate changes_sso: "Does single sign-on behave differently?"
  context: "..."
define throttled: any(locks, backs_off)
outcome accepted: "The issue is implemented"
path accept: all(throttled, not(changes_sso)) => accepted

Expressions are all(), any() and not(). `accepted` is the only outcome."""

REVIEW = """Is this graph a faithful, one-to-one representation of the issue? Do not implement it.
missing: what the issue asks for and no question covers.
invented: questions, or logic between them, that the issue does not support."""

BUILD = """Implement this approved graph in the repository, so that `accepted` is reached. Implement
exactly what the questions ask and nothing more. Test it, do not commit, and do not edit the .srg
file. If there is a verdict on the previous round, fix what it found.
Never guess what the graph leaves open: build the rest, and return it as questions."""

JUDGE = """Someone else implemented this graph. You are in a throwaway copy of the repository, and
the implementation is everything that changed since the base commit, untracked files included. The
graph and issue files are not part of it. Do not fix anything: judge it.
answers: answer every question from the code, running it where you can. `why` gives the evidence, as
file:line or a command and its output. When unsure, give the answer that keeps `accepted` from being
reached.
extra: behaviour the change adds or alters that no question asks for. Tests and what a question
needs in order to work are not extra.
Return what the graph leaves open and the implementation had to guess as questions."""


def record(**properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TEXT = {"type": "string"}
TEXTS = {"type": "array", "items": TEXT}
ANSWER = record(yes={"type": "boolean"}, why=TEXT)


def claude(prompt, schema, *, edit=False, **inputs):
    """Ask a fresh Claude. Unless it may edit, it works in a throwaway copy of the repository."""
    for name, value in inputs.items():
        prompt += f"\n\n<{name}>\n{value}\n</{name}>"
    command = ["claude", "-p", "--permission-mode", "auto", "--output-format", "json"]
    command += ["--json-schema", json.dumps(schema)]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as copy:
        if not edit:
            shutil.copytree(".", copy, symlinks=True, dirs_exist_ok=True)
        done = subprocess.run(
            command,
            check=False,
            input=prompt,
            cwd="." if edit else copy,
            stdout=subprocess.PIPE,
            text=True,
        )
    reply = json.loads(done.stdout or "{}")
    if "structured_output" not in reply:
        sys.exit(f"Claude failed: {reply.get('result', done.returncode)}")
    return reply["structured_output"]


def compile_graph(graph):
    srg = sr.compile_srg_string(graph)
    if set(srg.outcomes) != {"accepted"}:
        raise ValueError("`accepted` must be the only outcome")
    return srg


def clarify(graph, questions):
    """Put each open question to the person, and add the ones they settle to the graph."""
    for question in questions:
        reply = ""
        while reply not in ("y", "n", "e"):
            reply = input(f"\nLeft open: {question}\n[y]es, [n]o, [e]ither: ")
        quoted = json.dumps(" ".join(question.split()), ensure_ascii=False)
        if reply == "e":
            graph += f"\n# Either is fine: {quoted}\n"
            continue
        name = next(name for n in count(1) if (name := f"clarified_{n}") not in graph)
        arrow, answer = ("=>", "yes") if reply == "y" else ("!=>", "no")
        step = f" {name} {arrow} accepted"
        graph = ARROW.sub(lambda match, step=step: match[1] + step if match[1] else match[0], graph)
        graph += f'\npredicate {name}: {quoted}\n  context: "The person answered {answer}."\n'
    return graph


def draft(issue):
    """Draft the graph, and redraft it until the person approves it."""
    graph = feedback = ""
    while True:
        graph = claude(DRAFT, record(graph=TEXT), issue=issue, previous=graph, feedback=feedback)[
            "graph"
        ]
        try:
            compile_graph(graph)
        except ValueError as error:
            print(f"Redrafting, the graph is not valid: {error}")
            feedback = f"The graph is not valid: {error}"
            continue
        review = claude(
            REVIEW + OPEN,
            record(missing=TEXTS, invented=TEXTS, questions=TEXTS),
            issue=issue,
            graph=graph,
        )
        graph = clarify(graph, review["questions"])
        print(f"\n{graph}")
        for kind in ("missing", "invented"):
            for item in review[kind]:
                print(f"{kind.upper()}: {item}")
        feedback = input("\nIs this the issue, one to one? [y] or what to change: ")
        if feedback.strip().lower() in ("y", "yes"):
            return graph


def judge(graph, base):
    """Answer every question about the code, and let the graph decide."""
    srg = compile_graph(graph)
    verdict = claude(
        JUDGE + OPEN,
        record(
            answers=record(**dict.fromkeys(srg.predicates, ANSWER)), extra=TEXTS, questions=TEXTS
        ),
        graph=graph,
        base=base,
    )
    answers = {
        name: sr.Answer(is_met=answer["yes"], reasoning=answer["why"])
        for name, answer in verdict["answers"].items()
    }
    execution = sr.apply_answers(sr.SRGExecution(srg=srg), answers)
    verdict["accepted"] = bool(sr.outcomes(execution))
    for name, answer in answers.items():
        print(f"  {'YES' if answer.is_met else 'NO '} {srg.predicates[name].question}")
        print(f"      {answer.reasoning}")
    for item in verdict["extra"]:
        print(f"  EXTRA {item}")
    return verdict


def run(path):
    file = path.with_suffix(".srg")
    if not file.exists():  # the file exists once a person has approved it
        file.write_text(draft(path.read_text()))
    graph, verdict = file.read_text(), None
    compile_graph(graph)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    for number in range(1, ROUNDS + 1):
        print(f"\nRound {number}: implementing")
        try:
            built = claude(
                BUILD + OPEN,
                record(questions=TEXTS),
                edit=True,
                graph=graph,
                verdict=json.dumps(verdict),
            )
        finally:
            file.write_text(graph)  # undo any edit the agent made to it, even if it failed
        graph = clarify(graph, built["questions"])
        file.write_text(graph)
        print(f"Round {number}: judging")
        verdict = judge(graph, base)
        graph = clarify(graph, verdict["questions"])
        file.write_text(graph)
        if verdict["accepted"] and not verdict["extra"] and not verdict["questions"]:
            return print(f"\nAccepted: the code does what {file} says, and nothing more.")
    sys.exit(f"\nNot accepted after {ROUNDS} rounds. Run it again to continue, or edit {file}.")


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file() or sys.argv[1].endswith(".srg"):
        sys.exit("usage: symbolic-acceptance ISSUE.md  (from the root of a git repository)")
    try:
        run(Path(sys.argv[1]))
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped. Run it again to continue.")


if __name__ == "__main__":
    main()
