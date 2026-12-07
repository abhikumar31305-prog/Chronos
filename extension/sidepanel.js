"use strict";

const API_BASE = globalThis.CHRONOS_API_BASE;
if (typeof API_BASE !== "string" || API_BASE.length === 0) {
  throw new Error("Chronos API configuration is missing.");
}
const ANALYSIS_JOB_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const ANALYSIS_JOB_STATUSES = new Set([
  "queued",
  "cloning",
  "analyzing",
  "completed",
  "failed",
  "cancelled"
]);
const JOB_POLL_INITIAL_MS = 1000;
const JOB_POLL_MAX_MS = 8000;
const JOB_ANALYSIS_TIMEOUT_MS = 15 * 60 * 1000;
const API_REQUEST_TIMEOUT_MS = 20 * 1000;
const CHART_WINDOW_SIZE = 12;
const TREE_INITIAL_VISIBLE_LIMIT = 300;
const TREE_VISIBLE_INCREMENT = 250;
const HEATMAP_WEEK_COUNT = 52;
const HEATMAP_MONTH_COUNT = 24;
const DEPENDENCY_RENDER_NODE_LIMIT = 300;
const DEPENDENCY_RENDER_EDGE_LIMIT = 1800;
const EMPTY_TREE_MESSAGE = "No tracked repository files are available.";

const elements = {
  repoName: document.getElementById("repo-name"),
  branchBadge: document.getElementById("branch-badge"),
  branchName: document.getElementById("branch-name"),
  repositoryLink: document.getElementById("repository-link"),
  refreshButton: document.getElementById("refresh-button"),
  moreButton: document.getElementById("more-button"),
  optionsMenu: document.getElementById("options-menu"),
  openRepository: document.getElementById("open-repository"),
  copyRepositoryUrl: document.getElementById("copy-repository-url"),
  syncStatus: document.getElementById("sync-status"),
  syncLabel: document.getElementById("sync-label"),
  stateBanner: document.getElementById("state-banner"),
  stateMessage: document.getElementById("state-message"),
  statCommits: document.getElementById("stat-commits"),
  statContributors: document.getElementById("stat-contributors"),
  statBranches: document.getElementById("stat-branches"),
  statFiles: document.getElementById("stat-files"),
  topContributors: document.getElementById("top-contributors"),
  viewAllContributors: document.getElementById("view-all-contributors"),
  recentCommits: document.getElementById("recent-commits"),
  viewHistory: document.getElementById("view-history"),
  cadencePeriod: document.getElementById("cadence-period"),
  cadenceAverage: document.getElementById("cadence-average"),
  cadencePeakLabel: document.getElementById("cadence-peak-label"),
  cadencePeak: document.getElementById("cadence-peak"),
  insightList: document.getElementById("insight-list"),
  activeDirectories: document.getElementById("active-directories"),
  repositoryTree: document.getElementById("repository-tree"),
  treeExpandAll: document.getElementById("tree-expand-all"),
  treeCollapseAll: document.getElementById("tree-collapse-all"),
  treeReset: document.getElementById("tree-reset"),
  treeShowMore: document.getElementById("tree-show-more"),
  treeTruncation: document.getElementById("tree-truncation"),
  treeDetailContent: document.getElementById("tree-detail-content"),
  activityHeatmap: document.getElementById("activity-heatmap"),
  heatmapEmpty: document.getElementById("heatmap-empty"),
  heatmapDateRange: document.getElementById("heatmap-date-range"),
  dependencySearch: document.getElementById("dependency-search"),
  dependencyFolderFilter: document.getElementById("dependency-folder-filter"),
  dependencyLanguageFilter: document.getElementById("dependency-language-filter"),
  dependencyReset: document.getElementById("dependency-reset"),
  dependencyGraphShell: document.getElementById("dependency-graph-shell"),
  dependencyGraph: document.getElementById("dependency-graph"),
  dependencyEmpty: document.getElementById("dependency-empty"),
  dependencyStatus: document.getElementById("dependency-status"),
  dependencyWarnings: document.getElementById("dependency-warnings"),
  dependencyNodeCount: document.getElementById("dependency-node-count"),
  dependencyEdgeCount: document.getElementById("dependency-edge-count"),
  dependencyCycleCount: document.getElementById("dependency-cycle-count"),
  dependencyDetails: document.getElementById("dependency-details")
};

const chartViews = [
  {
    prefix: "overview",
    chart: document.getElementById("overview-chart"),
    axis: document.getElementById("overview-axis"),
    total: document.getElementById("overview-period-total"),
    trend: document.getElementById("overview-trend"),
    dateRange: document.getElementById("overview-date-range")
  },
  {
    prefix: "evolution",
    chart: document.getElementById("evolution-chart"),
    axis: document.getElementById("evolution-axis"),
    total: document.getElementById("evolution-period-total"),
    trend: document.getElementById("evolution-trend"),
    dateRange: document.getElementById("evolution-date-range")
  }
];

const tabButtons = [...document.querySelectorAll('[role="tab"]')];
const periodButtons = [...document.querySelectorAll(".period-button")];
let currentRepository = null;
let currentRepositoryUrl = null;
let activeTimelineData = null;
let activeIntelligenceData = null;
let activeDependencyData = null;
let selectedActivityPeriod = "weekly";
let treeNodes = [];
let treeNodesById = new Map();
let treeChildrenByParent = new Map();
let treeGroupElements = new Map();
let expandedTreeNodeIds = new Set();
let treeRowElements = new Map();
let renderedTreeNodeIds = new Set();
let renderedExpandedTreeNodeIds = new Set();
let selectedTreeNodeId = null;
let treeVisibleLimit = TREE_INITIAL_VISIBLE_LIMIT;
let treeHasMoreVisibleNodes = false;
let treeCollapseTimer = null;
let activeRequestController = null;
let requestVersion = 0;
let repositoryChangeVersion = 0;
let contributorsExpanded = false;
let activeTabName = "overview";
let dependencyNodes = [];
let dependencyEdges = [];
let dependencySimulation = null;
let dependencyResizeObserver = null;
let dependencyResizeHandler = null;
let dependencyLinkForce = null;
let dependencySvgSelection = null;
let dependencyZoomBehavior = null;
let dependencyViewport = null;
let dependencyClusterLayer = null;
let dependencyEdgeLayer = null;
let dependencyNodeLayer = null;
let dependencyLabelLayer = null;
let dependencyRenderedNodes = [];
let dependencyRenderedEdges = [];
let dependencyRenderTimer = null;
let selectedDependencyNodeId = null;

function setSyncState(state, label) {
  elements.syncStatus.dataset.state = state;
  elements.syncLabel.textContent = label;
}

function setBanner(message = "", kind = "") {
  elements.stateMessage.textContent = message;
  elements.stateBanner.className = `state-banner${kind ? ` ${kind}` : ""}${message ? "" : " hidden"}`;
}

function parseGitHubRepository(rawUrl) {
  try {
    const url = new URL(rawUrl);
    if (
      url.hostname !== "github.com" ||
      url.protocol !== "https:" ||
      url.username ||
      url.password
    ) {
      return null;
    }

    const parts = url.pathname.split("/").filter(Boolean);
    if (parts.length < 2) return null;

    const [owner, rawRepository] = parts;
    const repository = rawRepository.replace(/\.git$/i, "");
    const reservedOwners = ["settings", "organizations", "marketplace", "features", "topics", "login"];
    if (!owner || !repository || reservedOwners.includes(owner.toLowerCase())) return null;

    let branch = null;
    if (parts[2] === "tree" && parts.length > 3) {
      branch = parts.slice(3).map((part) => decodeURIComponent(part)).join("/");
    }

    return {
      owner,
      repository,
      name: `${owner}/${repository}`,
      url: `https://github.com/${owner}/${repository}`,
      branch
    };
  } catch {
    return null;
  }
}

function setRepositoryControls(enabled) {
  elements.refreshButton.disabled = !enabled;
  elements.moreButton.disabled = !enabled;
}

function clearRenderedData() {
  clearTreeCollapseTimer();
  clearDependencyGraphState();
  activeTimelineData = null;
  activeIntelligenceData = null;
  activeDependencyData = null;
  contributorsExpanded = false;
  treeNodes = [];
  treeNodesById = new Map();
  treeChildrenByParent = new Map();
  treeGroupElements = new Map();
  expandedTreeNodeIds = new Set();
  treeRowElements = new Map();
  renderedTreeNodeIds = new Set();
  renderedExpandedTreeNodeIds = new Set();
  selectedTreeNodeId = null;
  treeVisibleLimit = TREE_INITIAL_VISIBLE_LIMIT;
  treeHasMoreVisibleNodes = false;
  elements.statCommits.textContent = "—";
  elements.statContributors.textContent = "—";
  elements.statBranches.textContent = "—";
  elements.statFiles.textContent = "—";
  elements.topContributors.replaceChildren();
  elements.recentCommits.replaceChildren();
  elements.insightList.replaceChildren();
  elements.activeDirectories.replaceChildren();
  elements.repositoryTree.replaceChildren();
  elements.treeDetailContent.replaceChildren();
  elements.treeTruncation.textContent = "";
  elements.treeTruncation.hidden = true;
  elements.treeShowMore.hidden = true;
  elements.treeExpandAll.disabled = true;
  elements.treeCollapseAll.disabled = true;
  elements.treeReset.disabled = true;
  elements.activityHeatmap.replaceChildren();
  elements.heatmapEmpty.hidden = true;
  elements.heatmapDateRange.textContent = "No activity data";
  elements.dependencySearch.value = "";
  elements.dependencySearch.disabled = true;
  elements.dependencyFolderFilter.disabled = true;
  elements.dependencyLanguageFilter.disabled = true;
  elements.dependencyReset.disabled = true;
  elements.dependencyNodeCount.textContent = "— files";
  elements.dependencyEdgeCount.textContent = "— imports";
  elements.dependencyCycleCount.textContent = "— cycles";
  elements.dependencyStatus.textContent = "";
  elements.dependencyWarnings.replaceChildren();
  elements.dependencyWarnings.hidden = true;
  elements.dependencyDetails.replaceChildren();
  const graphOption = document.createElement("option");
  graphOption.value = "";
  graphOption.textContent = "All folders";
  elements.dependencyFolderFilter.replaceChildren(graphOption);
  const languageOption = document.createElement("option");
  languageOption.value = "";
  languageOption.textContent = "All languages";
  elements.dependencyLanguageFilter.replaceChildren(languageOption);
  elements.dependencyEmpty.textContent = "Load a repository to explore its source dependencies.";
  elements.dependencyEmpty.hidden = false;
  elements.viewAllContributors.hidden = true;
  elements.viewHistory.hidden = true;
  elements.cadencePeriod.textContent = "BY WEEK";
  elements.cadenceAverage.textContent = "—";
  elements.cadencePeakLabel.textContent = "Peak activity";
  elements.cadencePeak.textContent = "—";
  renderTreeEmptyState(EMPTY_TREE_MESSAGE);

  chartViews.forEach((view) => {
    view.total.textContent = "—";
    view.trend.textContent = "";
    view.trend.className = "trend-badge hidden";
    view.dateRange.textContent = "No activity data";
    view.axis.replaceChildren();
    view.chart.replaceChildren();
  });
}

