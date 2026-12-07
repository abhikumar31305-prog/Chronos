const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const extensionPath = path.join(__dirname, "..");
const source = fs.readFileSync(path.join(extensionPath, "sidepanel.js"), "utf8");
const html = fs.readFileSync(path.join(extensionPath, "sidepanel.html"), "utf8");
const css = fs.readFileSync(path.join(extensionPath, "sidepanel.css"), "utf8");
const manifest = JSON.parse(fs.readFileSync(path.join(extensionPath, "manifest.json"), "utf8"));

class FakeElement {
  constructor(id = "") {
    this.id = id;
    this.children = [];
    this.attributes = new Map();
    this.listeners = new Map();
    this.dataset = {};
    this.className = "";
    this.textContent = "";
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    this.title = "";
    this.href = "";
    this.style = {};
    this.tabIndex = 0;
    this.classList = {
      add: (name) => {
        const classes = this._classes();
        classes.add(name);
        this.className = [...classes].join(" ");
      },
      remove: (name) => {
        const classes = this._classes();
        classes.delete(name);
        this.className = [...classes].join(" ");
      },
      contains: (name) => this._classes().has(name),
      toggle: (name, force) => {
        const classes = this._classes();
        const shouldAdd = force ?? !classes.has(name);
        if (shouldAdd) classes.add(name);
        else classes.delete(name);
        this.className = [...classes].join(" ");
        return shouldAdd;
      }
    };
  }

  _classes() {
    return new Set(this.className.split(/\s+/).filter(Boolean));
  }

  append(...children) {
    this.children.push(...children);
  }

  get childNodes() {
    return this.children;
  }

  replaceChildren(...children) {
    this.children = [...children];
  }

  addEventListener(name, callback) {
    this.listeners.set(name, callback);
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === "class") this.className = String(value);
    if (name.startsWith("data-")) {
      const key = name.slice(5).replace(/-([a-z])/g, (_match, letter) => letter.toUpperCase());
      this.dataset[key] = String(value);
    }
  }

  getAttribute(name) {
    return this.attributes.get(name);
  }

  click(event = {}) {
    return this.listeners.get("click")?.(event);
  }

  keydown(key) {
    let prevented = false;
    this.listeners.get("keydown")?.({
      key,
      preventDefault: () => { prevented = true; }
    });
    return prevented;
  }

  focus() {
    this.focused = true;
  }

  getBoundingClientRect() {
    return this.bounds || { width: 0, height: 0 };
  }
}

function isoDate(date) {
  return date.toISOString().slice(0, 10);
}

function weeklyPeriods(count, getCount = () => 1) {
  const first = Date.UTC(2023, 0, 2);
  return Array.from({ length: count }, (_, index) => ({
    period_start: isoDate(new Date(first + index * 7 * 24 * 60 * 60 * 1000)),
    commit_count: getCount(index)
  }));
}

function monthlyPeriods(count, getCount = () => 1) {
  return Array.from({ length: count }, (_, index) => {
    const date = new Date(Date.UTC(2022, 0 + index, 1));
    return { period_start: isoDate(date), commit_count: getCount(index) };
  });
}

