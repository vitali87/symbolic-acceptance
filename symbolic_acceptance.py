"""Turn an issue into Yes/No questions a person approves, then have Claude build exactly that."""

import json
import shutil
import subprocess
import sys
import tempfile
from itertools import count
from pathlib import Path
from types import MappingProxyType

import yaml

ROUNDS = 5

OPEN = """
questions: Yes/No questions left open, whose answer changes what gets built. Only those the author
of the issue would want to decide, never one the graph already settles (under `either`, both answers
are fine), nor which path to take. `ask` is about the finished code, as the graph's own questions
are: "Is a long name cut between words?", not "Should it be?". Keep it short. `after` is the answer
that raises it, or `every path` if it matters whichever way is taken. Ask all of them now."""

DRAFT = """Turn this issue into Yes/No questions, as a decision graph in YAML. Do not implement it.
Map it one to one: every requirement in the issue is a question, and every question comes from the
issue. Each question asks one thing that can be checked on the finished code: the general rule, not
only the issue's example of it. If there is a previous graph, change only what the feedback asks
for. Read the repository if it helps. The format:

issue: What the issue asks for, in one sentence
questions:
  locks:
    ask: Is an account locked after 5 failed logins?
    quote: The exact words of the issue this comes from
    yes: can_unlock
    no: backs_off
  can_unlock:
    ask: Can the owner unlock the account?
    quote: ...
    yes: changes_sso
    no: reject
  backs_off:
    ask: Does the delay between failed logins grow?
    quote: ...
    yes: changes_sso
    no: reject
  changes_sso:
    ask: Does single sign-on behave differently?
    quote: ...
    yes: reject
    no: accept

It starts at the first question. `yes` and `no` each lead to another question, to `accept` or to
`reject`, and never back. No is an answer, not a failure: when the issue can be met in several ways,
each way is its own path to `accept`. Do not add ways the issue does not allow, such as one way half
done and then another. Quote any text that YAML would misread."""

REVIEW = """Is this graph a faithful, one-to-one representation of the issue? Do not implement it.
missing: what the issue asks for and a path to `accept` does not check, and ways to meet the issue
that the graph rejects.
invented: questions, branches or paths to `accept` that the issue does not support."""

BUILD = """Implement this approved graph in the repository: following the answers that are true of
the code, from the first question, must end in `accept`. Any path to `accept` will do. Choose the one
that fits the repository best, and implement exactly what its questions ask, not the other paths and
nothing more. Go by the graph alone: do not read the issue it came from, nor edit the graph file.
Test your work and do not commit. If there is a verdict on the previous round, stay on the path it
took and fix only what it found.
Never guess what the graph leaves open: build the rest, and return it as questions."""

