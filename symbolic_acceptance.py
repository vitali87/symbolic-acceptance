"""Turn an issue into Yes/No questions a person approves, then have Claude build exactly that."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from itertools import count
from pathlib import Path

import yaml

ROUNDS = 5

OPEN = """
questions: Yes/No questions left open, whose answer changes what gets built. Only real ambiguities,
never one the graph already settles (under `either`, both answers are fine). Ask each of the finished code, as the graph's own questions
are: "Is a long name cut between words?", not "Should it be?". Keep them short, and ask
all of them now, edge cases included."""

DRAFT = """Turn this issue into Yes/No questions, as a graph in YAML. Do not implement it.
Map it one to one: every requirement in the issue is a question, and every question comes from the
issue. Each question asks one thing that can be checked on the finished code: the general rule, not
only the issue's example of it, and worded so that Yes is the answer the issue wants. If there is a
previous graph, change only what the feedback asks for. Read the repository if it helps. The format:

issue: What the issue asks for, in one sentence
questions:
  locks:
    ask: Is an account locked after 5 failed logins?
    quote: The exact words of the issue this comes from
  backs_off:
    ask: Does the delay between failed logins grow?
    quote: ...
  keeps_sso:
    ask: Does single sign-on behave as it did before?
    quote: ...
accept:
  all:
    - any: [locks, backs_off]
    - keeps_sso

`accept` says which answers mean the issue is implemented, using every question in `all`, `any` and
`not`. Quote any text that YAML would misread."""

REVIEW = """Is this graph a faithful, one-to-one representation of the issue? Do not implement it.
missing: what the issue asks for and no question covers.
invented: questions, or logic between them, that the issue does not support."""

BUILD = """Implement this approved graph in the repository, so that `accept` holds. Implement
exactly what the questions ask and nothing more. Test it, do not commit, and do not edit the graph
file. If there is a verdict on the previous round, fix what it found.
Never guess what the graph leaves open: build the rest, and return it as questions."""

JUDGE = """Someone else implemented this graph. You are in a throwaway copy of the repository, and
the implementation is everything that changed since the base commit, untracked files included. The
graph and issue files are not part of it. Do not fix anything: judge it.
answers: answer every question from the code, running it where you can. `why` gives the evidence, as
file:line or a command and its output. When unsure, give the answer that keeps `accept` from holding.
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


def holds(node, answers):
    """Whether an `accept` expression holds, given the answer to each question."""
    match node:
        case str() if node in answers:
            return answers[node]
        case {"all": [_, *_] as nodes} if len(node) == 1:
            return False not in [holds(each, answers) for each in nodes]  # checks every node
        case {"any": [_, *_] as nodes} if len(node) == 1:
            return True in [holds(each, answers) for each in nodes]
        case {"not": inner} if len(node) == 1:
            return not holds(inner, answers)
    raise ValueError(f"not a question, `all`, `any` or `not`: {node}")