function timelineResponse({ owner = "octocat", repository = "Hello-World", commits = 20 } = {}) {
  const contributors = commits
    ? [
        { name: "Ada Lovelace", commit_count: 7, contribution_percentage: 35, first_commit_at: "2023-01-02T12:00:00Z", latest_commit_at: "2024-01-01T12:00:00Z" },
        { name: "Grace Hopper", commit_count: 6, contribution_percentage: 30, first_commit_at: "2023-02-02T12:00:00Z", latest_commit_at: "2024-01-03T12:00:00Z" },
        { name: "Linus Torvalds", commit_count: 4, contribution_percentage: 20, first_commit_at: "2023-03-02T12:00:00Z", latest_commit_at: "2024-01-05T12:00:00Z" },
        { name: "Email <ada@example.com>", commit_count: 3, contribution_percentage: 15, first_commit_at: "2023-04-02T12:00:00Z", latest_commit_at: "2024-01-08T12:00:00Z" }
      ]
    : [];
  const timeline = {
    repository_url: `https://github.com/${owner}/${repository}`,
    owner,
    repository,
    default_branch: "main",
    total_commits: commits,
    contributor_count: contributors.length,
    tracked_file_count: 8,
    branch_count: 3,
    analyzed_at: "2024-01-09T00:00:00Z",
    first_commit_at: commits ? "2023-01-02T12:00:00Z" : null,
    latest_commit_at: commits ? "2024-01-08T12:00:00Z" : null,
    weekly_activity: commits ? weeklyPeriods(24, (index) => index < 12 ? 2 : index === 23 ? 2 : 0) : [],
    monthly_activity: commits ? monthlyPeriods(24, (index) => index < 12 ? 2 : index === 23 ? 2 : 0) : [],
    contributor_activity: contributors,
    commit_history: commits
      ? [
          { sha: "oldcommit001", message: "Initial commit", author: "Ada Lovelace", committed_at: "2023-01-02T12:00:00Z", files_changed: 1 },
          { sha: "newcommit002", message: "Add activity dashboard", author: "Grace Hopper", committed_at: "2024-01-08T12:00:00Z", files_changed: 3 }
        ]
      : []
  };
  const intelligence = {
    owner,
    repository,
    analyzed_at: "2024-01-09T00:00:00Z",
    analysis: {
      commits_analyzed: commits,
      files_analyzed: commits ? 4 : 0,
      directories_analyzed: commits ? 2 : 0,
      is_truncated: false,
      limitations: []
    },
    summary: {
      total_additions: 30,
      total_deletions: 4,
      total_churn: 34,
      modified_files: 4,
      active_directories: 2
    },
    directories: commits
      ? [
          { directory_path: "src", commits: 12, files_modified: 3, additions: 20, deletions: 3, churn: 23, last_modified: "2024-01-08T12:00:00Z" },
          { directory_path: "tests", commits: 5, files_modified: 1, additions: 10, deletions: 1, churn: 11, last_modified: "2024-01-05T12:00:00Z" }
        ]
      : [],
    directories_by_churn: [],
    files_by_frequency: [],
    files_by_churn: [],
    files_by_deletions: [],
    contributors: [],
    repository_tree: commits
      ? [
          { id: "dir:.", name: "Repository root", path: ".", type: "directory", parent_id: null, children_count: 2, commits: 12, files_modified: 4, additions: 30, deletions: 4, churn: 34, last_modified: "2024-01-08T12:00:00Z", statistics_available: true },
          { id: "dir:src", name: "src", path: "src", type: "directory", parent_id: "dir:.", children_count: 1, commits: 12, files_modified: 3, additions: 20, deletions: 3, churn: 23, last_modified: "2024-01-08T12:00:00Z", statistics_available: true },
          { id: "file:src/main.js", name: "main.js", path: "src/main.js", type: "file", parent_id: "dir:src", children_count: 0, commits: 9, files_modified: 1, additions: 16, deletions: 2, churn: 18, last_modified: "2024-01-08T12:00:00Z", statistics_available: true },
          { id: "file:README.md", name: "README.md", path: "README.md", type: "file", parent_id: "dir:.", children_count: 0, commits: 1, files_modified: 0, additions: 2, deletions: 0, churn: 2, last_modified: "2023-01-02T12:00:00Z", statistics_available: true }
        ]
      : [
          { id: "dir:.", name: "Repository root", path: ".", type: "directory", parent_id: null, children_count: 0, commits: 0, files_modified: 0, additions: 0, deletions: 0, churn: 0, last_modified: null, statistics_available: true }
        ],
    insights: commits
      ? [
          { id: "activity-trend", title: "Activity trend", description: "Activity increased based on the latest periods.", priority: "info", confidence: "high" },
          { id: "contributor-distribution", title: "Contributor distribution", description: "Ada Lovelace authored 7 commits.", priority: "info", confidence: "high" },
          { id: "most-active-directory", title: "Most active directory", description: "src was touched by 12 distinct commits.", priority: "info", confidence: "high" }
        ]
      : [
          { id: "activity-trend", title: "Activity trend", description: "At least 24 weeks of dated commit history are needed.", priority: "info", confidence: "low" },
          { id: "contributor-distribution", title: "Contributor activity unavailable", description: "No commit author activity was observed.", priority: "info", confidence: "low" },
          { id: "most-active-directory", title: "Directory activity unavailable", description: "No directory changes were observed.", priority: "info", confidence: "low" }
        ],
    timeline
  };
  const nodes = commits
    ? [
        { id: "file:src/main.js", path: "src/main.js", name: "main.js", folder: "src", language: "JavaScript", fan_in: 1, fan_out: 1, in_cycle: false, cycle_id: null, component_id: "component:src", dependency_impact: 1 },
        { id: "file:src/util.js", path: "src/util.js", name: "util.js", folder: "src", language: "JavaScript", fan_in: 1, fan_out: 0, in_cycle: false, cycle_id: null, component_id: "component:src", dependency_impact: 0 },
        { id: "file:tests/helper.js", path: "tests/helper.js", name: "helper.js", folder: "tests", language: "JavaScript", fan_in: 0, fan_out: 0, in_cycle: false, cycle_id: null, component_id: "component:tests", dependency_impact: 0 }
      ]
    : [];
  const edges = commits
    ? [
        { id: "file:src/main.js->file:src/util.js", source_id: "file:src/main.js", target_id: "file:src/util.js", import_count: 1, imports: [{ specifier: "./util.js", line: 1 }] }
      ]
    : [];
  return {
    owner,
    repository,
    analyzed_at: intelligence.analyzed_at,
    coverage: {
      supported_languages: ["Python", "JavaScript", "TypeScript"],
      languages: [
        { language: "Python", files_discovered: 0, files_parsed: 0, syntax_errors: 0 },
        { language: "JavaScript", files_discovered: commits ? 3 : 0, files_parsed: commits ? 3 : 0, syntax_errors: 0 },
        { language: "TypeScript", files_discovered: 0, files_parsed: 0, syntax_errors: 0 }
      ]
    },
    nodes,
    edges,
    components: commits
      ? [
          { id: "component:src", file_count: 2, node_ids: ["file:src/main.js", "file:src/util.js"] },
          { id: "component:tests", file_count: 1, node_ids: ["file:tests/helper.js"] }
        ]
      : [],
    unresolved_imports: [],
    metrics: {
      node_count: nodes.length,
      edge_count: edges.length,
      import_count: edges.reduce((total, edge) => total + edge.import_count, 0),
      orphan_file_count: commits ? 1 : 0,
      connected_component_count: commits ? 2 : 0,
      component_sizes: commits ? [2, 1] : [],
      circular_component_count: 0,
      circular_file_count: 0
    },
    analysis: {
      tracked_entries_scanned: nodes.length,
      source_files_scanned: nodes.length,
      source_files_parsed: nodes.length,
      is_truncated: false,
      truncation_reasons: [],
      limitations: []
    },
    warnings: [],
    intelligence
  };
}