JUDGE = """Someone else implemented this graph. You are in a throwaway copy of the repository, and
the implementation is everything that changed since the base commit, untracked files included. The
graph and issue files are not part of it. Go by the graph alone, without reading the issue. Do not
fix anything: judge it.
answers: answer every question from the code, running it where you can. `why` gives the evidence, as
file:line or a command and its output. When unsure, give the answer that leads to `reject`.
extra: behaviour the change adds or alters that no question asks for on the path your answers take
through the graph. Tests and what a question needs in order to work are not extra.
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
ANSWER = record(answer={"type": "string", "enum": ["yes", "no"]}, why=TEXT)


class Dumper(yaml.SafeDumper):
    """Writes `yes` and `no` as they are. They are read back as text too, by BaseLoader."""

    yaml_implicit_resolvers = MappingProxyType({})


def open_questions(graph):
    """The schema of open questions, each placed after an answer that can still lead to accept."""
    answers = [
        f"{name} {answer}"
        for name, question in graph["questions"].items()
        for answer in ("yes", "no")
        if question[answer] != "reject"
    ]
    after = {"type": "string", "enum": [*answers, "every path"]}
    return {"type": "array", "items": record(ask=TEXT, after=after)}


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


def paths(questions, name, steps=()):
    """Every path through the graph from here: the answers along it, and where it ends."""
    if name in ("accept", "reject"):
        yield steps, name
    elif name not in questions:
        raise ValueError(f"there is no question `{name}`")
    elif name in dict(steps):
        raise ValueError(f"`{name}` leads back to itself")
    else:
        for answer in ("yes", "no"):
            yield from paths(questions, questions[name][answer], (*steps, (name, answer)))


def load(text):
    """Read a graph, or raise ValueError saying what is wrong with it."""
    try:
        graph = yaml.load(text, Loader=yaml.BaseLoader)
        questions = graph["questions"]
        for name, question in questions.items():
            if not all(isinstance(question[key], str) for key in ("ask", "quote", "yes", "no")):
                raise TypeError(f"`ask`, `quote`, `yes` and `no` of `{name}` must be text")
            if question["yes"] == question["no"]:
                raise ValueError(f"the answer to `{name}` makes no difference")
        reached = {
            name for steps, _ in paths(questions, next(iter(questions))) for name, _ in steps
        }
    except (yaml.YAMLError, KeyError, TypeError, AttributeError, StopIteration) as error:
        raise ValueError(f"{type(error).__name__}: {error}") from error
    if unused := set(questions) - reached:
        raise ValueError(f"no path reaches {unused}")
    return graph


def dump(graph):
    return yaml.dump(graph, Dumper=Dumper, sort_keys=False, allow_unicode=True, width=100)


def show(graph):
    print(f"\n{dump(graph)}\nPaths to accept:")
    questions = graph["questions"]
    for steps, end in paths(questions, next(iter(questions))):
        if end == "accept":
            print("  " + ", ".join(f"{name} {answer.upper()}" for name, answer in steps))


def clarify(graph, asked):
    """Put each open question to the person, and add their answer to the graph."""
    questions = graph["questions"]
    for ask, after in [(each["ask"], each["after"]) for each in asked]:
        name, _, answer = after.partition(" ")
        when = f"If {name} is {answer.upper()}: " if name in questions else ""
        reply = ""
        while reply not in ("y", "n", "e"):
            reply = input(f"\nLeft open. {when}{ask}\n[y]es, [n]o, [e]ither: ")
        if reply == "e":
            graph.setdefault("either", []).append(when + ask)
            continue
        target = questions[name][answer] if name in questions else "accept"
        new = next(new for n in count(1) if (new := f"clarified_{n}") not in questions)
        for each in [questions[name]] if name in questions else questions.values():
            each.update({key: new for key in ("yes", "no") if each[key] == target})
        wanted, other = ("yes", "no") if reply == "y" else ("no", "yes")
        quote = f"The person answered {wanted}."
        questions[new] = {"ask": ask, "quote": quote, wanted: target, other: "reject"}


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
            record(missing=TEXTS, invented=TEXTS, questions=open_questions(graph)),
            issue=issue,
            graph=text,
        )
        show(graph)
        for kind in ("missing", "invented"):
            for item in review[kind]:
                print(f"{kind.upper()}: {item}")
        if review["questions"]:
            clarify(graph, review["questions"])
            text = dump(graph)
            show(graph)
        feedback = input("\nIs this the issue, one to one? [y] or what to change: ")
        if feedback.strip().lower() in ("y", "yes"):
            return text


def judge(graph, base):
    """Answer every question about the code, and follow the answers through the graph."""
    questions = graph["questions"]
    verdict = claude(
        JUDGE + OPEN,
        record(
            answers=record(**dict.fromkeys(questions, ANSWER)),
            extra=TEXTS,
            questions=open_questions(graph),
        ),
        graph=dump(graph),
        base=base,
    )
    name, verdict["path"] = next(iter(questions)), []
    while name in questions:
        answer, why = verdict["answers"][name]["answer"], verdict["answers"][name]["why"]
        print(f"  {answer.upper():3} {questions[name]['ask']}\n      {why}")
        verdict["path"].append(name)
        name = questions[name][answer]
    verdict["end"] = name
    print(f"  {name.upper()}")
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
                    record(questions=open_questions(graph)),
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
        good = verdict["end"] == "accept" and not verdict["extra"]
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
