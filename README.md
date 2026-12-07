# Chronos — Codebase Intelligence for Chrome

**Understand the past. Predict the future of your code.**

Chronos is a Chrome extension for inspecting public GitHub repository history and architecture. Local development uses a localhost API; a hosted release can be configured to use an HTTPS API.

## What works in this starter

- Chrome Extension Manifest V3 side panel.
- Detects the GitHub repository currently open in the active tab.
- Sends the public GitHub owner/repository identifier to the configured Chronos API.
- The backend resolves a public repository revision, queues analysis through Redis/RQ, and clones it into a temporary worker directory for bounded history, file-change, and dependency analysis.
- The side panel displays repository statistics, weekly/monthly activity, contributor shares, recent commits, directory activity, an interactive codebase map, and an Architecture dependency graph.
- The backend reports bounded file/directory churn and deterministic, evidence-based repository insights.
- Repository source code is never executed.
- The development extension talks to `http://127.0.0.1:8000`; production builds are configured with `CHRONOS_API_BASE` and grant host permission only to that API origin.

This is a working vertical slice, not the complete Chronos vision. Complexity metrics, knowledge graphs, AI questions, and risk modeling remain future milestones.

## Screenshots

Screenshots are not included yet. Add current Chrome Web Store screenshots before submission.

## Architecture

```text
GitHub repository page in Chrome
              |
              v
       Chronos side panel
       (Manifest V3)
              |
              | HTTPS (production) / HTTP (local development)
              v
        FastAPI API service
              |
              v
        Redis-backed RQ queue
              |
              v
       Isolated analysis worker
       (temporary Git clone)
              |
              v
       JSON analysis result
              |
              v
     Chronos side panel UI
```

The extension uses Chrome's Side Panel API and narrow permissions. The Side Panel API requires the `sidePanel` permission; programmatic opening is available in modern Chrome versions. The `activeTab` permission grants temporary access after you click the extension action. See the [Chrome Side Panel API documentation](https://developer.chrome.com/docs/extensions/reference/api/sidePanel) and [Tabs API permissions](https://developer.chrome.com/docs/extensions/reference/api/tabs).

## Requirements

- Google Chrome 114 or newer.
- Python 3.11 or newer.
- Git installed and available on PATH.
- Internet access to clone public GitHub repositories.
- For local async analysis: Docker (to run Redis), plus Python and Git.

## 1. Start the local API and worker (Windows PowerShell)

Open PowerShell in the extracted `chronos` folder and install the backend dependencies:

```powershell
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Run Redis in a separate terminal:

```powershell
docker run --rm --name chronos-redis -p 127.0.0.1:6379:6379 -v chronos-redis-data:/data redis:7-alpine redis-server --appendonly yes --appendfsync everysec --save 60 1000 --maxmemory 512mb --maxmemory-policy noeviction
```

In another backend terminal, activate the virtual environment and start the API:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
$env:ENVIRONMENT = "development"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

In a third backend terminal, start an analysis worker:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
$env:ENVIRONMENT = "development"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"
python -m app.worker
```

Verify the API at `http://127.0.0.1:8000/health`; it should return:

```json
{"status":"ok","service":"chronos-api"}
```

Keep Redis, the API, and at least one worker running while you use the extension.

## 2. Load the extension in Chrome

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Select **Load unpacked**.
4. Choose the `extension` folder inside the extracted Chronos project.
5. Pin Chronos to the toolbar if desired.

## 3. Analyze a repository

1. Open a public GitHub repository, for example `https://github.com/octocat/Hello-World`.
2. Click the Chronos toolbar icon.
3. The side panel detects the repository and automatically loads its activity.
4. Use **Refresh repository data** in the header to retry or update the analysis.
5. Review Overview, Evolution, Intelligence, and Architecture; switch weekly/monthly activity where available.

## Repository timeline API

The synchronous repository and timeline endpoints remain available in development for compatibility. Production disables synchronous analysis; clients should use the revision-keyed job API described below. The timeline endpoint remains available in development for clients that only need commit activity:

```http
GET /api/v1/repositories/octocat/Hello-World/timeline
```

Example response excerpt (values are illustrative):