function fakeD3() {
  const makeForce = () => ({
    id() { return this; },
    distance() { return this; },
    strength() { return this; },
    radius() { return this; },
    links(value) {
      if (value) this.currentLinks = value;
      return this;
    }
  });
  const simulation = {
    currentNodes: [],
    tickHandler: null,
    force() { return this; },
    nodes(value) {
      if (value) {
        this.currentNodes = value;
        value.forEach((node, index) => {
          if (!Number.isFinite(node.x)) node.x = 150 + index * 30;
          if (!Number.isFinite(node.y)) node.y = 120 + index * 20;
        });
      }
      return this;
    },
    on(name, callback) {
      if (name === "tick") this.tickHandler = callback;
      return this;
    },
    stop() { return this; },
    restart() {
      this.tickHandler?.();
      return this;
    },
    alpha() { return this; },
    alphaTarget() { return this; },
    tick() {
      this.tickHandler?.();
      return this;
    }
  };
  const behavior = {
    scaleExtent() { return this; },
    on() { return this; },
    transform() { return this; }
  };
  const selection = {
    call() { return this; },
    on() { return this; }
  };
  return {
    schemeTableau10: ["#8b74cc", "#54a99b", "#d18b52", "#6389c5"],
    zoomIdentity: { toString: () => "translate(0,0) scale(1)" },
    forceSimulation: () => simulation,
    forceLink: () => makeForce(),
    forceManyBody: () => makeForce(),
    forceCenter: () => makeForce(),
    forceCollide: () => makeForce(),
    zoom: () => behavior,
    drag: () => behavior,
    select: () => selection,
    polygonHull: (points) => points.length >= 3 ? points.slice(0, 3) : null
  };
}

function response(data, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => data };
}

function createPanel(
  fetchImplementation,
  initialUrl = "https://github.com/octocat/Hello-World",
  sessionGet = async () => ({ chronosActiveTab: { url: initialUrl } }),
  { rawJobApi = false, timers = {} } = {}
) {
  const ids = [
    "repo-name", "branch-badge", "branch-name", "repository-link", "refresh-button", "more-button",
    "options-menu", "open-repository", "copy-repository-url", "sync-status", "sync-label",
    "state-banner", "state-message", "stat-commits", "stat-contributors", "stat-branches", "stat-files",
    "top-contributors", "view-all-contributors", "recent-commits", "view-history", "cadence-period",
    "cadence-average", "cadence-peak-label", "cadence-peak", "insight-list", "active-directories",
    "repository-tree", "tree-expand-all", "tree-collapse-all", "tree-reset", "tree-show-more",
    "tree-truncation", "tree-detail-content", "activity-heatmap", "heatmap-empty", "heatmap-date-range",
    "dependency-search", "dependency-folder-filter", "dependency-language-filter", "dependency-reset",
    "dependency-graph-shell", "dependency-graph", "dependency-empty", "dependency-status",
    "dependency-warnings", "dependency-node-count", "dependency-edge-count",
    "dependency-cycle-count", "dependency-details",
    "overview-chart",
    "overview-axis", "overview-period-total", "overview-trend", "overview-date-range", "evolution-chart",
    "evolution-axis", "evolution-period-total", "evolution-trend", "evolution-date-range",
    "tab-overview", "tab-evolution", "tab-intelligence", "tab-architecture",
    "panel-overview", "panel-evolution", "panel-intelligence", "panel-architecture"
  ];
  const elements = Object.fromEntries(ids.map((id) => [id, new FakeElement(id)]));
  elements["dependency-graph"].bounds = { width: 420, height: 320 };
  const tabs = ["overview", "evolution", "intelligence", "architecture"].map((name) => {
    const button = elements[`tab-${name}`];
    button.dataset.tab = name;
    button.setAttribute("aria-controls", `panel-${name}`);
    return button;
  });
  const periodButtons = ["overview-weekly", "overview-monthly", "evolution-weekly", "evolution-monthly", "heatmap-weekly", "heatmap-monthly"].map((id) => {
    const button = new FakeElement(id);
    button.dataset.period = id.endsWith("monthly") ? "monthly" : "weekly";
    return button;
  });
  elements["options-menu"].classList.add("hidden");
  elements["view-all-contributors"].hidden = true;

  const documentListeners = new Map();
  const storageListeners = [];
  const jobResults = new Map();
  const resizeObservers = [];
  class FakeResizeObserver {
    constructor(callback) {
      this.callback = callback;
      resizeObservers.push(this);
    }

    observe() {
      this.callback();
    }

    disconnect() {}
  }
  const clipboard = [];
  const document = {
    getElementById: (id) => elements[id],
    querySelectorAll: (selector) => selector === '[role="tab"]' ? tabs : selector === ".period-button" ? periodButtons : [],
    createElement: (tag) => new FakeElement(tag),
    createElementNS: (namespace, tag) => new FakeElement(tag),
    addEventListener: (name, callback) => documentListeners.set(name, callback)
  };
  const chrome = {
    storage: {
      session: { get: sessionGet },
      local: { set: async () => {} },
      onChanged: { addListener: (listener) => storageListeners.push(listener) }
    }
  };
  const fetchApi = rawJobApi
    ? fetchImplementation
    : async (url, options = {}) => {
        if (url.endsWith("/api/v1/analysis-jobs") && options.method === "POST") {
          const { owner, repository } = JSON.parse(options.body);
          const legacyUrl = `http://127.0.0.1:8000/api/v1/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/dependencies`;
          const legacyResponse = await fetchImplementation(legacyUrl, options);
          if (!legacyResponse.ok) return legacyResponse;
          const result = await legacyResponse.json();
          const fixtureJobId = "00000000-0000-4000-8000-000000000001";
          jobResults.set(fixtureJobId, result);
          return response({
            job_id: fixtureJobId,
            status: "completed",
            repository: `${owner}/${repository}`,
            message: "Analysis completed",
            cached: false
          }, legacyResponse.status);
        }
        if (url.endsWith("/api/v1/analysis-jobs/00000000-0000-4000-8000-000000000001/results")) {
          return response(jobResults.get("00000000-0000-4000-8000-000000000001"));
        }
        if (url.endsWith("/api/v1/analysis-jobs/00000000-0000-4000-8000-000000000001")) {
          return response({
            job_id: "00000000-0000-4000-8000-000000000001",
            status: "completed",
            repository: "octocat/Hello-World",
            message: "Analysis completed"
          });
        }
        return fetchImplementation(url, options);
      };
  const context = vm.createContext({
    document,
    chrome,
    fetch: fetchApi,
    CHRONOS_API_BASE: "http://127.0.0.1:8000",
    URL,
    AbortController,
    DOMException,
    setTimeout: timers.setTimeout || setTimeout,
    clearTimeout: timers.clearTimeout || clearTimeout,
    ResizeObserver: FakeResizeObserver,
    Intl,
    Date,
    d3: fakeD3(),
    console: { error() {} },
    navigator: { clipboard: { writeText: async (value) => clipboard.push(value) } }
  });
  const initialization = vm.runInContext(source, context);

  return { elements, tabs, periodButtons, storageListeners, documentListeners, resizeObservers, clipboard, context, initialization };
}

