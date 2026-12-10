## Summary

<!-- What does this change, and why? -->

Closes #<!-- issue number, if any -->

## Verification checklist

- [ ] Tests added or updated for the behavior this touches
- [ ] `ruff check .` passes
- [ ] `pytest` passes locally
- [ ] `mypy repo2graph/` passes (the whole package is checked with `strict = true`)
- [ ] Docs updated (`architecture.md`, `docs/`, or [the invariants](CONTRIBUTING.md#architecture--os-compatibility-invariants)) if this changes user-facing behavior
      or a non-obvious repo convention
- [ ] If this touches `query.py`, `chunks.py`, `graph.py`, or `parse.py`: read the relevant
      section of [the invariants](CONTRIBUTING.md#architecture--os-compatibility-invariants) — each has a documented footgun
