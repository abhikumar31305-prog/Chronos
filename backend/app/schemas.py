from datetime import date, datetime
import re

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.services.github_analyzer import (
    normalize_github_repository,
    normalize_github_url,
)


class RepositoryAnalysisRequest(BaseModel):
    repo_url: str = Field(
        ...,
        description="HTTPS URL of a public GitHub repository, e.g. https://github.com/psf/requests",
        examples=["https://github.com/octocat/Hello-World"],
    )

    @field_validator("repo_url")
    @classmethod
    def validate_repo_url(cls, value: str) -> str:
        return normalize_github_url(value)


class AnalysisJobRequest(BaseModel):
    owner: str = Field(..., min_length=1, max_length=39)
    repository: str = Field(..., min_length=1, max_length=100)

    @field_validator("owner", "repository")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", value) or value in {".", ".."}:
            raise ValueError("Invalid GitHub repository identifier.")
        return value

    @field_validator("repository")
    @classmethod
    def validate_public_repository(cls, value: str, info) -> str:
        owner = info.data.get("owner")
        if owner:
            normalize_github_repository(owner, value)
        return value


class AnalysisJobCreated(BaseModel):
    job_id: str
    status: Literal["queued", "cloning", "analyzing", "completed", "failed", "cancelled"]
    repository: str
    message: str
    cached: bool = False
    deduplicated: bool = False


class AnalysisJobStatus(AnalysisJobCreated):
    progress: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    error: str | None = None


class CommitSummary(BaseModel):
    sha: str
    author: str
    committed_at: datetime
    message: str
    files_changed: int
    insertions: int
    deletions: int


class ContributorSummary(BaseModel):
    name: str
    commits: int


class ChangedFileSummary(BaseModel):
    path: str
    changes: int
    insertions: int
    deletions: int


class RepositoryAnalysisResponse(BaseModel):
    repository_url: str
    owner: str
    repository: str
    default_branch: str | None
    total_commits: int
    contributor_count: int
    tracked_file_count: int
    branch_count: int
    analyzed_at: datetime
    recent_commits: list[CommitSummary]
    top_contributors: list[ContributorSummary]
    most_changed_files: list[ChangedFileSummary]


class ActivityPeriod(BaseModel):
    period_start: date
    commit_count: int


class ContributorActivity(BaseModel):
    name: str
    commit_count: int
    first_commit_at: datetime
    latest_commit_at: datetime
    contribution_percentage: float


class TimelineCommit(BaseModel):
    sha: str
    message: str
    author: str
    committed_at: datetime
    files_changed: int | None = None


class RepositoryTimelineResponse(RepositoryAnalysisResponse):
    first_commit_at: datetime | None
    latest_commit_at: datetime | None
    weekly_activity: list[ActivityPeriod]
    monthly_activity: list[ActivityPeriod]
    contributor_activity: list[ContributorActivity]
    commit_history: list[TimelineCommit]


class RepositoryIntelligenceAnalysis(BaseModel):
    commits_analyzed: int
    files_analyzed: int
    directories_analyzed: int
    is_truncated: bool
    limitations: list[str]


class RepositoryIntelligenceSummary(BaseModel):
    total_additions: int
    total_deletions: int
    total_churn: int
    modified_files: int
    active_directories: int


class DirectoryIntelligence(BaseModel):
    directory_path: str
    commits: int
    files_modified: int
    additions: int | None
    deletions: int | None
    churn: int | None
    last_modified: datetime | None


class FileIntelligence(BaseModel):
    file_path: str
    commits: int
    additions: int | None
    deletions: int | None
    churn: int | None
    last_modified: datetime | None
    binary: bool
    statistics_available: bool


class ContributorIntelligence(BaseModel):
    name: str
    commits: int
    files_modified: int
    directories_modified: int
    contribution_share: float
    first_commit_at: datetime | None
    latest_commit_at: datetime | None


class RepositoryTreeNode(BaseModel):
    id: str
    name: str
    path: str
    type: Literal["directory", "file"]
    parent_id: str | None
    children_count: int
    commits: int
    files_modified: int
    additions: int | None
    deletions: int | None
    churn: int | None
    last_modified: datetime | None
    statistics_available: bool


class RepositoryInsight(BaseModel):
    id: str
    category: str
    title: str
    description: str
    priority: Literal["info", "attention", "warning"]
    evidence: dict[str, int | float | str]
    related_path: str | None
    confidence: Literal["low", "medium", "high"]


class IntelligenceTimeline(BaseModel):
    default_branch: str | None
    total_commits: int
    contributor_count: int
    tracked_file_count: int
    branch_count: int
    first_commit_at: datetime | None
    latest_commit_at: datetime | None
    weekly_activity: list[ActivityPeriod]
    monthly_activity: list[ActivityPeriod]
    contributor_activity: list[ContributorActivity]
    commit_history: list[TimelineCommit]


class RepositoryIntelligenceResponse(BaseModel):
    owner: str
    repository: str
    analyzed_at: datetime
    analysis: RepositoryIntelligenceAnalysis
    summary: RepositoryIntelligenceSummary
    directories: list[DirectoryIntelligence]
    directories_by_churn: list[DirectoryIntelligence]
    files_by_frequency: list[FileIntelligence]
    files_by_churn: list[FileIntelligence]
    files_by_deletions: list[FileIntelligence]
    contributors: list[ContributorIntelligence]
    repository_tree: list[RepositoryTreeNode]
    insights: list[RepositoryInsight]
    timeline: IntelligenceTimeline


class DependencyLanguageCoverage(BaseModel):
    language: Literal["Python", "JavaScript", "TypeScript"]
    files_discovered: int
    files_parsed: int
    syntax_errors: int


class DependencyCoverage(BaseModel):
    supported_languages: list[str]
    unsupported_languages: list[dict[str, int | str]]
    languages: list[DependencyLanguageCoverage]


class DependencyNode(BaseModel):
    id: str
    path: str
    name: str
    folder: str
    language: Literal["Python", "JavaScript", "TypeScript"]
    fan_in: int
    fan_out: int
    in_cycle: bool
    cycle_id: str | None
    component_id: str
    dependency_impact: int


class DependencyImportEvidence(BaseModel):
    specifier: str
    line: int


class DependencyEdge(BaseModel):
    id: str
    source_id: str
    target_id: str
    import_count: int
    imports: list[DependencyImportEvidence]


class DependencyComponent(BaseModel):
    id: str
    file_count: int
    node_ids: list[str]


class UnresolvedDependency(BaseModel):
    source_id: str
    specifier: str
    line: int
    language: Literal["Python", "JavaScript", "TypeScript"]
    reason: str


class DependencyGraphMetrics(BaseModel):
    node_count: int
    edge_count: int
    import_count: int
    orphan_file_count: int
    connected_component_count: int
    component_sizes: list[int]
    circular_component_count: int
    circular_file_count: int


class DependencyGraphAnalysis(BaseModel):
    tracked_entries_scanned: int
    source_files_scanned: int
    source_files_parsed: int
    is_truncated: bool
    truncation_reasons: list[str]
    limitations: list[str]


class RepositoryDependencyResponse(BaseModel):
    owner: str
    repository: str
    analyzed_at: datetime
    coverage: DependencyCoverage
    nodes: list[DependencyNode]
    edges: list[DependencyEdge]
    components: list[DependencyComponent]
    unresolved_imports: list[UnresolvedDependency]
    metrics: DependencyGraphMetrics
    analysis: DependencyGraphAnalysis
    warnings: list[str]
    intelligence: RepositoryIntelligenceResponse