function flush() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function renderedText(element) {
  return `${element.textContent}${element.children.map(renderedText).join("")}`;
}

function findElement(root, predicate) {
  if (predicate(root)) return root;
  for (const child of root.children) {
    const result = findElement(child, predicate);
    if (result) return result;
  }
  return null;
}

function findElements(root, predicate, result = []) {
  if (predicate(root)) result.push(root);
  root.children.forEach((child) => findElements(child, predicate, result));
  return result;
}

test("loads repository data into overview and provides functional tabs and period switching", async () => {
  const requests = [];
  const panel = createPanel(async (url) => {
    requests.push(url);
    return response(timelineResponse());
  });
  await panel.initialization;
  await flush();

  assert.match(requests[0], /\/octocat\/Hello-World\/dependencies$/);
  assert.equal(panel.elements["repo-name"].textContent, "octocat/Hello-World");
  assert.equal(panel.elements["sync-label"].textContent, "Synced");
  assert.equal(panel.elements["stat-commits"].textContent, "20");
  assert.equal(panel.elements["stat-contributors"].textContent, "4");
  assert.equal(panel.elements["stat-branches"].textContent, "3");
  assert.equal(panel.elements["stat-files"].textContent, "8");
  assert.equal(panel.elements["overview-chart"].children.length, 12);
  assert.equal(panel.elements["evolution-chart"].children.length, 12);
  assert.equal(panel.elements["recent-commits"].children[0].children[0].children[0].textContent, "Add activity dashboard");
  assert.equal(panel.elements["top-contributors"].children.length, 3);
  assert.equal(panel.elements["view-all-contributors"].hidden, false);
  assert.equal(panel.elements["active-directories"].children.length, 2);
  assert.ok(findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "dir:."
  ));
  assert.equal(panel.elements["activity-heatmap"].children.length, 24);
  assert.match(renderedText(panel.elements["insight-list"]), /src was touched by 12 distinct commits/i);

  panel.periodButtons.find((button) => button.dataset.period === "monthly").click();
  assert.equal(panel.elements["cadence-period"].textContent, "BY MONTH");
  assert.equal(panel.periodButtons.filter((button) => button.getAttribute("aria-pressed") === "true").length, 3);
  assert.equal(panel.elements["overview-period-total"].textContent, "2");

  panel.elements["view-all-contributors"].click();
  assert.equal(panel.elements["top-contributors"].children.length, 4);
  assert.equal(panel.elements["top-contributors"].children[3].children[0].textContent, "C");
  assert.equal(renderedText(panel.elements["top-contributors"]).includes("ada@example.com"), false);

  panel.tabs[1].click();
  assert.equal(panel.elements["panel-overview"].hidden, true);
  assert.equal(panel.elements["panel-evolution"].hidden, false);
  assert.equal(panel.elements["tab-evolution"].getAttribute("aria-selected"), "true");
  panel.tabs[1].keydown("ArrowRight");
  assert.equal(panel.elements["panel-intelligence"].hidden, false);
  assert.equal(panel.elements["tab-intelligence"].focused, true);
  panel.tabs[2].keydown("ArrowRight");
  assert.equal(panel.elements["panel-architecture"].hidden, false);
  assert.equal(panel.elements["tab-architecture"].focused, true);
  assert.equal(panel.elements["dependency-graph"].children.length, 2);
  assert.equal(panel.elements["dependency-node-count"].textContent, "3 files");
  assert.equal(panel.elements["dependency-edge-count"].textContent, "1 imports");

  panel.elements["more-button"].click();
  assert.equal(panel.elements["options-menu"].classList.contains("hidden"), false);
  await panel.elements["copy-repository-url"].click();
  await flush();
  assert.deepEqual(panel.clipboard, ["https://github.com/octocat/Hello-World"]);
  assert.match(panel.elements["state-message"].textContent, /copied/i);
});