```json
{
  "owner": "octocat",
  "repository": "Hello-World",
  "total_commits": 5,
  "first_commit_at": "2012-01-26T19:06:13Z",
  "latest_commit_at": "2019-08-19T13:15:54Z",
  "weekly_activity": [
    { "period_start": "2012-01-23", "commit_count": 1 },
    { "period_start": "2012-01-30", "commit_count": 0 }
  ],
  "monthly_activity": [
    { "period_start": "2012-01-01", "commit_count": 1 }
  ],
  "contributor_activity": [
    {
      "name": "Example contributor",
      "commit_count": 3,
      "first_commit_at": "2012-01-26T19:06:13Z",
      "latest_commit_at": "2019-08-19T13:15:54Z",
      "contribution_percentage": 60.0
    }
  ],
  "commit_history": [
    {
      "sha": "abc123def456",
      "message": "Example commit",
      "author": "Example contributor",
      "committed_at": "2019-08-19T13:15:54Z",
      "files_changed": 1
    }
  ]
}
```

The extension uses asynchronous analysis jobs (`POST /api/v1/analysis-jobs`, then poll `GET /api/v1/analysis-jobs/{job_id}` and retrieve `GET /api/v1/analysis-jobs/{job_id}/results`). Jobs are cached by repository revision and analyzer version. Job/result and cache TTLs are configurable. Synchronous legacy analysis routes remain for local development; production disables them.

Activity periods use UTC dates and include zero-commit weeks/months between the first and latest commit. The timeline clone is limited to 100,000 commits and the response includes at most the latest 50 commit records; larger histories return HTTP 413 rather than silently presenting partial analytics. Contributor emails are used only for grouping and are never returned.

## Repository intelligence API

The side panel uses one intelligence request for Overview, Evolution, and Intelligence. Its nested `timeline` preserves the activity data shape while also returning file/directory statistics and the bounded repository tree:

```http
GET /api/v1/repositories/octocat/Hello-World/intelligence
```

Example response excerpt (values are illustrative):

```json
{
  "owner": "octocat",
  "repository": "Hello-World",
  "analysis": {
    "commits_analyzed": 250,
    "files_analyzed": 74,
    "directories_analyzed": 12,
    "is_truncated": false,
    "limitations": [
      "Commit and file statistics cover the analyzed history only; generated/vendor paths are excluded."
    ]
  },
  "summary": {
    "total_additions": 15200,
    "total_deletions": 6300,
    "total_churn": 21500,
    "modified_files": 74,
    "active_directories": 12
  },
  "directories": [
    {
      "directory_path": "src",
      "commits": 91,
      "files_modified": 24,
      "additions": 6200,
      "deletions": 1800,
      "churn": 8000,
      "last_modified": "2024-01-08T12:00:00Z"
    }
  ],
  "repository_tree": [
    {
      "id": "dir:.",
      "name": "Repository root",
      "path": ".",
      "type": "directory",
      "parent_id": null,
      "children_count": 4,
      "commits": 91,
      "files_modified": 74,
      "additions": 15200,
      "deletions": 6300,
      "churn": 21500,
      "last_modified": "2024-01-08T12:00:00Z",
      "statistics_available": true
    }
  ],
  "insights": [
    {
      "id": "activity-trend",
      "category": "ACTIVITY TREND",
      "title": "Recent commit activity compared with the prior period",
      "description": "Commit count increased by 17% across the latest 12 weeks versus the previous 12 weeks.",
      "priority": "info",
      "evidence": {
        "latest_12_weeks": 42,
        "previous_12_weeks": 36,
        "change_percent": 16.67
      },
      "related_path": null,
      "confidence": "high"
    }
  ],
  "timeline": {
    "total_commits": 250,
    "contributor_count": 8,
    "tracked_file_count": 102,
    "branch_count": 3,
    "first_commit_at": "2021-04-02T12:00:00Z",
    "latest_commit_at": "2024-01-08T12:00:00Z",
    "weekly_activity": [],
    "monthly_activity": [],
    "contributor_activity": [],
    "commit_history": []
  }
}
```

Intelligence scans at most 5,000 commits by default (hard limit 10,000), 20,000 changed files (hard limit 50,000), and 100,000 file-change entries. It returns at most 2,500 tree nodes, 10 entries per ranked list, and 50 recent commits; weekly/monthly activity is capped to the latest 520 weeks and 240 months. Limits and omitted binary line statistics are reported explicitly. Generated/vendor paths such as `node_modules`, `vendor`, build outputs, and virtual environments are excluded from churn/tree analysis. Binary file churn is returned as unavailable, not zero. Merge commits are compared with their first parent; rename detection is disabled, so a rename is represented by the old path's deletion and new path's addition.

The map uses the tracked tree at `HEAD` with activity aggregated from the analyzed history. Its directory colors compare activity within the returned tree.

## Code dependency graph API

The Architecture view's asynchronous job returns both the dependency graph and the existing intelligence payload. Both analyses share a single temporary clone. The legacy synchronous endpoint remains available only outside production:

