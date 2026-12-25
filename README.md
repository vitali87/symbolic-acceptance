# symbolic-acceptance

Turn an issue into Yes/No questions, approve them, and have Claude build exactly that. You review
the questions instead of the code.

It is inspired by [symbolic-reasoning](https://github.com/anteriorai/symbolic-reasoning), which does
this for policies. Here the input is a feature request, a bug or a requirement.

```mermaid
flowchart LR
  issue --> draft[Claude drafts the graph] --> you{You: is this the issue?}
  you -- no --> draft
  you -- yes --> build[Claude implements it] --> judge[A fresh Claude answers every question]
  judge -- not accepted --> build
  judge -- accepted --> done
```

1. **Draft.** Claude turns the issue into a graph of Yes/No questions. A second Claude lists what the
   graph misses, what it invents and what the issue leaves open.
2. **Approve.** You check that the graph and the issue say the same thing, or say what to change.
3. **Build and judge.** One Claude implements the graph. Another, in a throwaway copy of the
   repository, answers each question from the code, with evidence. The graph, not the model, decides
   whether those answers add up to acceptance. A wrong answer (under-inference) and any behaviour no
   question asks for (over-inference) both go back for another round, up to five.
4. **Clarify.** When something is ambiguous, Claude asks you a Yes/No question instead of guessing.
   Your answer joins the graph.

## The graph

For an issue saying *"The slug should never start or end with a dash. Also allow limiting the
length: `slugify(title, max_length=20)`."*, the approved graph is a YAML file next to it,
`issue.yaml`:

```yaml
issue: Slugs have no dash at either end, and their length can be limited
questions:
  no_end_dash:
    ask: Is every slug free of dashes at its start and end, even when cut?
    quote: The slug should never start or end with a dash.
  limits:
    ask: Does slugify(title, max_length=N) return at most N characters?
    quote: 'Also allow limiting the length: `slugify(title, max_length=20)`.'
  clarified_1:
    ask: Is a slug that is too long cut only between words?
    quote: The person answered yes.
accept:
  all:
  - no_end_dash
  - limits
  - clarified_1
```

`accept` combines the questions with `all`, `any` and `not`, nested as needed.

It is the only source of truth: neither the implementer nor the judge is given the issue. Edit it
whenever you like, and run again.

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