test("extension creates a job, detects cached completion, and fetches the result once", async () => {
  const requests = [];
  const data = timelineResponse();
  const panel = createPanel(async (url, options = {}) => {
    requests.push({ url, options });
    if (url.endsWith("/api/v1/analysis-jobs") && options.method === "POST") {
      return response({
        job_id: "00000000-0000-4000-8000-000000000002",
        status: "completed",
        repository: "octocat/Hello-World",
        message: "Cached analysis completed",
        cached: true
      }, 200);
    }
    if (url.endsWith("/api/v1/analysis-jobs/00000000-0000-4000-8000-000000000002/results")) {
      return response(data);
    }
    throw new Error(`Unexpected request: ${url}`);
  }, undefined, undefined, { rawJobApi: true });

  await panel.initialization;
  await flush();
  assert.equal(requests.length, 2);
  assert.equal(requests[0].options.method, "POST");
  assert.deepEqual(JSON.parse(requests[0].options.body), {
    owner: "octocat",
    repository: "Hello-World"
  });
  assert.match(requests[1].url, /\/analysis-jobs\/00000000-0000-4000-8000-000000000002\/results$/);
  assert.equal(panel.elements["sync-label"].textContent, "Cached");
  assert.equal(panel.elements["stat-commits"].textContent, "20");
});

test("extension polls a queued job and renders its completed result", async () => {
  const requests = [];
  const panel = createPanel(async (url, options = {}) => {
    requests.push({ url, method: options.method || "GET" });
    if (url.endsWith("/api/v1/analysis-jobs") && options.method === "POST") {
      return response({
        job_id: "00000000-0000-4000-8000-000000000003",
        status: "queued",
        repository: "octocat/Hello-World",
        message: "Queued for analysis",
        cached: false
      }, 202);
    }
    if (url.endsWith("/api/v1/analysis-jobs/00000000-0000-4000-8000-000000000003")) {
      return response({
        job_id: "00000000-0000-4000-8000-000000000003",
        status: "completed",
        repository: "octocat/Hello-World",
        message: "Analysis completed"
      });
    }
    if (url.endsWith("/api/v1/analysis-jobs/00000000-0000-4000-8000-000000000003/results")) {
      return response(timelineResponse());
    }
    throw new Error(`Unexpected request: ${url}`);
  }, undefined, undefined, { rawJobApi: true });

  await panel.initialization;
  await new Promise((resolve) => setTimeout(resolve, 1100));
  await flush();

  assert.deepEqual(requests.map(({ method }) => method), ["POST", "GET", "GET"]);
  assert.match(requests[1].url, /\/analysis-jobs\/00000000-0000-4000-8000-000000000003$/);
  assert.match(requests[2].url, /\/analysis-jobs\/00000000-0000-4000-8000-000000000003\/results$/);
  assert.equal(panel.elements["sync-label"].textContent, "Synced");
  assert.equal(panel.elements["stat-commits"].textContent, "20");
});

test("rejects malformed or mismatched job responses before using job IDs", async () => {
  const invalidJobs = [
    { job_id: "https://example.test/job", status: "queued" },
    { job_id: "00000000-0000-4000-8000-000000000004", status: "unknown" },
    { job_id: "00000000-0000-4000-8000-000000000004", status: "queued", repository: "someone/else" }
  ];

  for (const invalidJob of invalidJobs) {
    const requests = [];
    const panel = createPanel(async (url) => {
      requests.push(url);
      return response({
        repository: "octocat/Hello-World",
        message: "Queued for analysis",
        ...invalidJob
      }, 202);
    }, undefined, undefined, { rawJobApi: true });

    await panel.initialization;
    await flush();
    assert.equal(requests.length, 1);
    assert.match(panel.elements["state-message"].textContent, /invalid analysis job/i);
  }
});

test("rejects success responses with an unexpected HTTP status", async () => {
  const panel = createPanel(async () => response({
    job_id: "00000000-0000-4000-8000-000000000009",
    status: "completed",
    repository: "octocat/Hello-World",
    message: "Analysis completed"
  }, 201), undefined, undefined, { rawJobApi: true });

  await panel.initialization;
  await flush();

  assert.match(panel.elements["state-message"].textContent, /unexpected response/i);
});

test("rejects unexpected job state and mismatched status polling identity", async () => {
  const requests = [];
  const panel = createPanel(async (url, options = {}) => {
    requests.push(url);
    if (options.method === "POST") {
      return response({
        job_id: "00000000-0000-4000-8000-000000000005",
        status: "queued",
        repository: "octocat/Hello-World",
        message: "Queued for analysis"
      }, 202);
    }
    return response({
      job_id: "00000000-0000-4000-8000-000000000006",
      status: "completed",
      repository: "octocat/Hello-World",
      message: "Analysis completed"
    });
  }, undefined, undefined, { rawJobApi: true });

  await panel.initialization;
  await new Promise((resolve) => setTimeout(resolve, 1100));
  await flush();

  assert.equal(requests.length, 2);
  assert.match(panel.elements["state-message"].textContent, /invalid analysis job/i);
});

