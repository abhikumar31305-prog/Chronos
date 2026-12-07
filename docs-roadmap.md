# Chronos extension roadmap

## Milestone 1 — Chrome side panel and local API
- Manifest V3 extension loads unpacked in Chrome.
- Side panel opens from toolbar action.
- Active GitHub repository is detected.
- Local FastAPI service can be reached only through loopback.
- Public repository summary is displayed.

## Milestone 2 — Git history explorer
- Search and filter commits.
- Explore contributors and changed-file history.
- Compare two revisions.
- Cache analysis results locally.

## Milestone 3 — Source-code intelligence
- Language detection.
- Python AST analysis first.
- Functions, classes, imports and complexity metrics.
- Explicit unsupported-language behavior.

## Milestone 4 — Evolution analytics
- File churn over time.
- Complexity changes by revision.
- Transparent hotspot scores.
- Historical trends with caveats.

## Milestone 5 — Architecture explorer
- Module and dependency graph.
- Click a node to inspect evidence.
- Identify dependency cycles and coupling candidates.

## Milestone 6 — AI repository historian
- Ground answers in retrieved source, commits and file paths.
- Show evidence links for every factual claim.
- Refuse when repository evidence is insufficient.

## Milestone 7 — Risk modeling
- Define measurable targets.
- Compare simple heuristics against a baseline model.
- Use time-based evaluation to avoid leakage.
- Label predictions as estimates, not guarantees.

## Milestone 8 — Personal developer workflow
- Saved repositories and recent analyses.
- Optional private-repository access with an explicit authentication flow.
- Keyboard shortcut and user settings.
- Exportable reports.

## Milestone 9 — Reliability and distribution
- Automated extension and API tests.
- Error reporting and structured logs.
- Local data cleanup controls.
- Optional Chrome Web Store packaging after personal use is stable.