def load(text):
    """Read a graph, or raise ValueError saying what is wrong with it."""
    try:
        graph = yaml.safe_load(text)
        for name, question in graph["questions"].items():
            if not (isinstance(question["ask"], str) and isinstance(question["quote"], str)):
                raise TypeError(f"`{name}` needs an `ask` and a `quote`, both text")
        holds(graph["accept"], dict.fromkeys(graph["questions"], True))
    except (yaml.YAMLError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{type(error).__name__}: {error}") from error
    unused = set(graph["questions"]) - set(re.findall(r"\w+", json.dumps(graph["accept"])))
    if unused:
        raise ValueError(f"`accept` does not use {unused}")
    return graph


def dump(graph):
    return yaml.safe_dump(graph, sort_keys=False, allow_unicode=True, width=100)


def clarify(graph, questions):
    """Put each open question to the person, and add their answer to the graph."""
    for question in questions:
        reply = ""
        while reply not in ("y", "n", "e"):
            reply = input(f"\nLeft open: {question}\n[y]es, [n]o, [e]ither: ")
        if reply == "e":
            graph.setdefault("either", []).append(question)
            continue
        name = next(name for n in count(1) if (name := f"clarified_{n}") not in graph["questions"])
        answer = "yes" if reply == "y" else "no"
        graph["questions"][name] = {"ask": question, "quote": f"The person answered {answer}."}
        if list(graph["accept"]) != ["all"]:
            graph["accept"] = {"all": [graph["accept"]]}
        graph["accept"]["all"].append(name if reply == "y" else {"not": name})


def draft(issue):
    """Draft the graph, and redraft it until the person approves it."""
    text = feedback = ""
    while True:
        text = claude(DRAFT, record(graph=TEXT), issue=issue, previous=text, feedback=feedback)[
            "graph"
        ]
        try:
            graph = load(text)
        except ValueError as error:
            feedback = f"The graph is not valid: {error}"
            print(f"Redrafting. {feedback}")
            continue
        review = claude(
            REVIEW + OPEN,
            record(missing=TEXTS, invented=TEXTS, questions=TEXTS),
            issue=issue,
            graph=text,
        )
        print(f"\n{text}")
        for kind in ("missing", "invented"):
            for item in review[kind]:
                print(f"{kind.upper()}: {item}")
        if review["questions"]:
            clarify(graph, review["questions"])
            text = dump(graph)
            print(f"\n{text}")
        feedback = input("\nIs this the issue, one to one? [y] or what to change: ")
        if feedback.strip().lower() in ("y", "yes"):
            return text


def judge(graph, base):
    """Answer every question about the code, and let the graph decide."""
    questions = graph["questions"]
    verdict = claude(
        JUDGE + OPEN,
        record(answers=record(**dict.fromkeys(questions, ANSWER)), extra=TEXTS, questions=TEXTS),
        graph=dump(graph),
        base=base,
    )
    answers = verdict["answers"]
    verdict["accepted"] = holds(graph["accept"], {name: answers[name]["yes"] for name in questions})
    for name, question in questions.items():
        print(f"  {'YES' if answers[name]['yes'] else 'NO '} {question['ask']}")
        print(f"      {answers[name]['why']}")
    for item in verdict["extra"]:
        print(f"  EXTRA {item}")
    return verdict


def run(path):
    file = path.with_suffix(".yaml")
    status = subprocess.check_output(["git", "status", "--porcelain"], text=True).splitlines()
    changed = [line for line in status if Path(line[3:]).name not in (path.name, file.name)]
    if changed:
        print("Not committed:", *changed, sep="\n")
        print("Claude will treat this as part of its change, and may rewrite or DELETE it.")
        if input("Go on? [y] or anything else to stop: ").strip().lower() not in ("y", "yes"):
            sys.exit("Stopped. Commit or stash your work, and run it again.")
    if not file.exists():  # the file exists once a person has approved it
        file.write_text(draft(path.read_text()))
    graph, verdict, good = load(file.read_text()), None, False
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    for number in range(1, ROUNDS + 1):
        if not good:  # otherwise only the person's new answers are left to check
            print(f"\nRound {number}: implementing")
            try:
                built = claude(
                    BUILD + OPEN,
                    record(questions=TEXTS),
                    edit=True,
                    graph=dump(graph),
                    verdict=json.dumps(verdict),
                )
            finally:
                file.write_text(dump(graph))  # undo any edit the agent made, even if it failed
            clarify(graph, built["questions"])
            file.write_text(dump(graph))
        print(f"\nRound {number}: judging")
        verdict = judge(graph, base)
        good = verdict["accepted"] and not verdict["extra"]
        judged = len(graph["questions"])
        clarify(graph, verdict["questions"])
        file.write_text(dump(graph))
        if good and len(graph["questions"]) == judged:
            for question in graph.get("either", []):
                print(f"  EITHER {question}")
            return print(f"\nAccepted: the code does what {file} says, and nothing more.")
    sys.exit(f"\nNot accepted after {ROUNDS} rounds. Run it again to continue, or edit {file}.")


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file() or sys.argv[1].endswith(".yaml"):
        sys.exit("usage: symbolic-acceptance ISSUE.md  (from the root of a git repository)")
    try:
        run(Path(sys.argv[1]))
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped. Run it again to continue.")


if __name__ == "__main__":
    main()
