# SignalDART harness

The canonical collection-to-analysis schema is `signaldart.schemas`. Construct
only those assignment-frozen Pydantic v2 models for D1–D4; nested containers
are not deeply immutable. Do not pass raw OpenDART `rcept_no` keys through the
handoff. See
[the data dictionary](references/data-dictionary.md) and its valid JSON
fixture for field names, serialisation rules, history, and provenance.

Run the contract tests with `python -m pytest`.