test("rejects incomplete or mismatched analysis results", async () => {
  const panel = createPanel(async (url, options = {}) => {
    if (options.method === "POST") {
      return response({
        job_id: "00000000-0000-4000-8000-000000000007",
        status: "completed",
        repository: "octocat/Hello-World",
        message: "Analysis completed"
      }, 200);
    }
    return response({
      ...timelineResponse(),
      repository: "different-repository"
    });
  }, undefined, undefined, { rawJobApi: true });

  await panel.initialization;
  await flush();

  assert.match(panel.elements["state-message"].textContent, /incomplete or mismatched/i);
});

test("shows clear messages for expired jobs, rate limits, and unavailable API", async () => {
  const expiredRequests = [];
  const expiredPanel = createPanel(async (url, options = {}) => {
    expiredRequests.push(url);
    if (options.method === "POST") {
      return response({
        job_id: "00000000-0000-4000-8000-000000000008",
        status: "queued",
        repository: "octocat/Hello-World",
        message: "Queued for analysis"
      }, 202);
    }
    return response({}, 404);
  }, undefined, undefined, { rawJobApi: true });

  await expiredPanel.initialization;
  await new Promise((resolve) => setTimeout(resolve, 1100));
  await flush();
  assert.equal(expiredRequests.length, 2);
  assert.match(expiredPanel.elements["state-message"].textContent, /expired or is no longer available/i);

  const expiredResultPanel = createPanel(async (_url, options = {}) => {
    if (options.method === "POST") {
      return response({
        job_id: "00000000-0000-4000-8000-000000000010",
        status: "completed",
        repository: "octocat/Hello-World",
        message: "Analysis completed"
      }, 200);
    }
    return response({}, 404);
  }, undefined, undefined, { rawJobApi: true });
  await expiredResultPanel.initialization;
  await flush();
  assert.match(expiredResultPanel.elements["state-message"].textContent, /expired or is no longer available/i);

  for (const [status, message] of [
    [429, /request limit reached/i],
    [503, /temporarily unavailable/i]
  ]) {
    const panel = createPanel(async () => response({}, status), undefined, undefined, {
      rawJobApi: true
    });
    await panel.initialization;
    await flush();
    assert.match(panel.elements["state-message"].textContent, message);
  }
});

test("reports invalid JSON, network failures, and request timeouts", async () => {
  const invalidJsonPanel = createPanel(async () => ({
    ok: true,
    status: 202,
    json: async () => { throw new SyntaxError("invalid JSON"); }
  }), undefined, undefined, { rawJobApi: true });
  await invalidJsonPanel.initialization;
  await flush();
  assert.match(invalidJsonPanel.elements["state-message"].textContent, /unreadable data/i);

  const networkPanel = createPanel(async () => {
    const error = new Error("offline");
    error.name = "TypeError";
    throw error;
  }, undefined, undefined, { rawJobApi: true });
  await networkPanel.initialization;
  await flush();
  assert.match(networkPanel.elements["state-message"].textContent, /cannot reach the Chronos API/i);

  const timers = {
    setTimeout(callback, delay) {
      return setTimeout(callback, delay === 20_000 ? 0 : delay);
    },
    clearTimeout
  };
  const timeoutPanel = createPanel((_url, options) => new Promise((_resolve, reject) => {
    options.signal.addEventListener("abort", () => {
      const error = new Error("aborted");
      error.name = "AbortError";
      reject(error);
    }, { once: true });
  }), undefined, undefined, { rawJobApi: true, timers });
  await timeoutPanel.initialization;
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.match(timeoutPanel.elements["state-message"].textContent, /API request timed out/i);
});

test("codebase map selection, directory expansion, controls, and activity heatmap use API data", async () => {
  const panel = createPanel(async () => response(timelineResponse()));
  await panel.initialization;
  await flush();

  const srcRow = findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "dir:src"
  );
  assert.ok(srcRow);
  srcRow.children[1].click();
  assert.match(renderedText(panel.elements["tree-detail-content"]), /src\/main\.js|src/);
  assert.match(renderedText(panel.elements["tree-detail-content"]), /12/);

  srcRow.children[0].click();
  const mainRow = findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "file:src/main.js"
  );
  assert.ok(mainRow);
  mainRow.children[1].click();
  assert.match(renderedText(panel.elements["tree-detail-content"]), /src\/main\.js/);
  assert.match(renderedText(panel.elements["tree-detail-content"]), /18/);

  panel.elements["tree-collapse-all"].click();
  await new Promise((resolve) => setTimeout(resolve, 170));
  assert.equal(
    findElement(
      panel.elements["repository-tree"],
      (element) => element.className.includes("tree-row") && element.dataset.nodeId === "dir:src"
    ),
    null
  );
  panel.elements["tree-expand-all"].click();
  assert.ok(findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "file:src/main.js"
  ));
  panel.elements["tree-reset"].click();
  await new Promise((resolve) => setTimeout(resolve, 170));
  assert.match(renderedText(panel.elements["tree-detail-content"]), /Repository root/);

  panel.periodButtons.find((button) => button.id === "heatmap-monthly").click();
  assert.equal(panel.elements["activity-heatmap"].children.length, 24);
  assert.equal(panel.periodButtons.filter((button) => button.getAttribute("aria-pressed") === "true").length, 3);
  assert.match(panel.elements["activity-heatmap"].children[0].title, /commits/i);
});