```http
GET /api/v1/repositories/psf/requests/dependencies
```

Response excerpt (values illustrative):

```json
{
  "owner": "psf",
  "repository": "requests",
  "coverage": {
    "supported_languages": ["Python", "JavaScript", "TypeScript"],
    "unsupported_languages": [{"language": "Rust", "files_discovered": 1}],
    "languages": [
      {"language": "Python", "files_discovered": 37, "files_parsed": 37, "syntax_errors": 0}
    ]
  },
  "nodes": [
    {
      "id": "file:src/requests/api.py",
      "path": "src/requests/api.py",
      "name": "api.py",
      "folder": "src/requests",
      "language": "Python",
      "fan_in": 2,
      "fan_out": 4,
      "in_cycle": false,
      "cycle_id": null,
      "component_id": "component:abc123",
      "dependency_impact": 5
    }
  ],
  "edges": [
    {
      "id": "file:src/requests/api.py->file:src/requests/models.py",
      "source_id": "file:src/requests/api.py",
      "target_id": "file:src/requests/models.py",
      "import_count": 1,
      "imports": [{"specifier": "requests.models", "line": 8}]
    }
  ],
  "metrics": {
    "node_count": 37,
    "edge_count": 100,
    "import_count": 100,
    "orphan_file_count": 2,
    "connected_component_count": 4,
    "component_sizes": [30, 4, 2, 1],
    "circular_component_count": 1,
    "circular_file_count": 3
  },
  "analysis": {
    "is_truncated": false,
    "truncation_reasons": [],
    "limitations": ["Only tracked Python, JavaScript, and TypeScript source files are parsed."]
  },
  "warnings": [],
  "intelligence": {"owner": "psf", "repository": "requests"}
}
```

Python imports are parsed with the standard-library AST. JavaScript, TypeScript, and TSX are parsed with tree-sitter grammars. An edge is directed `source -> target` when the source has a statically recognized import resolving to that tracked source file. `edge_count` counts unique file-to-file links; `import_count` sums resolved import references. Fan-in and fan-out count unique neighboring files. Orphan counts include only successfully parsed files with no resolved incoming or outgoing edges. Import evidence includes specifiers and source lines, with at most 100 records retained per edge.

Relative Python and JavaScript/TypeScript imports, Python absolute modules found in tracked paths, and JavaScript/TypeScript `baseUrl` and `paths` from the root `tsconfig.json` (preferred) or `jsconfig.json` are considered. Python standard-library names, Node built-ins, and unmatched external imports are excluded from graph edges. Unresolved records are emitted for relative imports, configured JS/TS aliases, and Python absolute names under a tracked project module; unmatched Python bare names are treated as external because source alone cannot distinguish them from missing third-party packages.

Analysis is bounded to 100,000 tracked entries, 1,500 supported source files, 512 KiB per source file, 24 MiB of source contents, 12,000 unique edges, 100 evidence records per edge, and 2,000 unresolved import records. The API reports truncation reasons and parser/config warnings. The UI renders at most 300 nodes and 1,800 edges simultaneously; search and filters can narrow large graphs. D3 is bundled locally with the extension, so the visualization does not fetch runtime code from a CDN. No repository code is executed.

## Permissions and privacy

- `sidePanel`: displays Chronos beside the page.
- `activeTab`: reads the active page after the user invokes the extension.
- `storage`: remembers the last analyzed repository and timestamp.
- `clipboardWrite`: copies the detected repository URL when selected from the options menu.
- Development host permission for `http://127.0.0.1:8000/*`; production builds use an exact host permission for the configured HTTPS API.

The extension does not request access to all websites. It reads the active tab URL only after you click the Chronos toolbar action and sends only the repository identifier. The backend supports public GitHub repositories only. A worker temporarily clones source for analysis; it is not executed. Hosted analysis results and job data are cached in Redis until their configured TTLs. The anonymous API uses random job IDs as bearer references; anyone who obtains one can read the related public-repository analysis. See [the privacy policy](docs/privacy-policy.md), [deployment guide](docs/deployment.md), and [security overview](docs/security.md). Do not expose the development API directly to the public internet.

## Build and deploy

See the [deployment guide](docs/deployment.md) for the Docker Compose API/worker/Redis/Caddy setup and the [free Render/Upstash staging guide](docs/free-deployment.md) for the one-service hobby topology and its limitations. The Render Blueprint is at [render.yaml](render.yaml). See the [security overview](docs/security.md) and [Chrome Web Store release guide](docs/chrome-web-store-release.md) for security boundaries, permission justifications, privacy disclosures, and owner-supplied publication requirements. Production extension builds require `CHRONOS_ENVIRONMENT=production` and an HTTPS `CHRONOS_API_BASE`; the generated `extension/dist` directory contains the package with an exact API host permission.

