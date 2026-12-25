# symbolic-acceptance

Turn an issue into Yes/No questions, approve them, and have Claude build exactly that. You review
the questions instead of the code.

It is inspired by [symbolic-reasoning](https://github.com/anteriorai/symbolic-reasoning), which does
this for policies. Here the input is a feature request, a bug or a requirement.

```mermaid
flowchart LR
  issue --> draft[Claude drafts the graph] --> you{You: is this the issue?}
  you -- no --> draft
  you -- yes --> build[Claude implements one path] --> judge[A fresh Claude answers the questions]
  judge -- reject --> build
  judge -- accept --> done
```

1. **Draft.** Claude turns the issue into a graph of Yes/No questions. A second Claude lists what the
   graph misses, what it invents and what the issue leaves open.
2. **Approve.** You check that the graph and the issue say the same thing, or say what to change.
3. **Build and judge.** One Claude implements the graph, by whichever accepting path fits best.
   Another, in a throwaway copy of the repository, answers the questions from the code, with
   evidence. Following those answers through the graph, not the model's opinion, decides where the
   code ends up. Ending in `reject` (under-inference) and any behaviour no question on that path asks
   for (over-inference) both go back for another round, up to five.
4. **Clarify.** When something is ambiguous, Claude asks you a Yes/No question instead of guessing.
   Your answer joins the graph, on the branch it belongs to.

## The graph

Every question says where Yes leads and where No leads: to another question, to `accept` or to
`reject`. So No is an answer, not a failure, and an issue can have several paths to `accept`. For an
issue saying *"Slow down brute-force logins: either lock the account after 5 failures, with a way for
the owner to unlock it, or make each retry wait longer. Single sign-on must not change."*, the
approved graph is a YAML file next to it, `issue.yaml`:

```yaml
issue: Slow down brute-force logins without changing single sign-on
questions:
  locks:
    ask: Is an account locked after 5 failed logins?
    quote: either lock the account after 5 failures
    yes: can_unlock
    no: backs_off
  can_unlock:
    ask: Can the owner unlock the account?
    quote: with a way for the owner to unlock it
    yes: changes_sso
    no: reject
  backs_off:
    ask: Does each retry wait longer than the one before?
    quote: or make each retry wait longer
    yes: changes_sso
    no: reject
  changes_sso:
    ask: Does single sign-on behave differently?
    quote: Single sign-on must not change.
    yes: reject
    no: accept
```

It starts at the first question. The tool also lists the ways through, for you to check:

```text
Paths to accept:
  locks YES, can_unlock YES, changes_sso NO
  locks NO, backs_off YES, changes_sso NO
```

It is the only source of truth: the implementer and the judge are told to go by it alone, not by the
issue. Edit it whenever you like, and run again.

## Use it

You need Python 3.11+, git and a signed-in [Claude Code](https://code.claude.com/docs).

```sh
uv tool install git+https://github.com/vitali87/symbolic-acceptance

cd your-repository          # commit your own work first: Claude may undo what is not committed
symbolic-acceptance issue.md
```

The change is left uncommitted in your checkout. Claude runs in `auto` permission mode, so use a
repository you trust it with. The judge is a model too: acceptance is strong evidence, not proof.

## Develop

All of it is in [`symbolic_acceptance.py`](symbolic_acceptance.py). Run the tests with
`uv run python -m unittest`.