test("architecture graph renders verified edges and node selection highlights imports and dependents", async () => {
  const data = timelineResponse();
  data.metrics.import_count = 3;
  data.edges[0].import_count = 3;
  const panel = createPanel(async () => response(data));
  await panel.initialization;
  await flush();
  panel.tabs[3].click();

  assert.equal(panel.elements["dependency-edge-count"].textContent, "3 imports");
  const nodes = findElements(
    panel.elements["dependency-graph"],
    (element) => element.classList.contains("dependency-node")
  );
  assert.equal(nodes.length, 3);
  const mainNode = nodes.find((node) => node.dataset.nodeId === "file:src/main.js");
  const utilNode = nodes.find((node) => node.dataset.nodeId === "file:src/util.js");
  assert.ok(mainNode);
  assert.ok(utilNode);
  mainNode.click({ stopPropagation() {} });

  assert.equal(mainNode.classList.contains("selected"), true);
  assert.equal(utilNode.classList.contains("related"), true);
  assert.match(renderedText(panel.elements["dependency-details"]), /src\/main\.js/);
  assert.match(renderedText(panel.elements["dependency-details"]), /Dependencies \(imports\) \(1\)/);
  assert.equal(
    findElement(
      panel.elements["dependency-graph"],
      (element) => element.className.includes("dependency-edge-active")
    )?.dataset.targetId,
    "file:src/util.js"
  );
});

test("architecture graph updates its layout when the available window size changes", async () => {
  const panel = createPanel(async () => response(timelineResponse()));
  await panel.initialization;
  await flush();
  panel.tabs[3].click();

  const graph = panel.elements["dependency-graph"];
  assert.equal(graph.getAttribute("viewBox"), "0 0 420 320");

  graph.bounds = { width: 700, height: 390 };
  panel.resizeObservers[0].callback();
  assert.equal(graph.getAttribute("viewBox"), "0 0 700 390");
});

test("architecture search, folder/language filters, and layout reset update the displayed graph", async () => {
  const panel = createPanel(async () => response(timelineResponse()));
  await panel.initialization;
  await flush();
  panel.tabs[3].click();

  panel.elements["dependency-search"].value = "util.js";
  panel.elements["dependency-search"].listeners.get("input")();
  await new Promise((resolve) => setTimeout(resolve, 120));
  let nodes = findElements(
    panel.elements["dependency-graph"],
    (element) => element.classList.contains("dependency-node")
  );
  assert.deepEqual(nodes.map((node) => node.dataset.nodeId), ["file:src/util.js"]);

  panel.elements["dependency-search"].value = "";
  panel.elements["dependency-folder-filter"].value = "tests";
  panel.elements["dependency-folder-filter"].listeners.get("change")();
  nodes = findElements(
    panel.elements["dependency-graph"],
    (element) => element.classList.contains("dependency-node")
  );
  assert.deepEqual(nodes.map((node) => node.dataset.nodeId), ["file:tests/helper.js"]);

  panel.elements["dependency-folder-filter"].value = "";
  panel.elements["dependency-language-filter"].value = "JavaScript";
  panel.elements["dependency-language-filter"].listeners.get("change")();
  nodes = findElements(
    panel.elements["dependency-graph"],
    (element) => element.classList.contains("dependency-node")
  );
  assert.equal(nodes.length, 3);
  panel.elements["dependency-reset"].click();
  assert.equal(panel.elements["dependency-search"].value, "");
  assert.equal(panel.elements["dependency-folder-filter"].value, "");
  assert.equal(panel.elements["dependency-language-filter"].value, "");
});

test("reduced-motion preference skips the collapse transition", async () => {
  const panel = createPanel(async () => response(timelineResponse()));
  await panel.initialization;
  await flush();
  panel.context.matchMedia = () => ({ matches: true });

  const srcRow = findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "dir:src"
  );
  srcRow.children[0].click();
  panel.context.matchMedia = () => ({ matches: true });
  const expandedSrcRow = findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "dir:src"
  );
  expandedSrcRow.children[0].click();

  assert.equal(
    findElement(
      panel.elements["repository-tree"],
      (element) => element.className.includes("tree-row") && element.dataset.nodeId === "file:src/main.js"
    ),
    null
  );
  assert.equal(
    findElement(
      panel.elements["repository-tree"],
      (element) => element.className.includes("collapsing")
    ),
    null
  );
});

test("bounds visible tree rows and exposes an explicit show-more control", async () => {
  const data = timelineResponse();
  const root = data.intelligence.repository_tree[0];
  root.children_count = 400;
  data.intelligence.repository_tree = [root, ...Array.from({ length: 400 }, (_, index) => ({
    id: `file:file-${index}.txt`,
    name: `file-${index}.txt`,
    path: `file-${index}.txt`,
    type: "file",
    parent_id: "dir:.",
    children_count: 0,
    commits: index % 4,
    files_modified: 1,
    additions: 1,
    deletions: 0,
    churn: 1,
    last_modified: null,
    statistics_available: true
  }))];
  const panel = createPanel(async () => response(data));
  await panel.initialization;
  await flush();

  const initialRows = findElements(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row")
  );
  assert.equal(initialRows.length, 300);
  assert.equal(panel.elements["tree-show-more"].hidden, false);
  panel.elements["tree-show-more"].click();
  const expandedRows = findElements(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row")
  );
  assert.equal(expandedRows.length, 401);
  assert.equal(panel.elements["tree-show-more"].hidden, true);
});