function showDate(value, options = {}) {
  if (!value) return "Date unavailable";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Date unavailable";
  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
    ...options
  }).format(date);
}

function displayName(value) {
  const name = typeof value === "string" ? value.trim() : "";
  if (!name || /[^\s<>]+@[^\s<>]+\.[^\s<>]+/.test(name)) return "Contributor";
  return name;
}

function formatActivityPeriod(periodStart, period) {
  const date = new Date(`${periodStart}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return periodStart || "Unknown period";
  if (period === "weekly") {
    return new Intl.DateTimeFormat(undefined, {
      month: "short",
      day: "numeric",
      timeZone: "UTC"
    }).format(date);
  }
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    year: "numeric",
    timeZone: "UTC"
  }).format(date);
}

function getActivityWindows() {
  if (!activeTimelineData) return { periods: [], previousPeriods: [] };
  const field = selectedActivityPeriod === "weekly" ? "weekly_activity" : "monthly_activity";
  const periods = Array.isArray(activeTimelineData[field])
    ? activeTimelineData[field]
      .filter((item) => item && typeof item.period_start === "string")
      .map((item) => ({
        period_start: item.period_start,
        commit_count: Math.max(0, Number(item.commit_count) || 0)
      }))
    : [];
  return {
    periods: periods.slice(-CHART_WINDOW_SIZE),
    previousPeriods: periods.slice(-CHART_WINDOW_SIZE * 2, -CHART_WINDOW_SIZE)
  };
}

function getTrend(periods, previousPeriods) {
  if (periods.length !== CHART_WINDOW_SIZE || previousPeriods.length !== CHART_WINDOW_SIZE) return null;
  const currentTotal = periods.reduce((total, item) => total + item.commit_count, 0);
  const previousTotal = previousPeriods.reduce((total, item) => total + item.commit_count, 0);
  if (previousTotal === 0) return null;
  return {
    change: ((currentTotal - previousTotal) / previousTotal) * 100,
    currentTotal,
    previousTotal
  };
}

function renderTrend(container, trend) {
  if (!trend || !Number.isFinite(trend.change)) {
    container.textContent = "";
    container.className = "trend-badge hidden";
    return;
  }

  const rounded = Math.round(Math.abs(trend.change));
  const direction = trend.change > 0 ? "up" : trend.change < 0 ? "down" : "steady";
  const prefix = trend.change > 0 ? "+" : trend.change < 0 ? "−" : "";
  container.textContent = `${prefix}${rounded}% vs previous ${selectedActivityPeriod === "weekly" ? "12 weeks" : "12 months"}`;
  container.className = `trend-badge ${direction}`;
}

function renderChart(view) {
  const { periods, previousPeriods } = getActivityWindows();
  const total = periods.reduce((sum, item) => sum + item.commit_count, 0);
  view.total.textContent = total.toLocaleString();
  view.chart.replaceChildren();
  view.axis.replaceChildren();
  renderTrend(view.trend, getTrend(periods, previousPeriods));

  if (periods.length === 0) {
    view.dateRange.textContent = "No activity data";
    const empty = document.createElement("p");
    empty.className = "chart-empty";
    empty.textContent = Number(activeTimelineData?.total_commits) === 0
      ? "No commits in this repository yet."
      : "No activity data is available.";
    view.chart.append(empty);
    return;
  }

  const maximum = Math.max(1, ...periods.map((item) => item.commit_count));
  const axisLabel = document.createElement("span");
  axisLabel.className = "chart-axis-label";
  axisLabel.textContent = `MAX ${maximum.toLocaleString()}`;
  view.axis.append(axisLabel);

  const markedLabels = new Set([
    0,
    Math.round((periods.length - 1) / 3),
    Math.round(((periods.length - 1) * 2) / 3),
    periods.length - 1
  ]);
  periods.forEach((item, index) => {
    const count = item.commit_count;
    const label = formatActivityPeriod(item.period_start, selectedActivityPeriod);
    const column = document.createElement("div");
    column.className = "activity-column";
    column.setAttribute("role", "listitem");
    column.setAttribute("aria-label", `${label}: ${count} commits`);
    column.title = `${label}: ${count} commits`;

    const track = document.createElement("div");
    track.className = "activity-bar-track";
    const bar = document.createElement("div");
    bar.className = `activity-bar${count === 0 ? " zero-bar" : ""}`;
    bar.style.height = `${count === 0 ? 2 : Math.max(5, (count / maximum) * 78)}px`;
    track.append(bar);

    const dateLabel = document.createElement("span");
    dateLabel.className = `activity-label${markedLabels.has(index) ? "" : " label-muted"}`;
    dateLabel.textContent = markedLabels.has(index)
      ? selectedActivityPeriod === "monthly"
        ? label.split(" ")[0]
        : label
      : "";
    column.append(track, dateLabel);
    view.chart.append(column);
  });

  const firstDate = showDate(periods[0].period_start, { year: "numeric" });
  const lastDate = showDate(periods[periods.length - 1].period_start, { year: "numeric" });
  view.dateRange.textContent = `${firstDate} – ${lastDate}`;
}

function renderCadence() {
  const { periods } = getActivityWindows();
  const total = periods.reduce((sum, item) => sum + item.commit_count, 0);
  elements.cadencePeriod.textContent = selectedActivityPeriod === "weekly" ? "BY WEEK" : "BY MONTH";
  elements.cadencePeakLabel.textContent = `Peak ${selectedActivityPeriod === "weekly" ? "week" : "month"}`;
  if (!periods.length) {
    elements.cadenceAverage.textContent = "—";
    elements.cadencePeak.textContent = "No activity";
    return;
  }

  elements.cadenceAverage.textContent = (total / periods.length).toFixed(1);
  let peak = periods[0];
  periods.slice(1).forEach((item) => {
    if (item.commit_count > peak.commit_count) peak = item;
  });
  elements.cadencePeak.textContent = peak.commit_count
    ? `${peak.commit_count} · ${formatActivityPeriod(peak.period_start, selectedActivityPeriod)}`
    : "No activity";
}

function initials(name) {
  const words = displayName(name).split(/[\s-]+/).filter(Boolean);
  return words.slice(0, 2).map((word) => word[0].toUpperCase()).join("") || "?";
}

function renderContributors(contributors) {
  elements.topContributors.replaceChildren();
  const sorted = [...contributors].sort(
    (left, right) => (Number(right.commit_count) || 0) - (Number(left.commit_count) || 0)
  );
  const shown = contributorsExpanded ? sorted : sorted.slice(0, 3);
  elements.viewAllContributors.hidden = sorted.length <= 3;
  elements.viewAllContributors.textContent = contributorsExpanded ? "Show top 3 →" : "View all →";
  elements.viewAllContributors.setAttribute("aria-expanded", String(contributorsExpanded));

  if (shown.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "No contributor activity is available.";
    elements.topContributors.append(empty);
    return;
  }

  const maximum = Math.max(1, ...sorted.map((item) => Number(item.commit_count) || 0));
  shown.forEach((contributor) => {
    const name = displayName(contributor.name);
    const count = Math.max(0, Number(contributor.commit_count) || 0);
    const suppliedPercentage = Number(contributor.contribution_percentage);
    const percentage = Number.isFinite(suppliedPercentage)
      ? Math.min(100, Math.max(0, suppliedPercentage))
      : Number(activeTimelineData?.total_commits)
        ? (count / Number(activeTimelineData.total_commits)) * 100
        : 0;

    const row = document.createElement("div");
    row.className = "contributor-row";
    const avatar = document.createElement("span");
    avatar.className = "contributor-avatar";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = initials(name);

    const details = document.createElement("div");
    details.className = "contributor-details";
    const heading = document.createElement("div");
    heading.className = "contributor-heading";
    const nameNode = document.createElement("span");
    nameNode.className = "contributor-name";
    nameNode.textContent = name;
    const countNode = document.createElement("span");
    countNode.className = "contributor-count";
    countNode.textContent = `${count.toLocaleString()} commits`;
    heading.append(nameNode, countNode);

    const meter = document.createElement("div");
    meter.className = "contribution-track";
    meter.setAttribute("role", "img");
    meter.setAttribute("aria-label", `${percentage.toFixed(1)}% of commits`);
    const fill = document.createElement("span");
    fill.className = "contribution-fill";
    fill.style.width = `${(count / maximum) * 100}%`;
    meter.append(fill);
    const share = document.createElement("span");
    share.className = "contribution-share";
    share.textContent = `${percentage.toFixed(1)}%`;

    details.append(heading, meter);
    row.append(avatar, details, share);
    elements.topContributors.append(row);
  });
}

function commitHref(sha) {
  if (!currentRepositoryUrl || !sha) return null;
  return `${currentRepositoryUrl}/commit/${encodeURIComponent(sha)}`;
}

function renderCommits(commits) {
  elements.recentCommits.replaceChildren();
  const sorted = [...commits]
    .filter((commit) => commit && typeof commit === "object")
    .sort((left, right) => new Date(right.committed_at || 0) - new Date(left.committed_at || 0))
    .slice(0, 5);

  if (!sorted.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = Number(activeTimelineData?.total_commits) === 0
      ? "No commits in this repository yet."
      : "No recent commits are available.";
    elements.recentCommits.append(empty);
    return;
  }

  sorted.forEach((commit) => {
    const item = document.createElement("article");
    item.className = "commit-item";
    const topLine = document.createElement("div");
    topLine.className = "commit-message-line";
    const message = document.createElement("span");
    message.className = "commit-message";
    message.textContent = commit.message || "(no commit message)";
    const href = commitHref(commit.sha);
    if (href) {
      const link = document.createElement("a");
      link.className = "commit-link";
      link.href = href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.setAttribute("aria-label", `Open commit ${commit.sha} on GitHub`);
      link.textContent = "↗";
      topLine.append(message, link);
    } else {
      topLine.append(message);
    }

    const metadata = document.createElement("div");
    metadata.className = "commit-metadata";
    const author = document.createElement("span");
    author.textContent = displayName(commit.author);
    const date = document.createElement("time");
    date.textContent = showDate(commit.committed_at);
    if (commit.committed_at && !Number.isNaN(new Date(commit.committed_at).getTime())) {
      date.dateTime = new Date(commit.committed_at).toISOString();
    }
    const sha = document.createElement("code");
    sha.textContent = commit.sha ? String(commit.sha).slice(0, 7) : "";
    metadata.append(author, date, sha);
    item.append(topLine, metadata);
    elements.recentCommits.append(item);
  });
}

const insightIconShapes = {
  activity: [["path", { d: "M3 12h4l3-7 4 14 3-7h4" }]],
  contributors: [
    ["circle", { cx: "9", cy: "8", r: "3" }],
    ["path", { d: "M3.5 19v-1a5.5 5.5 0 0 1 11 0v1zM16 5.5a3 3 0 0 1 0 5.8M17 14a5 5 0 0 1 3.5 4.8" }]
  ],
  directory: [
    ["path", { d: "M3.5 7.5h7l2 2h8v9a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" }],
    ["path", { d: "M3.5 7.5v-2a2 2 0 0 1 2-2h4l2 2h5" }]
  ]
};

function createInsightIcon(type) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  (insightIconShapes[type] || []).forEach(([tagName, attributes]) => {
    const shape = document.createElementNS("http://www.w3.org/2000/svg", tagName);
    Object.entries(attributes).forEach(([name, value]) => shape.setAttribute(name, value));
    svg.append(shape);
  });
  return svg;
}

function addInsight(type, title, description, state = "") {
  const card = document.createElement("article");
  card.className = `insight-card${state ? ` ${state}` : ""}`;
  const icon = document.createElement("span");
  icon.className = "insight-icon";
  icon.append(createInsightIcon(type));
  const copy = document.createElement("div");
  copy.className = "insight-copy";
  const heading = document.createElement("h3");
  heading.textContent = title;
  const text = document.createElement("p");
  text.textContent = description;
  copy.append(heading, text);
  card.append(icon, copy);
  elements.insightList.append(card);
}

function renderInsights(insights) {
  elements.insightList.replaceChildren();
  if (!Array.isArray(insights) || insights.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "No repository insights are available.";
    elements.insightList.append(empty);
    return;
  }

  insights.forEach((insight) => {
    const id = String(insight.id || "");
    const type = id.includes("contributor")
      ? "contributors"
      : id.includes("directory")
        ? "directory"
        : "activity";
    const state = insight.confidence === "low"
      ? "muted"
      : insight.priority === "warning"
        ? "warning"
        : "";
    addInsight(
      type,
      insight.title || "Repository insight",
      insight.description || "No supporting explanation is available.",
      state
    );
  });
}

function renderTreeEmptyState(message) {
  const empty = document.createElement("p");
  empty.className = "empty-state";
  empty.textContent = message;
  elements.repositoryTree.replaceChildren(empty);
}

function renderTreeDetails() {
  const node = treeNodesById.get(selectedTreeNodeId);
  elements.treeDetailContent.replaceChildren();
  if (!node) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "Select a file or directory to inspect its activity.";
    elements.treeDetailContent.append(empty);
    return;
  }

  const title = document.createElement("h3");
  title.className = "tree-detail-title";
  title.textContent = node.path === "." ? "Repository root" : node.name;
  const path = document.createElement("code");
  path.className = "tree-detail-path";
  path.textContent = node.path;
  const details = document.createElement("dl");
  details.className = "tree-detail-grid";
  const addDetail = (label, value) => {
    const wrapper = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    description.textContent = value;
    wrapper.append(term, description);
    details.append(wrapper);
  };

  addDetail("Commits", Number(node.commits || 0).toLocaleString());
  addDetail(
    "Files modified",
    Number(node.type === "file" ? 1 : node.files_modified || 0).toLocaleString()
  );
  if (node.statistics_available && node.additions != null) {
    addDetail("Additions", Number(node.additions).toLocaleString());
    addDetail("Deletions", Number(node.deletions).toLocaleString());
    addDetail("Total churn", Number(node.churn).toLocaleString());
  } else if (node.statistics_available === false) {
    addDetail("Line statistics", "Unavailable for binary or incomplete history");
  }
  if (node.last_modified) addDetail("Last modified", showDate(node.last_modified));
  elements.treeDetailContent.append(title, path, details);
}

function renderTreeNodes() {
  clearTreeCollapseTimer();
  const previouslyRenderedIds = renderedTreeNodeIds;
  const previouslyExpandedIds = renderedExpandedTreeNodeIds;
  elements.repositoryTree.replaceChildren();
  treeRowElements = new Map();
  treeGroupElements = new Map();
  treeHasMoreVisibleNodes = false;
  const root = treeNodes.find((node) => node.parent_id == null && node.type === "directory");
  if (!root) {
    renderedTreeNodeIds = new Set();
    renderedExpandedTreeNodeIds = new Set();
    renderTreeEmptyState(EMPTY_TREE_MESSAGE);
    elements.treeShowMore.hidden = true;
    renderTreeDetails();
    return;
  }

  const activityCounts = treeNodes
    .map((node) => Number(node.commits) || 0)
    .filter((count) => count > 0)
    .sort((left, right) => left - right);
  const lowerActivity = activityCounts.length
    ? activityCounts[Math.floor((activityCounts.length - 1) / 3)]
    : 0;
  const upperActivity = activityCounts.length
    ? activityCounts[Math.floor(((activityCounts.length - 1) * 2) / 3)]
    : 0;
  let renderedCount = 0;

  const appendNode = (node, parent, depth) => {
    if (renderedCount >= treeVisibleLimit) {
      treeHasMoreVisibleNodes = true;
      return;
    }

    const children = treeChildrenByParent.get(node.id) || [];
    const isDirectory = node.type === "directory";
    const expanded = isDirectory && expandedTreeNodeIds.has(node.id);
    const row = document.createElement("div");
    row.className = `tree-row${previouslyRenderedIds.has(node.id) ? "" : " entering"}${node.id === selectedTreeNodeId ? " selected" : ""}`;
    row.dataset.nodeId = node.id;
    row.style.paddingInlineStart = `${Math.min(depth * 13, 65)}px`;
    row.setAttribute("role", "treeitem");
    row.setAttribute("aria-selected", String(node.id === selectedTreeNodeId));
    if (isDirectory) row.setAttribute("aria-expanded", String(expanded));

    const toggle = document.createElement("button");
    toggle.className = "tree-toggle";
    toggle.type = "button";
    toggle.textContent = expanded ? "⌄" : "›";
    toggle.disabled = !isDirectory || children.length === 0;
    toggle.setAttribute(
      "aria-label",
      `${expanded ? "Collapse" : "Expand"} ${node.name || "repository root"}`
    );
    if (isDirectory && children.length) {
      toggle.addEventListener("click", () => toggleTreeNode(node.id));
    }

    const select = document.createElement("button");
    select.className = "tree-node-button";
    select.type = "button";
    select.title = node.path;
    select.textContent = node.name || node.path;
    select.addEventListener("click", () => selectTreeNode(node.id));

    const activity = document.createElement("span");
    const count = Math.max(0, Number(node.commits) || 0);
    const level = count === 0
      ? "none"
      : count <= lowerActivity
        ? "low"
        : count <= upperActivity
          ? "moderate"
          : "high";
    activity.className = `tree-activity ${level}`;
    activity.textContent = count.toLocaleString();
    activity.setAttribute("aria-label", `${count} commits`);
    row.append(toggle, select, activity);
    parent.append(row);
    treeRowElements.set(node.id, row);
    renderedCount += 1;

    if (expanded && children.length) {
      const group = document.createElement("div");
      group.className = `tree-children${previouslyExpandedIds.has(node.id) ? "" : " entering"}`;
      group.setAttribute("role", "group");
      treeGroupElements.set(node.id, group);
      children.forEach((child) => appendNode(child, group, depth + 1));
      parent.append(group);
    }
  };

  appendNode(root, elements.repositoryTree, 0);
  renderedTreeNodeIds = new Set(treeRowElements.keys());
  renderedExpandedTreeNodeIds = new Set(expandedTreeNodeIds);
  elements.treeShowMore.hidden = !treeHasMoreVisibleNodes;
  renderTreeDetails();
}

function renderRepositoryTree(nodes, analysis) {
  treeNodes = Array.isArray(nodes)
    ? nodes.filter((node) => node && typeof node.id === "string")
    : [];
  treeNodesById = new Map(treeNodes.map((node) => [node.id, node]));
  treeChildrenByParent = new Map();
  renderedTreeNodeIds = new Set();
  renderedExpandedTreeNodeIds = new Set();
  treeNodes.forEach((node) => {
    if (!node.parent_id) return;
    const children = treeChildrenByParent.get(node.parent_id) || [];
    children.push(node);
    treeChildrenByParent.set(node.parent_id, children);
  });
  treeChildrenByParent.forEach((children) => {
    children.sort((left, right) => {
      if (left.type !== right.type) return left.type === "directory" ? -1 : 1;
      return String(left.name).localeCompare(String(right.name), undefined, { sensitivity: "base" });
    });
  });

  const root = treeNodes.find((node) => node.parent_id == null && node.type === "directory");
  expandedTreeNodeIds = new Set(root ? [root.id] : []);
  selectedTreeNodeId = root?.id || null;
  treeVisibleLimit = TREE_INITIAL_VISIBLE_LIMIT;
  const limitations = Array.isArray(analysis?.limitations)
    ? analysis.limitations.filter((item) =>
      /history analysis was limited|changed-file analysis stopped|change processing was bounded|repository tree output was limited/i.test(item)
    )
    : [];
  elements.treeTruncation.textContent = limitations.join(" ");
  elements.treeTruncation.hidden = limitations.length === 0;
  const hasNodes = treeNodes.length > 0;
  elements.treeExpandAll.disabled = !hasNodes;
  elements.treeCollapseAll.disabled = !hasNodes;
  elements.treeReset.disabled = !hasNodes;
  renderTreeNodes();
}

function selectTreeNode(nodeId) {
  if (!treeNodesById.has(nodeId)) return;
  selectedTreeNodeId = nodeId;
  treeRowElements.forEach((row, id) => {
    const selected = id === nodeId;
    row.classList.toggle("selected", selected);
    row.setAttribute("aria-selected", String(selected));
  });
  renderTreeDetails();
}

function toggleTreeNode(nodeId) {
  if (!treeNodesById.has(nodeId)) return;
  if (!expandedTreeNodeIds.has(nodeId)) {
    clearTreeCollapseTimer();
    expandedTreeNodeIds.add(nodeId);
    renderTreeNodes();
    return;
  }

  const group = treeGroupElements.get(nodeId);
  expandedTreeNodeIds.delete(nodeId);
  if (!group || globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
    renderTreeNodes();
    return;
  }
  group.classList.add("collapsing");
  const row = treeRowElements.get(nodeId);
  if (row) {
    row.setAttribute("aria-expanded", "false");
    row.children[0].textContent = "›";
  }
  clearTreeCollapseTimer();
  treeCollapseTimer = setTimeout(renderTreeNodes, 160);
}

function clearTreeCollapseTimer() {
  if (treeCollapseTimer !== null) clearTimeout(treeCollapseTimer);
  treeCollapseTimer = null;
}

function collapseTreeNodes(nextExpanded, onComplete) {
  const collapsingGroups = [...expandedTreeNodeIds]
    .filter((nodeId) => !nextExpanded.has(nodeId))
    .map((nodeId) => ({ nodeId, group: treeGroupElements.get(nodeId) }))
    .filter((entry) => entry.group);
  expandedTreeNodeIds = nextExpanded;
  if (
    !collapsingGroups.length ||
    globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches
  ) {
    renderTreeNodes();
    if (onComplete) onComplete();
    return;
  }
  collapsingGroups.forEach(({ nodeId, group }) => {
    group.classList.add("collapsing");
    const row = treeRowElements.get(nodeId);
    if (row) {
      row.setAttribute("aria-expanded", "false");
      row.children[0].textContent = "›";
    }
  });
  clearTreeCollapseTimer();
  treeCollapseTimer = setTimeout(() => {
    renderTreeNodes();
    if (onComplete) onComplete();
  }, 160);
}

function renderActiveDirectories(directories) {
  elements.activeDirectories.replaceChildren();
  const ordered = Array.isArray(directories)
    ? [...directories].sort(
      (left, right) => (Number(right.commits) || 0) - (Number(left.commits) || 0)
    ).slice(0, 5)
    : [];
  if (!ordered.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "No directory activity is available in the analyzed history.";
    elements.activeDirectories.append(empty);
    return;
  }

  const maximum = Math.max(1, ...ordered.map((item) => Number(item.commits) || 0));
  ordered.forEach((item) => {
    const row = document.createElement("article");
    row.className = "directory-activity-row";
    const icon = document.createElement("span");
    icon.className = "directory-row-icon";
    icon.append(createInsightIcon("directory"));
    const details = document.createElement("div");
    details.className = "directory-row-details";
    const path = document.createElement("code");
    path.textContent = item.directory_path;
    const metrics = document.createElement("span");
    metrics.textContent = `${Number(item.commits || 0).toLocaleString()} commits · ${Number(item.files_modified || 0).toLocaleString()} files`;
    const track = document.createElement("span");
    track.className = "directory-activity-track";
    const fill = document.createElement("span");
    fill.style.width = `${(Number(item.commits || 0) / maximum) * 100}%`;
    track.append(fill);
    details.append(path, metrics, track);
    row.append(icon, details);
    elements.activeDirectories.append(row);
  });
}

function renderActivityHeatmap() {
  elements.activityHeatmap.replaceChildren();
  const field = selectedActivityPeriod === "weekly" ? "weekly_activity" : "monthly_activity";
  const limit = selectedActivityPeriod === "weekly" ? HEATMAP_WEEK_COUNT : HEATMAP_MONTH_COUNT;
  const periods = Array.isArray(activeTimelineData?.[field])
    ? activeTimelineData[field].slice(-limit)
    : [];
  elements.heatmapEmpty.hidden = periods.length > 0;
  if (!periods.length) {
    elements.heatmapDateRange.textContent = "No activity data";
    return;
  }

  const maximum = Math.max(1, ...periods.map((item) => Number(item.commit_count) || 0));
  periods.forEach((item) => {
    const count = Math.max(0, Number(item.commit_count) || 0);
    const label = formatActivityPeriod(item.period_start, selectedActivityPeriod);
    const level = count === 0 ? 0 : Math.max(1, Math.ceil((count / maximum) * 4));
    const cell = document.createElement("span");
    cell.className = `heatmap-cell level-${level}`;
    cell.title = `${label}: ${count.toLocaleString()} commits`;
    cell.setAttribute("role", "listitem");
    cell.setAttribute("aria-label", `${label}: ${count.toLocaleString()} commits`);
    elements.activityHeatmap.append(cell);
  });
  const firstDate = showDate(periods[0].period_start, { year: "numeric" });
  const lastDate = showDate(periods[periods.length - 1].period_start, { year: "numeric" });
  elements.heatmapDateRange.textContent = `${firstDate} – ${lastDate}`;
}

function stopDependencyGraph() {
  if (dependencyRenderTimer !== null) clearTimeout(dependencyRenderTimer);
  dependencyRenderTimer = null;
  dependencyResizeObserver?.disconnect();
  dependencyResizeObserver = null;
  if (dependencyResizeHandler) {
    globalThis.removeEventListener?.("resize", dependencyResizeHandler);
    dependencyResizeHandler = null;
  }
  if (dependencySimulation) dependencySimulation.stop();
  if (dependencySvgSelection) dependencySvgSelection.on(".zoom", null);
  dependencyNodeLayer?.childNodes.forEach((circle) => {
    globalThis.d3?.select(circle).on(".drag", null);
  });
  dependencySimulation = null;
  dependencyLinkForce = null;
  dependencySvgSelection = null;
  dependencyZoomBehavior = null;
  dependencyViewport = null;
  dependencyClusterLayer = null;
  dependencyEdgeLayer = null;
  dependencyNodeLayer = null;
  dependencyLabelLayer = null;
  dependencyRenderedNodes = [];
  dependencyRenderedEdges = [];
  elements.dependencyGraph.replaceChildren();
}

function clearDependencyGraphState() {
  stopDependencyGraph();
  dependencyNodes = [];
  dependencyEdges = [];
  selectedDependencyNodeId = null;
}

function setDependencyStatus(message, kind = "") {
  elements.dependencyStatus.textContent = message;
  elements.dependencyStatus.className = `dependency-status${kind ? ` ${kind}` : ""}`;
}

function addGraphOption(select, value, label) {
  const option = document.createElement("option");
  option.value = value;
  option.textContent = label;
  select.append(option);
}

function renderDependencyWarnings(data) {
  elements.dependencyWarnings.replaceChildren();
  const warnings = Array.isArray(data?.warnings) ? data.warnings : [];
  const limitations = Array.isArray(data?.analysis?.limitations)
    ? data.analysis.limitations
    : [];
  const messages = [...warnings, ...(data?.analysis?.is_truncated ? limitations.slice(-1) : [])]
    .filter((message) => typeof message === "string")
    .slice(0, 5);
  elements.dependencyWarnings.hidden = messages.length === 0;
  messages.forEach((message) => {
    const item = document.createElement("p");
    item.textContent = message;
    elements.dependencyWarnings.append(item);
  });
}

function renderDependencyAnalysis(data) {
  activeDependencyData = data;
  dependencyNodes = Array.isArray(data?.nodes)
    ? data.nodes.filter((node) => node && typeof node.id === "string").map((node) => ({ ...node }))
    : [];
  dependencyEdges = Array.isArray(data?.edges)
    ? data.edges.filter((edge) =>
      edge && typeof edge.source_id === "string" && typeof edge.target_id === "string"
    )
    : [];
  selectedDependencyNodeId = null;
  elements.dependencyNodeCount.textContent = `${Number(data?.metrics?.node_count ?? dependencyNodes.length).toLocaleString()} files`;
  const resolvedImportCount = data?.metrics?.import_count
    ?? dependencyEdges.reduce((total, edge) => total + (Number(edge.import_count) || 0), 0);
  elements.dependencyEdgeCount.textContent = `${Number(resolvedImportCount).toLocaleString()} imports`;
  elements.dependencyCycleCount.textContent = `${Number(data?.metrics?.circular_component_count || 0).toLocaleString()} cycles`;

  elements.dependencyFolderFilter.replaceChildren();
  addGraphOption(elements.dependencyFolderFilter, "", "All folders");
  [...new Set(dependencyNodes.map((node) => node.folder || "(root)"))]
    .sort((left, right) => left.localeCompare(right))
    .slice(0, 200)
    .forEach((folder) => addGraphOption(elements.dependencyFolderFilter, folder, folder));
  elements.dependencyLanguageFilter.replaceChildren();
  addGraphOption(elements.dependencyLanguageFilter, "", "All languages");
  [...new Set(dependencyNodes.map((node) => node.language).filter(Boolean))]
    .sort()
    .forEach((language) => addGraphOption(elements.dependencyLanguageFilter, language, language));
  elements.dependencySearch.value = "";
  elements.dependencySearch.disabled = dependencyNodes.length === 0;
  elements.dependencyFolderFilter.disabled = dependencyNodes.length === 0;
  elements.dependencyLanguageFilter.disabled = dependencyNodes.length === 0;
  elements.dependencyReset.disabled = dependencyNodes.length === 0;
  elements.dependencyEmpty.hidden = dependencyNodes.length > 0;
  elements.dependencyEmpty.textContent = dependencyNodes.length
    ? "No files match the selected search and filters."
    : "No supported tracked source files were found in this repository.";
  elements.dependencyDetails.replaceChildren();
  const emptyDetail = document.createElement("p");
  emptyDetail.className = "empty-state";
  emptyDetail.textContent = "Select a graph node to inspect its imports and dependents.";
  elements.dependencyDetails.append(emptyDetail);
  renderDependencyWarnings(data);

  if (data?.analysis?.is_truncated) {
    const bounds = Array.isArray(data.analysis.truncation_reasons)
      ? data.analysis.truncation_reasons.join(", ")
      : "configured limits";
    setDependencyStatus(`Partial analysis: graph output was bounded (${bounds}).`, "warning");
  } else if (dependencyNodes.length && dependencyEdges.length === 0) {
    setDependencyStatus("Source files were parsed, but no internal static imports were resolved.", "muted");
  } else if (dependencyNodes.length) {
    setDependencyStatus("Showing static imports resolved to tracked source files.", "success");
  } else {
    setDependencyStatus("No supported tracked source files are available.", "muted");
  }

  if (activeTabName === "architecture" && dependencyNodes.length) {
    renderDependencyGraph();
  } else {
    stopDependencyGraph();
  }
}

function dependencyRadius(node) {
  return 5 + Math.min(9, Math.sqrt(Number(node.fan_in) || 0) * 2);
}

function dependencyFolderColor(folder) {
  const palette = globalThis.d3?.schemeTableau10 || [
    "#8b74cc", "#54a99b", "#d18b52", "#6389c5", "#bc6d88",
    "#7c9a5d", "#a77ac4", "#bcaa5c", "#5d9bb4", "#c17755"
  ];
  let hash = 0;
  for (let index = 0; index < folder.length; index += 1) {
    hash = (hash * 31 + folder.charCodeAt(index)) | 0;
  }
  return palette[Math.abs(hash) % palette.length];
}

function createSvgElement(tagName, attributes = {}) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tagName);
  Object.entries(attributes).forEach(([name, value]) => element.setAttribute(name, String(value)));
  return element;
}

function resizeDependencyGraph() {
  if (
    !dependencySimulation ||
    typeof elements.dependencyGraph.getBoundingClientRect !== "function"
  ) {
    return;
  }

  const { width, height } = elements.dependencyGraph.getBoundingClientRect();
  if (width <= 0 || height <= 0) return;

  const graphWidth = Math.round(width);
  const graphHeight = Math.round(height);
  elements.dependencyGraph.setAttribute("viewBox", `0 0 ${graphWidth} ${graphHeight}`);
  dependencySimulation.force(
    "center",
    globalThis.d3.forceCenter(graphWidth / 2, graphHeight / 2)
  );
  dependencySimulation.alpha(0.35).restart();
}

function createDependencyGraphSurface() {
  const d3 = globalThis.d3;
  if (!d3 || typeof d3.forceSimulation !== "function") {
    setDependencyStatus("D3.js could not be loaded. Reload the Chronos extension.", "error");
    return false;
  }

  elements.dependencyGraph.replaceChildren();
  const defs = createSvgElement("defs");
  const marker = createSvgElement("marker", {
    id: "dependency-arrow",
    markerWidth: 7,
    markerHeight: 7,
    refX: 7,
    refY: 3.5,
    orient: "auto",
    markerUnits: "strokeWidth",
    viewBox: "0 0 7 7"
  });
  marker.append(createSvgElement("path", { d: "M0,0 L7,3.5 L0,7 Z", class: "dependency-arrowhead" }));
  defs.append(marker);
  elements.dependencyGraph.append(defs);

  dependencyViewport = createSvgElement("g", { class: "dependency-viewport" });
  dependencyClusterLayer = createSvgElement("g", { class: "dependency-clusters" });
  dependencyEdgeLayer = createSvgElement("g", { class: "dependency-edges" });
  dependencyNodeLayer = createSvgElement("g", { class: "dependency-nodes" });
  dependencyLabelLayer = createSvgElement("g", { class: "dependency-labels" });
  dependencyViewport.append(
    dependencyClusterLayer,
    dependencyEdgeLayer,
    dependencyNodeLayer,
    dependencyLabelLayer
  );
  elements.dependencyGraph.append(dependencyViewport);

  dependencyLinkForce = d3.forceLink([])
    .id((node) => node.id)
    .distance(58)
    .strength(0.35);
  dependencySimulation = d3.forceSimulation([])
    .force("link", dependencyLinkForce)
    .force("charge", d3.forceManyBody().strength(-115))
    .force("center", d3.forceCenter(320, 300))
    .force("collide", d3.forceCollide().radius((node) => dependencyRadius(node) + 7))
    .on("tick", updateDependencyGraphPositions)
    .stop();

  dependencySvgSelection = d3.select(elements.dependencyGraph);
  dependencyZoomBehavior = d3.zoom()
    .scaleExtent([0.35, 4])
    .on("zoom", (event) => {
      dependencyViewport.setAttribute("transform", event.transform.toString());
      updateDependencyLabels(event.transform.k);
    });
  dependencySvgSelection.call(dependencyZoomBehavior);
  if (typeof globalThis.ResizeObserver === "function") {
    dependencyResizeObserver = new globalThis.ResizeObserver(resizeDependencyGraph);
    dependencyResizeObserver.observe(elements.dependencyGraph);
  } else if (typeof globalThis.addEventListener === "function") {
    dependencyResizeHandler = resizeDependencyGraph;
    globalThis.addEventListener("resize", dependencyResizeHandler);
  }
  resizeDependencyGraph();
  return true;
}

function graphHullPath(nodes) {
  const points = [];
  nodes.forEach((node) => {
    if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) return;
    const radius = dependencyRadius(node) + 13;
    for (let index = 0; index < 8; index += 1) {
      const angle = (Math.PI * 2 * index) / 8;
      points.push([node.x + Math.cos(angle) * radius, node.y + Math.sin(angle) * radius]);
    }
  });
  const hull = globalThis.d3?.polygonHull?.(points);
  if (!hull || hull.length < 3) return "";
  return `M${hull.map((point) => `${point[0]},${point[1]}`).join("L")}Z`;
}

function updateDependencyLabels(scale = 1) {
  const showAll = scale >= 1.35 && dependencyRenderedNodes.length <= 75;
  dependencyLabelLayer?.childNodes.forEach((label) => {
    const visible = showAll || label.dataset.nodeId === selectedDependencyNodeId;
    label.setAttribute("opacity", visible ? "1" : "0");
  });
}

function decorateDependencyGraph() {
  const selectedNode = dependencyNodes.find((node) => node.id === selectedDependencyNodeId);
  const dependencies = new Set(
    dependencyEdges.filter((edge) => edge.source_id === selectedDependencyNodeId).map((edge) => edge.target_id)
  );
  const dependents = new Set(
    dependencyEdges.filter((edge) => edge.target_id === selectedDependencyNodeId).map((edge) => edge.source_id)
  );
  const neighbors = new Set([...dependencies, ...dependents]);

  dependencyNodeLayer?.childNodes.forEach((circle) => {
    const nodeId = circle.dataset.nodeId;
    circle.classList.toggle("selected", nodeId === selectedDependencyNodeId);
    circle.classList.toggle("related", neighbors.has(nodeId));
    circle.classList.toggle("dimmed", Boolean(selectedNode) && nodeId !== selectedNode.id && !neighbors.has(nodeId));
  });
  dependencyEdgeLayer?.childNodes.forEach((line) => {
    const source = line.dataset.sourceId;
    const target = line.dataset.targetId;
    line.classList.toggle("dependency-edge-active", source === selectedDependencyNodeId);
    line.classList.toggle("dependent-edge-active", target === selectedDependencyNodeId);
    line.classList.toggle(
      "dependency-edge-dimmed",
      Boolean(selectedNode) && source !== selectedNode.id && target !== selectedNode.id
    );
    line.classList.toggle("dependency-edge-cycle", line.dataset.cycle === "true");
  });
  updateDependencyLabels();
}

function selectDependencyNode(nodeId) {
  if (!dependencyNodes.some((node) => node.id === nodeId)) return;
  selectedDependencyNodeId = nodeId;
  const node = dependencyNodes.find((candidate) => candidate.id === nodeId);
  const outgoing = dependencyEdges.filter((edge) => edge.source_id === nodeId);
  const incoming = dependencyEdges.filter((edge) => edge.target_id === nodeId);
  elements.dependencyDetails.replaceChildren();

  const heading = document.createElement("h3");
  heading.className = "dependency-detail-title";
  heading.textContent = node.name;
  const path = document.createElement("code");
  path.className = "dependency-detail-path";
  path.textContent = node.path;
  const stats = document.createElement("dl");
  stats.className = "dependency-detail-grid";
  [
    ["Language", node.language],
    ["Folder", node.folder || "(root)"],
    ["Fan-in", Number(node.fan_in || 0).toLocaleString()],
    ["Fan-out", Number(node.fan_out || 0).toLocaleString()],
    ["Dependency impact", Number(node.dependency_impact || 0).toLocaleString()]
  ].forEach(([label, value]) => {
    const item = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    description.textContent = value;
    item.append(term, description);
    stats.append(item);
  });
  elements.dependencyDetails.append(heading, path, stats);

  if (node.in_cycle) {
    const cycle = document.createElement("p");
    cycle.className = "dependency-cycle-note";
    cycle.textContent = `Circular dependency detected (${node.cycle_id}).`;
    elements.dependencyDetails.append(cycle);
  }

  const appendRelated = (title, items, pathField) => {
    const section = document.createElement("div");
    section.className = "dependency-related";
    const label = document.createElement("h4");
    label.textContent = `${title} (${items.length})`;
    const list = document.createElement("ul");
    items.slice(0, 12).forEach((edge) => {
      const targetId = pathField === "target_id" ? edge.target_id : edge.source_id;
      const target = dependencyNodes.find((candidate) => candidate.id === targetId);
      if (!target) return;
      const row = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = target.path;
      button.title = `Select ${target.path}`;
      button.addEventListener("click", () => selectDependencyNode(target.id));
      row.append(button);
      list.append(row);
    });
    if (items.length > 12) {
      const more = document.createElement("li");
      more.className = "dependency-more";
      more.textContent = `and ${items.length - 12} more`;
      list.append(more);
    }
    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "None found.";
      section.append(label, empty);
    } else {
      section.append(label, list);
    }
    elements.dependencyDetails.append(section);
  };
  appendRelated("Dependencies (imports)", outgoing, "target_id");
  appendRelated("Dependents (import this file)", incoming, "source_id");
  decorateDependencyGraph();
}

function drawDependencyElements(nodes, links) {
  dependencyClusterLayer.replaceChildren();
  dependencyEdgeLayer.replaceChildren();
  dependencyNodeLayer.replaceChildren();
  dependencyLabelLayer.replaceChildren();
  const groups = new Map();
  nodes.forEach((node) => {
    const folder = node.folder || "(root)";
    const group = groups.get(folder) || [];
    group.push(node);
    groups.set(folder, group);
  });
  groups.forEach((group, folder) => {
    const hull = createSvgElement("path", {
      class: "dependency-cluster",
      "data-folder": folder,
      fill: dependencyFolderColor(folder),
      stroke: dependencyFolderColor(folder)
    });
    dependencyClusterLayer.append(hull);
  });

  links.forEach((edge) => {
    const line = createSvgElement("line", {
      class: "dependency-edge",
      "data-source-id": edge.source_id,
      "data-target-id": edge.target_id,
      "data-cycle": String(Boolean(
        nodes.find((node) => node.id === edge.source_id)?.cycle_id &&
        nodes.find((node) => node.id === edge.source_id)?.cycle_id ===
        nodes.find((node) => node.id === edge.target_id)?.cycle_id
      )),
      "marker-end": "url(#dependency-arrow)"
    });
    const title = createSvgElement("title");
    title.textContent = `${edge.source_id.slice(5)} imports ${edge.target_id.slice(5)} (${edge.import_count} static import${edge.import_count === 1 ? "" : "s"})`;
    line.append(title);
    dependencyEdgeLayer.append(line);
    dependencyRenderedEdges.push({ edge, element: line });
  });

  const drag = globalThis.d3.drag()
    .on("start", (event, node) => {
      if (!event.active) dependencySimulation.alphaTarget(0.25).restart();
      node.fx = node.x;
      node.fy = node.y;
    })
    .on("drag", (event, node) => {
      node.fx = event.x;
      node.fy = event.y;
    })
    .on("end", (event, node) => {
      if (!event.active) dependencySimulation.alphaTarget(0);
      node.fx = null;
      node.fy = null;
    });

  nodes.forEach((node) => {
    const circle = createSvgElement("circle", {
      class: `dependency-node${node.in_cycle ? " circular" : ""}`,
      "data-node-id": node.id,
      role: "button",
      tabindex: 0,
      "aria-label": `${node.path}, fan-in ${node.fan_in}, fan-out ${node.fan_out}${node.in_cycle ? ", circular dependency" : ""}`,
      r: dependencyRadius(node),
      fill: dependencyFolderColor(node.folder || "(root)")
    });
    circle.addEventListener("click", (event) => {
      event.stopPropagation();
      selectDependencyNode(node.id);
    });
    circle.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectDependencyNode(node.id);
      }
    });
    const title = createSvgElement("title");
    title.textContent = `${node.path} | fan-in ${node.fan_in} | fan-out ${node.fan_out}${node.in_cycle ? " | circular dependency" : ""}`;
    circle.append(title);
    dependencyNodeLayer.append(circle);
    dependencyRenderedNodes.push({ node, element: circle });
    globalThis.d3.select(circle).call(drag);

    const label = createSvgElement("text", {
      class: "dependency-node-label",
      "data-node-id": node.id,
      opacity: "0"
    });
    label.textContent = node.name;
    dependencyLabelLayer.append(label);
  });
  updateDependencyLabels();
  decorateDependencyGraph();
}

function updateDependencyGraphPositions() {
  if (!dependencySimulation) return;
  const nodesById = new Map(
    dependencyRenderedNodes.map(({ node }) => [node.id, node])
  );
  const groupMap = new Map();
  dependencyRenderedNodes.forEach(({ node }) => {
    const folder = node.folder || "(root)";
    const nodes = groupMap.get(folder) || [];
    nodes.push(node);
    groupMap.set(folder, nodes);
  });
  dependencyClusterLayer?.childNodes.forEach((hull) => {
    hull.setAttribute("d", graphHullPath(groupMap.get(hull.dataset.folder) || []));
  });
  dependencyRenderedEdges.forEach(({ edge, element }) => {
    const source = typeof edge.source === "object"
      ? edge.source
      : nodesById.get(edge.source_id);
    const target = typeof edge.target === "object"
      ? edge.target
      : nodesById.get(edge.target_id);
    if (!source || !target) return;
    element.setAttribute("x1", source.x);
    element.setAttribute("y1", source.y);
    element.setAttribute("x2", target.x);
    element.setAttribute("y2", target.y);
  });
  dependencyRenderedNodes.forEach(({ node, element }) => {
    element.setAttribute("cx", node.x);
    element.setAttribute("cy", node.y);
  });
  dependencyLabelLayer?.childNodes.forEach((label) => {
    const node = nodesById.get(label.dataset.nodeId);
    if (!node) return;
    label.setAttribute("x", Number(node.x) + dependencyRadius(node) + 3);
    label.setAttribute("y", Number(node.y) + 3);
  });
}

function renderDependencyGraph() {
  if (!activeDependencyData || activeTabName !== "architecture") return;
  if (!dependencySimulation && !createDependencyGraphSurface()) return;

  const query = String(elements.dependencySearch.value || "").trim().toLocaleLowerCase();
  const folder = elements.dependencyFolderFilter.value || "";
  const language = elements.dependencyLanguageFilter.value || "";
  const matchingNodes = dependencyNodes.filter((node) =>
    (!query || `${node.path} ${node.name}`.toLocaleLowerCase().includes(query)) &&
    (!folder || node.folder === folder) &&
    (!language || node.language === language)
  );
  const visibleNodes = matchingNodes.slice(0, DEPENDENCY_RENDER_NODE_LIMIT);
  const visibleIds = new Set(visibleNodes.map((node) => node.id));
  const visibleEdges = dependencyEdges
    .filter((edge) => visibleIds.has(edge.source_id) && visibleIds.has(edge.target_id))
    .slice(0, DEPENDENCY_RENDER_EDGE_LIMIT)
    .map((edge) => ({ ...edge, source: edge.source_id, target: edge.target_id }));

  dependencyRenderedNodes = [];
  dependencyRenderedEdges = [];
  elements.dependencyEmpty.hidden = visibleNodes.length > 0;
  if (!visibleNodes.length) {
    elements.dependencyEmpty.textContent = dependencyNodes.length
      ? "No files match the selected search and filters."
      : "No supported tracked source files were found in this repository.";
    dependencySimulation.nodes([]);
    dependencyLinkForce.links([]);
    dependencySimulation.stop();
    dependencyClusterLayer.replaceChildren();
    dependencyEdgeLayer.replaceChildren();
    dependencyNodeLayer.replaceChildren();
    dependencyLabelLayer.replaceChildren();
    setDependencyStatus(
      dependencyNodes.length ? "No files match these filters." : "No source files to display.",
      "muted"
    );
    return;
  }

  const matchingIds = new Set(matchingNodes.map((node) => node.id));
  const matchingEdgeCount = dependencyEdges.filter(
    (edge) => matchingIds.has(edge.source_id) && matchingIds.has(edge.target_id)
  ).length;
  if (visibleNodes.length < matchingNodes.length || visibleEdges.length < matchingEdgeCount) {
    const partialPrefix = activeDependencyData.analysis?.is_truncated
      ? "Repository analysis is partial. "
      : "";
    setDependencyStatus(
      `${partialPrefix}Showing ${visibleNodes.length.toLocaleString()} files and ${visibleEdges.length.toLocaleString()} connections at a time; use search and filters to explore the bounded graph.`,
      "warning"
    );
  } else if (!activeDependencyData.analysis?.is_truncated) {
    setDependencyStatus(
      visibleEdges.length
        ? "Showing static imports resolved to tracked source files."
        : "Source files were parsed, but no internal static imports were resolved.",
      visibleEdges.length ? "success" : "muted"
    );
  }

  dependencySimulation.nodes(visibleNodes);
  dependencyLinkForce.links(visibleEdges);
  drawDependencyElements(visibleNodes, visibleEdges);

  if (globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
    dependencySimulation.stop();
    dependencySimulation.tick(140);
    updateDependencyGraphPositions();
  } else {
    dependencySimulation.alpha(0.65).restart();
  }
  if (selectedDependencyNodeId && visibleIds.has(selectedDependencyNodeId)) {
    decorateDependencyGraph();
  } else {
    selectedDependencyNodeId = null;
    elements.dependencyDetails.replaceChildren();
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "Select a graph node to inspect its imports and dependents.";
    elements.dependencyDetails.append(empty);
  }
}

function resetDependencyGraph() {
  elements.dependencySearch.value = "";
  elements.dependencyFolderFilter.value = "";
  elements.dependencyLanguageFilter.value = "";
  selectedDependencyNodeId = null;
  dependencyNodes.forEach((node) => {
    node.x = undefined;
    node.y = undefined;
    node.fx = null;
    node.fy = null;
  });
  if (dependencySvgSelection && dependencyZoomBehavior && globalThis.d3?.zoomIdentity) {
    dependencySvgSelection.call(
      dependencyZoomBehavior.transform,
      globalThis.d3.zoomIdentity
    );
  }
  renderDependencyGraph();
}

function renderTimeline(data) {
  activeIntelligenceData = data;
  activeTimelineData = data.timeline && typeof data.timeline === "object"
    ? data.timeline
    : null;
  if (!activeTimelineData) throw new Error("Repository intelligence response was incomplete.");
  const contributors = Array.isArray(activeTimelineData.contributor_activity)
    ? activeTimelineData.contributor_activity
    : [];
  const commits = Array.isArray(activeTimelineData.commit_history)
    ? activeTimelineData.commit_history
    : [];
  elements.statCommits.textContent = (Number(activeTimelineData.total_commits) || 0).toLocaleString();
  elements.statContributors.textContent = (Number(activeTimelineData.contributor_count ?? contributors.length) || 0).toLocaleString();
  elements.statBranches.textContent = activeTimelineData.branch_count == null ? "—" : (Number(activeTimelineData.branch_count) || 0).toLocaleString();
  elements.statFiles.textContent = activeTimelineData.tracked_file_count == null ? "—" : (Number(activeTimelineData.tracked_file_count) || 0).toLocaleString();

  const branch = currentRepository.branch || activeTimelineData.default_branch || "";
  elements.branchBadge.classList.toggle("hidden", !branch);
  elements.branchName.textContent = branch || "—";
  const historyBranch = branch ? `/commits/${encodeURIComponent(branch)}` : "/commits";
  elements.viewHistory.href = `${currentRepositoryUrl}${historyBranch}`;
  elements.viewHistory.hidden = false;

  chartViews.forEach(renderChart);
  renderCadence();
  renderContributors(contributors);
  renderCommits(commits);
  renderInsights(data.insights);
  renderActiveDirectories(data.directories);
  renderRepositoryTree(data.repository_tree, data.analysis);
  renderActivityHeatmap();
}

function setSelectedPeriod(period) {
  selectedActivityPeriod = period;
  periodButtons.forEach((button) => {
    const selected = button.dataset.period === period;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  });
  if (activeTimelineData) {
    chartViews.forEach(renderChart);
    renderCadence();
    renderInsights(activeIntelligenceData?.insights);
    renderActivityHeatmap();
  }
}

function errorMessageForStatus(status, operation = "create") {
  if (status === 404 && operation !== "create") {
    return "This analysis job expired or is no longer available. Refresh the repository to try again.";
  }
  if (status === 404) return "Repository not found or it is not publicly accessible.";
  if (status === 422 || status === 400) return "The repository could not be analyzed. Check the GitHub repository URL and try again.";
  if (status === 413) return "This repository exceeds Chronos’ configured analysis limits.";
  if (status === 409) return "The analysis did not complete. Refresh the repository to try again.";
  if (status === 410) return "This analysis is no longer available. Refresh the repository to try again.";
  if (status === 429) return "Chronos request limit reached. Try again later.";
  if (status === 503) return "Chronos is temporarily unavailable or its analysis queue is full. Try again shortly.";
  if (status >= 500) return "Chronos could not analyze this repository. Please try again later.";
  return "The repository could not be analyzed. Please try again.";
}

function invalidApiResponse(message) {
  const error = new Error(message);
  error.name = "InvalidApiResponse";
  return error;
}

async function readJsonResponse(response, operation, expectedStatuses) {
  if (!response.ok) {
    throw new Error(errorMessageForStatus(response.status, operation));
  }
  if (!expectedStatuses.includes(response.status)) {
    throw invalidApiResponse("Chronos returned an unexpected response. Refresh and try again.");
  }
  try {
    return await response.json();
  } catch {
    throw invalidApiResponse("Chronos returned unreadable data. Refresh and try again.");
  }
}

async function fetchWithTimeout(url, options, timeoutMs = API_REQUEST_TIMEOUT_MS) {
  const controller = new AbortController();
  const parentSignal = options.signal;
  let requestTimedOut = false;
  const abortFromParent = () => controller.abort();
  if (parentSignal?.aborted) controller.abort();
  else parentSignal?.addEventListener("abort", abortFromParent, { once: true });

  const timeoutId = setTimeout(() => {
    requestTimedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } catch (error) {
    if (requestTimedOut) {
      const timeoutError = new Error("Chronos API request timed out. Try again.");
      timeoutError.name = "TimeoutError";
      throw timeoutError;
    }
    throw error;
  } finally {
    clearTimeout(timeoutId);
    parentSignal?.removeEventListener("abort", abortFromParent);
  }
}

function analysisJobMessage(job) {
  if (job.status === "queued") return "Queued for analysis…";
  if (job.status === "cloning") return "Cloning public repository…";
  if (job.status === "analyzing") return "Analyzing repository history and source…";
  if (job.status === "cancelled") return "Analysis was cancelled.";
  if (job.status === "failed") return job.message || "Repository analysis failed.";
  return "Analysis completed.";
}

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validateAnalysisJob(job, repository, expectedJobId = null) {
  if (
    !isRecord(job) ||
    typeof job.job_id !== "string" ||
    !ANALYSIS_JOB_ID_PATTERN.test(job.job_id) ||
    (expectedJobId !== null && job.job_id !== expectedJobId) ||
    !ANALYSIS_JOB_STATUSES.has(job.status) ||
    job.repository !== `${repository.owner}/${repository.repository}` ||
    typeof job.message !== "string" ||
    (job.error !== undefined && job.error !== null && typeof job.error !== "string") ||
    (job.cached !== undefined && typeof job.cached !== "boolean") ||
    (job.deduplicated !== undefined && typeof job.deduplicated !== "boolean")
  ) {
    throw invalidApiResponse("Chronos returned an invalid analysis job. Refresh and try again.");
  }
  return job;
}

function validateAnalysisResult(data, repository) {
  const intelligence = data?.intelligence;
  const timeline = intelligence?.timeline;
  if (
    !isRecord(data) ||
    data.owner !== repository.owner ||
    data.repository !== repository.repository ||
    !isRecord(data.analysis) ||
    !isRecord(data.coverage) ||
    !isRecord(data.metrics) ||
    !Array.isArray(data.nodes) ||
    !Array.isArray(data.edges) ||
    !Array.isArray(data.warnings) ||
    !isRecord(intelligence) ||
    intelligence.owner !== repository.owner ||
    intelligence.repository !== repository.repository ||
    !Array.isArray(intelligence.directories) ||
    !Array.isArray(intelligence.repository_tree) ||
    !Array.isArray(intelligence.insights) ||
    !isRecord(timeline) ||
    !Array.isArray(timeline.weekly_activity) ||
    !Array.isArray(timeline.monthly_activity) ||
    !Array.isArray(timeline.contributor_activity) ||
    !Array.isArray(timeline.commit_history)
  ) {
    throw invalidApiResponse("Chronos returned an incomplete or mismatched repository result. Refresh and try again.");
  }
  return data;
}

function waitForAnalysisPoll(delayMs, signal) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, delayMs);
    const onAbort = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      reject(new DOMException("Analysis request was cancelled.", "AbortError"));
    };
    if (signal.aborted) onAbort();
    else signal.addEventListener("abort", onAbort, { once: true });
  });
}

async function loadRepository() {
  const repository = currentRepository;
  if (!repository) return;

  if (activeRequestController) activeRequestController.abort();
  const controller = new AbortController();
  activeRequestController = controller;
  const version = ++requestVersion;
  setSyncState("loading", "Connecting");
  setRepositoryControls(true);
  elements.refreshButton.disabled = true;
  setBanner("Connecting to Chronos…", "loading");
  setDependencyStatus("Analyzing tracked source imports…");

  let timedOut = false;
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, JOB_ANALYSIS_TIMEOUT_MS);

  try {
    const owner = encodeURIComponent(repository.owner);
    const name = encodeURIComponent(repository.repository);
    const createResponse = await fetchWithTimeout(
      `${API_BASE}/api/v1/analysis-jobs`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ owner: repository.owner, repository: repository.repository }),
        signal: controller.signal
      }
    );
    const job = validateAnalysisJob(
      await readJsonResponse(createResponse, "create", [200, 202]),
      repository
    );
    if (version !== requestVersion || currentRepositoryUrl !== repository.url) return;

    if (job.cached) setBanner("Cached analysis available. Loading results…", "loading");
    else setBanner(analysisJobMessage(job), "loading");
    const startedAt = Date.now();
    let pollDelay = JOB_POLL_INITIAL_MS;
    let jobStatus = job;
    while (!["completed", "failed", "cancelled"].includes(jobStatus.status)) {
      if (Date.now() - startedAt >= JOB_ANALYSIS_TIMEOUT_MS) {
        timedOut = true;
        throw new Error("Analysis timed out. Try again later.");
      }
      await waitForAnalysisPoll(pollDelay, controller.signal);
      const statusResponse = await fetchWithTimeout(
        `${API_BASE}/api/v1/analysis-jobs/${encodeURIComponent(job.job_id)}`,
        { signal: controller.signal }
      );
      jobStatus = validateAnalysisJob(
        await readJsonResponse(statusResponse, "job", [200]),
        repository,
        job.job_id
      );
      if (version !== requestVersion || currentRepositoryUrl !== repository.url) return;
      setBanner(analysisJobMessage(jobStatus), "loading");
      pollDelay = Math.min(JOB_POLL_MAX_MS, Math.round(pollDelay * 1.5));
    }

    if (jobStatus.status !== "completed") {
      throw new Error(
        jobStatus.status === "cancelled"
          ? "Analysis was cancelled."
          : jobStatus.error || "Repository analysis failed. Please try again."
      );
    }
    const resultResponse = await fetchWithTimeout(
      `${API_BASE}/api/v1/analysis-jobs/${encodeURIComponent(job.job_id)}/results`,
      { signal: controller.signal }
    );
    const data = validateAnalysisResult(
      await readJsonResponse(resultResponse, "result", [200]),
      repository
    );
    if (version !== requestVersion || currentRepositoryUrl !== repository.url) return;
    renderTimeline(data.intelligence);
    renderDependencyAnalysis(data);
    setSyncState("synced", job.cached ? "Cached" : "Synced");
    setBanner("");
    chrome.storage.local.set({
      lastRepository: repository.url,
      lastAnalyzedAt: new Date().toISOString()
    }).catch((error) => {
      console.error("Chronos could not save the last analysis time:", error);
    });
  } catch (error) {
    if (version !== requestVersion || currentRepositoryUrl !== repository.url) return;
    if (error.name === "AbortError" && !timedOut) return;

    const message = timedOut
      ? "Repository analysis timed out. Try again later."
      : error.name === "TimeoutError"
        ? error.message
      : error.name === "InvalidApiResponse"
        ? error.message
      : error.name === "TypeError"
        ? `Cannot reach the Chronos API at ${API_BASE}. Check the connection and try again.`
        : error.name === "AbortError" && !timedOut
          ? "Analysis request was cancelled."
        : error.message || "Repository analysis failed. Please try again.";
    setSyncState("error", "Sync failed");
    setBanner(message, "error");
    setDependencyStatus(message, "error");
    console.error("Chronos repository analysis failed:", error);
  } finally {
    clearTimeout(timeoutId);
    if (version === requestVersion) {
      activeRequestController = null;
      elements.refreshButton.disabled = false;
    }
  }
}

function applyRepository(tabInfo) {
  const repository = parseGitHubRepository(tabInfo?.url || "");
  const nextUrl = repository?.url || null;
  if (nextUrl && nextUrl === currentRepositoryUrl) {
    currentRepository = repository;
    elements.branchBadge.classList.toggle("hidden", !repository.branch && !activeTimelineData?.default_branch);
    elements.branchName.textContent = repository.branch || activeTimelineData?.default_branch || "—";
    return;
  }

  if (activeRequestController) activeRequestController.abort();
  requestVersion += 1;
  activeRequestController = null;
  currentRepository = repository;
  currentRepositoryUrl = nextUrl;
  clearRenderedData();
  setBanner("");
  elements.repoName.textContent = repository ? repository.name : "No repository detected";
  elements.repositoryLink.hidden = !repository;
  elements.repositoryLink.href = repository?.url || "#";
  elements.openRepository.href = repository?.url || "#";
  elements.branchBadge.classList.add("hidden");
  elements.branchName.textContent = "—";
  setRepositoryControls(Boolean(repository));

  if (!repository) {
    setSyncState("idle", "Not synced");
    setBanner("Open a public GitHub repository and click the Chronos toolbar icon to get started.", "empty");
    setDependencyStatus("Open a public GitHub repository to analyze its dependencies.", "muted");
    return;
  }

  elements.branchBadge.classList.toggle("hidden", !repository.branch);
  elements.branchName.textContent = repository.branch || "—";
  setSyncState("loading", "Syncing");
  void loadRepository();
}

async function initialize() {
  const version = repositoryChangeVersion;
  try {
    const stored = await chrome.storage.session.get("chronosActiveTab");
    if (version === repositoryChangeVersion) applyRepository(stored.chronosActiveTab);
  } catch (error) {
    if (version !== repositoryChangeVersion) return;
    console.error("Chronos could not read the active tab:", error);
    setSyncState("error", "Not available");
    setBanner("Could not read the active tab. Reopen Chronos from a GitHub repository.", "error");
  }
}

function setOptionsOpen(open) {
  elements.optionsMenu.classList.toggle("hidden", !open);
  elements.moreButton.setAttribute("aria-expanded", String(open));
}

async function copyRepositoryUrl() {
  if (!currentRepositoryUrl) return;
  try {
    await navigator.clipboard.writeText(currentRepositoryUrl);
    setBanner("Repository URL copied to clipboard.", "success");
    setOptionsOpen(false);
  } catch (error) {
    console.error("Chronos could not copy the repository URL:", error);
    setBanner("Could not access the clipboard. Check the extension clipboard permission and try again.", "error");
  }
}

function activateTab(tabName, focus = false) {
  const previousTabName = activeTabName;
  activeTabName = tabName;
  tabButtons.forEach((button) => {
    const selected = button.dataset.tab === tabName;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    const panel = document.getElementById(button.getAttribute("aria-controls"));
    panel.hidden = !selected;
    panel.classList.toggle("hidden", !selected);
    if (selected && focus) button.focus();
  });
  if (previousTabName === "architecture" && tabName !== "architecture") {
    stopDependencyGraph();
  }
  if (tabName === "architecture" && dependencyNodes.length) {
    renderDependencyGraph();
  }
}

tabButtons.forEach((button) => {
  button.addEventListener("click", () => activateTab(button.dataset.tab));
  button.addEventListener("keydown", (event) => {
    const currentIndex = tabButtons.indexOf(button);
    let nextIndex = currentIndex;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % tabButtons.length;
    else if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + tabButtons.length) % tabButtons.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = tabButtons.length - 1;
    else return;
    event.preventDefault();
    const nextButton = tabButtons[nextIndex];
    activateTab(nextButton.dataset.tab, true);
  });
});

periodButtons.forEach((button) => {
  button.addEventListener("click", () => setSelectedPeriod(button.dataset.period));
});

elements.refreshButton.addEventListener("click", () => void loadRepository());
elements.moreButton.addEventListener("click", () => {
  setOptionsOpen(elements.moreButton.getAttribute("aria-expanded") !== "true");
});
elements.copyRepositoryUrl.addEventListener("click", () => void copyRepositoryUrl());
elements.viewAllContributors.addEventListener("click", () => {
  contributorsExpanded = !contributorsExpanded;
  renderContributors(Array.isArray(activeTimelineData?.contributor_activity) ? activeTimelineData.contributor_activity : []);
});
elements.treeExpandAll.addEventListener("click", () => {
  clearTreeCollapseTimer();
  expandedTreeNodeIds = new Set(
    treeNodes.filter((node) => node.type === "directory").map((node) => node.id)
  );
  renderTreeNodes();
});
elements.treeCollapseAll.addEventListener("click", () => {
  collapseTreeNodes(new Set());
});
elements.treeReset.addEventListener("click", () => {
  const root = treeNodes.find((node) => node.parent_id == null && node.type === "directory");
  collapseTreeNodes(new Set(root ? [root.id] : []), () => {
    selectedTreeNodeId = root?.id || null;
    treeVisibleLimit = TREE_INITIAL_VISIBLE_LIMIT;
    renderTreeNodes();
    elements.repositoryTree.scrollTop = 0;
  });
});
elements.treeShowMore.addEventListener("click", () => {
  clearTreeCollapseTimer();
  treeVisibleLimit += TREE_VISIBLE_INCREMENT;
  renderTreeNodes();
});
elements.dependencySearch.addEventListener("input", () => {
  if (dependencyRenderTimer !== null) clearTimeout(dependencyRenderTimer);
  dependencyRenderTimer = setTimeout(() => {
    dependencyRenderTimer = null;
    renderDependencyGraph();
  }, 100);
});
elements.dependencyFolderFilter.addEventListener("change", renderDependencyGraph);
elements.dependencyLanguageFilter.addEventListener("change", renderDependencyGraph);
elements.dependencyReset.addEventListener("click", resetDependencyGraph);
document.addEventListener("click", (event) => {
  if (!event.target.closest(".options-wrap")) setOptionsOpen(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") setOptionsOpen(false);
});

chrome.storage.onChanged.addListener((changes, areaName) => {
  if (areaName === "session" && changes.chronosActiveTab?.newValue) {
    repositoryChangeVersion += 1;
    applyRepository(changes.chronosActiveTab.newValue);
  }
});

initialize();