## Run backend and extension tests

From `backend` with the virtual environment active:

```powershell
python -m pytest -q
```

From `extension`:

```powershell
npm test
```

## Current limitations

- Public GitHub repositories only.
- A Chronos API and at least one worker must be running; no hosted service is provided by this repository.
- Job/result metadata and revision-keyed analysis results are cached in Redis for configured TTLs. Production must use a managed TLS Redis service; local/self-hosted Compose has a persistent Redis profile for development/staging.
- `MAX_REPOSITORY_SIZE_MB` limits downloaded Git pack data, not total or aggregate temporary disk use. Monitor worker storage and apply a host/platform disk quota if a hard bound is required.
- No private repository OAuth/PAT flow yet.
- Dependency analysis currently supports Python, JavaScript, TypeScript, and TSX. Other source languages are identified when recognized but are not parsed. Dynamic imports, computed module paths, Python package-attribute versus submodule ambiguity (`from package import name`), shadowed CommonJS `require`, `package.json` export maps, and inherited/non-root JS/TS configuration are limitations.
- Dependency graph analysis and the existing intelligence summary share one clone per Architecture job. A worker verifies that the clone's HEAD matches the revision used to key the cache.
- The legacy timeline endpoint rejects histories over 100,000 commits. Intelligence scans at most 5,000 commits by default and has explicit file/tree/result limits. Revision lookup has a 20-second timeout; cloning is capped at 180 seconds (or the configured analysis timeout, if lower), and the RQ job has a configurable overall timeout.

## Manually verify repository intelligence in Chrome

1. Start the backend and load/reload the unpacked extension using the steps above.
2. Open a public repository with multiple commits and click Chronos. Confirm repository activity loads automatically.
3. Confirm summary cards, weekly bars, contributor ranking, recent commits, directory activity, and evidence-based insights appear. Switch weekly/monthly periods from the charts and heatmap.
4. Open **Architecture**. Confirm source nodes and directed import edges appear, with folder colors and circular dependencies highlighted where present.
5. Search for a tracked filename; filter by folder and language; select nodes and verify the details show fan-in, fan-out, dependency impact, imports, and dependents.
6. Use **Reset layout**, zoom with the mouse wheel/trackpad, and pan by dragging the graph background. Change repositories and confirm the prior graph disappears while loading.
7. Test a repository without supported source files and one with a parser/size warning; confirm the empty/partial state is explicit.
8. Repeat at approximately 420px and below 370px side-panel width. Enable the operating system's reduced-motion preference and confirm the graph settles without continuous animation.
4. In **Intelligence**, expand/collapse directories, select a file and directory, verify the detail panel, and test **Expand all**, **Collapse all**, **Reset view**, and **Show more nodes**.
5. Open another repository and click the Chronos toolbar icon again. Confirm previous tree/heatmap details clear and the new repository is analyzed.
6. Test an empty repository and a nonexistent public repository. Confirm the UI shows an empty state or a safe API error without stale repository content.
7. Resize the side panel to about 420px and below 370px. Enable the operating system's reduced-motion preference and confirm tree transitions are suppressed.

## Roadmap

1. **Extension foundation** — side panel, active repository detection, local backend connection. *(Complete)*
2. **Git intelligence** — commit search, contributor activity, branch and file history.
2.1. **Repository evolution timeline** — UTC weekly/monthly activity, contributor shares, and bounded chronological history. *(Implemented)*
2.2. **Repository architecture mapping** — bounded tree, directory/file churn, activity heatmap, deterministic insights, and dependency graph. *(Implemented)*
3. **Code intelligence** — language detection, AST parsing, complexity and import extraction.
4. **Advanced evolution analytics** — churn trends and explainable hotspot metrics.
5. **Architecture explorer** — interactive module and dependency graph. *(Implemented)*
6. **Knowledge graph** — relationships between contributors, commits, files and symbols.
7. **AI repository historian** — evidence-grounded natural-language questions.
8. **Risk modeling** — transparent, evaluated change-risk estimates.
9. **Personalization and reliability** — local cache, saved repositories, private repository support, settings, tests and packaging.

## Engineering principles

- Local-development default: the extension uses localhost unless explicitly built for a hosted HTTPS API.
- Least privilege: ask Chrome for only the permissions the extension needs.
- Evidence before AI: insights should link to commits, files or measurable metrics.
- Baselines before prediction: do not claim predictive accuracy without evaluation.
- Safe by default: never execute code from analyzed repositories.