test("shows trend comparisons only when both full periods are available", async () => {
  const panel = createPanel(async () => response(timelineResponse()));
  await panel.initialization;
  await flush();

  assert.match(panel.elements["overview-trend"].textContent, /−92% vs previous 12 weeks/);
  assert.equal(panel.elements["overview-trend"].classList.contains("hidden"), false);

  const shortHistory = timelineResponse();
  shortHistory.intelligence.timeline.weekly_activity = shortHistory.intelligence.timeline.weekly_activity.slice(-12);
  shortHistory.intelligence.timeline.monthly_activity = shortHistory.intelligence.timeline.monthly_activity.slice(-12);
  const shortPanel = createPanel(async () => response(shortHistory));
  await shortPanel.initialization;
  await flush();

  assert.equal(shortPanel.elements["overview-trend"].classList.contains("hidden"), true);
});

test("handles empty repositories and safe API error states", async () => {
  let nextResponse = response(timelineResponse({ commits: 0 }));
  const panel = createPanel(async () => nextResponse);
  await panel.initialization;
  await flush();

  assert.equal(panel.elements["stat-commits"].textContent, "0");
  assert.match(renderedText(panel.elements["overview-chart"]), /no commits/i);
  assert.match(renderedText(panel.elements["top-contributors"]), /no contributor activity/i);
  assert.match(renderedText(panel.elements["recent-commits"]), /no commits/i);

  nextResponse = response({ detail: "PermissionError at C:\\Users\\server\\Temp\\repo" }, 500);
  panel.elements["refresh-button"].click();
  await flush();
  assert.equal(panel.elements["sync-label"].textContent, "Sync failed");
  assert.match(panel.elements["state-message"].textContent, /could not analyze/i);
  assert.equal(panel.elements["state-message"].textContent.includes("C:\\Users\\server"), false);
});

test("repository changes abort stale requests and keep the latest repository data", async () => {
  const pending = [];
  const panel = createPanel((url, options) => new Promise((resolve) => pending.push({ url, options, resolve })));
  await panel.initialization;
  await flush();
  assert.equal(pending.length, 1);

  panel.storageListeners[0]({
    chronosActiveTab: { newValue: { url: "https://github.com/acme/next/tree/feature/my-work" } }
  }, "session");
  await flush();
  assert.equal(pending.length, 2);
  assert.equal(pending[0].options.signal.aborted, true);
  const nextRepositoryData = timelineResponse({ owner: "acme", repository: "next", commits: 42 });
  nextRepositoryData.intelligence.repository_tree = [
    { id: "dir:.", name: "Repository root", path: ".", type: "directory", parent_id: null, children_count: 1, commits: 1, files_modified: 1, additions: 2, deletions: 0, churn: 2, last_modified: null, statistics_available: true },
    { id: "file:latest.ts", name: "latest.ts", path: "latest.ts", type: "file", parent_id: "dir:.", children_count: 0, commits: 1, files_modified: 1, additions: 2, deletions: 0, churn: 2, last_modified: null, statistics_available: true }
  ];
  pending[1].resolve(response(nextRepositoryData));
  await flush();
  pending[0].resolve(response(timelineResponse()));
  await flush();

  assert.equal(panel.elements["repo-name"].textContent, "acme/next");
  assert.equal(panel.elements["branch-name"].textContent, "feature/my-work");
  assert.equal(panel.elements["stat-commits"].textContent, "42");
  assert.ok(findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "file:latest.ts"
  ));
  assert.equal(findElement(
    panel.elements["repository-tree"],
    (element) => element.className.includes("tree-row") && element.dataset.nodeId === "file:src/main.js"
  ), null);
  assert.match(pending[1].url, /\/acme\/next\/dependencies$/);
});

test("a delayed initial tab read cannot overwrite a newer repository change", async () => {
  let resolveInitialRead;
  const pendingRequests = [];
  const sessionGet = () => new Promise((resolve) => { resolveInitialRead = resolve; });
  const panel = createPanel(
    (url) => new Promise((resolve) => pendingRequests.push({ url, resolve })),
    "https://github.com/old/repo",
    sessionGet
  );
  await flush();

  panel.storageListeners[0]({
    chronosActiveTab: { newValue: { url: "https://github.com/new/repository" } }
  }, "session");
  await flush();
  assert.equal(pendingRequests.length, 1);
  assert.match(pendingRequests[0].url, /\/new\/repository\/dependencies$/);

  resolveInitialRead({ chronosActiveTab: { url: "https://github.com/old/repo" } });
  await panel.initialization;
  pendingRequests[0].resolve(response(timelineResponse({ owner: "new", repository: "repository", commits: 9 })));
  await flush();

  assert.equal(panel.elements["repo-name"].textContent, "new/repository");
  assert.equal(panel.elements["stat-commits"].textContent, "9");
  assert.equal(pendingRequests.length, 1);
});

test("rejects non-repository GitHub pages without requesting the API", async () => {
  let requestCount = 0;
  const panel = createPanel(async () => {
    requestCount += 1;
    return response(timelineResponse());
  }, "https://github.com/settings/profile");
  await panel.initialization;
  await flush();

  assert.equal(requestCount, 0);
  assert.equal(panel.elements["repo-name"].textContent, "No repository detected");
  assert.equal(panel.elements["refresh-button"].disabled, true);
  assert.match(panel.elements["state-message"].textContent, /open a public github repository/i);
});

test("keeps the extension responsive and declares only clipboard permission for copy action", () => {
  assert.match(html, /aria-label="Repository views"/);
  assert.match(css, /@media \(max-width: 370px\)/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\)/);
  assert.match(css, /overflow-x: hidden/);
  assert.equal(manifest.permissions.includes("clipboardWrite"), true);
  assert.equal(manifest.permissions.filter((permission) => permission === "clipboardWrite").length, 1);
});
