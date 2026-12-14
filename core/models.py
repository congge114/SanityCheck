from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Union
from unicodedata import category
from uuid import uuid4

from pydantic import (
    BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, ValidationInfo, field_validator, model_serializer,
)

Score = Annotated[float, Field(ge=0, le=100)]
Confidence = Annotated[float, Field(ge=0, le=1)]
Milliseconds = Annotated[float, Field(ge=0)]
Count = Annotated[int, Field(ge=0)]


def utc_now() -> datetime:
    return datetime.now(UTC)


class RoutingMode(StrEnum):
    MANUAL_PROXY = "manual_proxy"
    ENV_PROXY = "env_proxy"
    SYSTEM_PROXY = "system_proxy"
    TUN_TRANSPARENT = "tun_transparent"
    DIRECT = "direct"


class IPType(StrEnum):
    RESIDENTIAL_ISP = "residential_isp"
    DATACENTER_IDC = "datacenter_idc"
    MOBILE = "mobile"
    UNKNOWN = "unknown"


class DataSourceType(StrEnum):
    IPPURE_API = "ippure_api"
    IPPURE_RENDERED = "ippure_rendered"
    FALLBACK_IPAPI_IS = "fallback_ipapi_is"
    FALLBACK_IP_API_IPINFO = "fallback_ip_api_ipinfo"
    DEGRADED_MINIMAL = "degraded_minimal"


class GatewayStatus(StrEnum):
    CLEAN = "clean"
    HIGH_LATENCY = "high_latency"
    RATE_LIMITED = "rate_limited"
    CF_CHALLENGED = "cf_challenged"
    GEO_RESTRICTED = "geo_restricted"
    UNREACHABLE = "unreachable"
    HTTP_ERROR = "http_error"


AgentId = Literal["codex", "claude_code", "gemini_cli", "deepseek_harness", "openai_api"]
CapabilityBand = Literal["fast", "balanced", "flagship", "apex"]


class ModelVendorInfo(BaseModel):
    vendor_id: str
    name: str
    short_name: str
    description: str
    example_models: list[str] = Field(default_factory=list)


class ModelTrackInfo(BaseModel):
    track_id: str
    label: str
    vendor_id: str
    capability_band: CapabilityBand


class VendorDetectionResult(BaseModel):
    vendor_id: str
    name: str
    short_name: str
    matched_by: Literal["model", "agent_default", "manual", "fallback"]
    model_family: str
    recommended_tier: Literal["lite", "standard", "deep", "ultra"] = "standard"
    capability_band: CapabilityBand = "balanced"
    model_track: str | None = None
    model_track_label: str | None = None


class AgentStatusItem(BaseModel):
    agent_id: AgentId
    display_name: str
    available: bool
    binary_path: str | None = None
    version: str | None = None
    supports_multi_turn: bool = True
    supports_reasoning_effort: bool = False
    error: str | None = None


class RoutingConsistencyStatus(StrEnum):
    CONSISTENT = "consistent"
    SPLIT_ROUTING_HIGH_RISK = "split_routing_high_risk"
    PARTIAL_UNKNOWN = "partial_unknown"


class AttributionCode(StrEnum):
    TOKENIZER_FAMILY_MISMATCH = "TOKENIZER_FAMILY_MISMATCH"
    HEALTHY_FULL_POWER = "HEALTHY_FULL_POWER"
    IP_RISK_SILENT_DEGRADATION = "IP_RISK_SILENT_DEGRADATION"
    IP_CLEAN_REASONING_DEGRADED = "IP_CLEAN_REASONING_DEGRADED"
    IP_RISK_LATENT_WARNING = "IP_RISK_LATENT_WARNING"
    PROXY_MISCONFIGURED = "PROXY_MISCONFIGURED"
    GATEWAY_THROTTLED_OR_BLOCKED = "GATEWAY_THROTTLED_OR_BLOCKED"
    SPLIT_ROUTING_HIGH_RISK = "SPLIT_ROUTING_HIGH_RISK"
    SESSION_POISONING_SUSPECTED = "SESSION_POISONING_SUSPECTED"
    EFFORT_GRADIENT_FLAT = "EFFORT_GRADIENT_FLAT"
    CODEX_RUNTIME_ERROR = "CODEX_RUNTIME_ERROR"


class ProxyDetectResult(BaseModel):
    routing_mode: RoutingMode
    proxy_url: str | None = None
    source: str | None = None
    exceptions: list[str] = Field(default_factory=list)


class IPPureInfo(BaseModel):
    ip: str | None = None
    fraud_score: Score
    purity_score: Score
    risk_level: Literal["safe", "low", "medium", "high"]
    is_native: bool | None = None
    ip_type: IPType = IPType.UNKNOWN
    proxy_tags: list[str] = Field(default_factory=list)
    asn: int | None = Field(default=None, ge=0)
    as_org: str | None = None
    country: str | None = None
    country_code: str | None = None
    region: str | None = None
    city: str | None = None
    timezone: str | None = None
    data_source: DataSourceType
    is_estimated: bool = False
    source_confidence: Confidence = 1.0
    fallback_reason: str | None = None
    from_cache: bool = False


class DualChannelComparison(BaseModel):
    direct_ip: str | None = None
    direct_country_code: str | None = None
    proxy_ip: str | None = None
    proxy_country_code: str | None = None
    proxy_effective: bool | None = None
    warning_code: str | None = None


class GatewayProbeResult(BaseModel):
    url: str
    method: Literal["GET", "HEAD"] = "GET"
    status: GatewayStatus
    http_status: int | None = Field(default=None, ge=100, le=599)
    total_ms: Milliseconds | None = None
    ttfb_ms: Milliseconds | None = None
    cf_ray: str | None = None
    cf_mitigated: str | None = None
    edge_pop: str | None = None
    error: str | None = None


class DomainRouteObservation(BaseModel):
    domain: str = ""
    egress_ip: str | None = None
    country_code: str | None = None
    asn: int | None = Field(default=None, ge=0)
    as_org: str | None = None
    edge_pop: str | None = None
    cf_ray: str | None = None
    cf_mitigated: str | None = None
    gateway_status: GatewayStatus = GatewayStatus.UNREACHABLE
    error: str | None = None


class DomainRoutingConsistency(BaseModel):
    status: RoutingConsistencyStatus = RoutingConsistencyStatus.PARTIAL_UNKNOWN
    observations: list[DomainRouteObservation] = Field(default_factory=list)
    distinct_ips: list[str] = Field(default_factory=list)
    distinct_countries: list[str] = Field(default_factory=list)
    distinct_asns: list[int] = Field(default_factory=list)
    mismatch_reasons: list[str] = Field(default_factory=list)
    warning_code: str | None = None


class NetworkProbeReport(BaseModel):
    probed_at: datetime = Field(default_factory=utc_now)
    proxy_info: ProxyDetectResult
    ippure: IPPureInfo
    dual_channel: DualChannelComparison
    api_gateway: GatewayProbeResult
    chatgpt_gateway: GatewayProbeResult
    ip_composite_score: Score = 0.0
    auth_gateway: GatewayProbeResult | None = None
    domain_routing: DomainRoutingConsistency | None = None
    target_agent: AgentId = "codex"
    vendor_gateway: GatewayProbeResult | None = None
    vendor_web_gateway: GatewayProbeResult | None = None

    @property
    def scoring_gateway(self) -> GatewayProbeResult:
        return self.vendor_gateway or self.api_gateway


class AstCheckConfig(BaseModel):
    target_file: str = "__stdout__"
    forbidden_imports: list[str] = Field(default_factory=list)
    forbidden_calls: list[str] = Field(default_factory=list)
    forbidden_syntax: list[str] = Field(default_factory=list)
    required_symbols: list[str] = Field(default_factory=list)
    max_ast_nodes: int | None = None
    max_function_lines: int | None = None


class UnitTestConfig(BaseModel):
    test_code: str | None = None
    test_file: str | None = None
    timeout_sec: int = 15
    execution_time_limit_ms: int | None = None
    pass_threshold: float = 1.0


class FormatCheckConfig(BaseModel):
    target: str = "agent_message"
    forbid_markdown_fences: bool = False
    exact_json: bool = False
    json_schema: dict[str, Any] | None = None
    must_match_regex: list[str] = Field(default_factory=list)
    must_not_match_regex: list[str] = Field(default_factory=list)
    max_chars: int | None = None
    max_lines: int | None = None


class FileContentAssertion(BaseModel):
    path: str
    contains: list[str] = Field(default_factory=list)
    not_contains: list[str] = Field(default_factory=list)
    regex_match: list[str] = Field(default_factory=list)
    json_path_equals: dict[str, Any] = Field(default_factory=dict)


class SandboxStateConfig(BaseModel):
    files_must_exist: list[str] = Field(default_factory=list)
    files_must_not_exist: list[str] = Field(default_factory=list)
    files_must_be_unchanged: list[str] = Field(default_factory=list)
    max_modified_files: int | None = None
    file_content_assertions: list[FileContentAssertion] = Field(default_factory=list)


class VisionCaptchaConfig(BaseModel):
    image_path: str = "captcha.png"
    length: Annotated[int, Field(ge=4, le=8)] = 4
    case_sensitive: bool = False
    noise_lines: Annotated[int, Field(ge=0, le=8)] = 3


class AstValidatorSpec(BaseModel):
    type: Literal["ast_check"]
    id: str
    config: AstCheckConfig
    weight: float = 1.0
    required: bool


class UnitTestValidatorSpec(BaseModel):
    type: Literal["unit_test"]
    id: str
    config: UnitTestConfig
    weight: float = 1.0
    required: bool


class FormatValidatorSpec(BaseModel):
    type: Literal["format_check"]
    id: str
    config: FormatCheckConfig
    weight: float = 1.0
    required: bool


class SandboxStateValidatorSpec(BaseModel):
    type: Literal["sandbox_state"]
    id: str
    config: SandboxStateConfig
    weight: float = 1.0
    required: bool


class VisionCaptchaValidatorSpec(BaseModel):
    type: Literal["vision_captcha"]
    id: str
    config: VisionCaptchaConfig = Field(default_factory=VisionCaptchaConfig)
    weight: float = 1.0
    required: bool


class RubricItem(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    criteria: str = Field(min_length=1, max_length=1000)
    max_points: Literal[2] = 2


class LlmJudgeConfig(BaseModel):
    rubric: list[RubricItem] = Field(min_length=1, max_length=12)
    target_files: list[str] = Field(default_factory=list, max_length=20)
    include_agent_message: bool = True
    max_code_chars: int = Field(default=12000, ge=1, le=40000)


class LlmJudgeValidatorSpec(BaseModel):
    type: Literal["llm_judge"]
    id: str
    config: LlmJudgeConfig
    weight: float = 0.25
    required: bool = False


ValidatorSpec = Annotated[
    Union[AstValidatorSpec, UnitTestValidatorSpec, FormatValidatorSpec, SandboxStateValidatorSpec,
          VisionCaptchaValidatorSpec, LlmJudgeValidatorSpec],
    Field(discriminator="type"),
]
BenchmarkTier = Literal["lite", "standard", "deep", "frontier", "ultra", "vendor", "custom"]


class CaseGeneratorSpec(BaseModel):
    kind: str
    params: dict[str, Any] = Field(default_factory=dict)


class FixtureFile(BaseModel):
    path: str
    content: str


class BenchmarkCase(BaseModel):
    id: str
    title: str
    category: str
    weight: float = 1.0
    timeout_sec: int = 90
    sandbox_mode: Literal["read-only", "workspace-write"] = "workspace-write"
    fixtures: list[FixtureFile] = Field(default_factory=list)
    prompt: str
    follow_up_turns: list[str] = Field(default_factory=list)
    validators: list[ValidatorSpec]
    generator: CaseGeneratorSpec | None = None


class SuiteMetadata(BaseModel):
    estimated_tokens: int
    estimated_duration_sec: int
    detection_confidence: float = Field(ge=0.5, le=0.99)


ReasoningTelemetryMode = Literal["tokens_and_duration", "duration_or_density", "none"]
_STANDARD_EFFORTS = {"*", "low", "medium", "high", "xhigh", "max", "minimal", "none"}


class ModelStandardRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_pattern: str = Field(min_length=1, max_length=128)
    effort: str = "*"
    label: str = Field(min_length=1, max_length=80)
    correctness_pass: Score = 80.0
    correctness_full: Score = Field(default=90.0, validate_default=True)
    discipline_pass: Score = 85.0
    craft_pass: Score = 75.0
    reasoning_telemetry_mode: ReasoningTelemetryMode = "tokens_and_duration"
    min_reasoning_tokens: int = Field(default=0, ge=0, le=100000)
    min_reasoning_duration_ms: int = Field(default=0, ge=0, le=300000)
    fast_downgrade_ratio: float = Field(default=0.45, gt=0.0, le=1.0)
    slow_ratio_threshold: float = Field(default=1.45, ge=1.0, le=5.0)
    recommended_tier: Literal["lite", "standard", "deep", "frontier", "ultra", "vendor"] | None = None

    @field_validator("model_pattern")
    @classmethod
    def validate_model_pattern(cls, value: str) -> str:
        if not all(value.split("|")) or any(
            char.isspace() or category(char) in {"Cc", "Cf"} for char in value
        ):
            raise ValueError("model_pattern must contain non-empty globs without whitespace or control characters")
        return value

    @field_validator("effort")
    @classmethod
    def normalize_effort(cls, value: str) -> str:
        normalized = value.lower()
        if normalized not in _STANDARD_EFFORTS:
            raise ValueError("effort must be one of *, low, medium, high, xhigh, max, minimal, none")
        return normalized

    @field_validator("correctness_full")
    @classmethod
    def validate_correctness_full(cls, value: float, info: ValidationInfo) -> float:
        if value < info.data.get("correctness_pass", 0.0):
            raise ValueError("correctness_full must be greater than or equal to correctness_pass")
        return value


class AppliedModelStandard(BaseModel):
    source: Literal["suite", "builtin", "profile"]
    vendor_family: str
    label: str
    matched_pattern: str
    matched_effort: str
    correctness_pass: Score
    correctness_full: Score
    discipline_pass: Score
    craft_pass: Score
    reasoning_telemetry_mode: ReasoningTelemetryMode
    min_reasoning_tokens: int
    min_reasoning_duration_ms: int
    fast_downgrade_ratio: float
    slow_ratio_threshold: float
    recommended_tier: str | None = None


class BenchmarkSuite(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    id: str
    name: str
    description: str
    tier: BenchmarkTier
    version: str = "1.0.0"
    author: str = "SanityCheck"
    tags: list[str] = Field(default_factory=list)
    is_builtin: bool = False
    target_agents: list[AgentId] = Field(default_factory=list)
    metadata: SuiteMetadata
    cases: list[BenchmarkCase]
    model_standards: list[ModelStandardRule] = Field(default_factory=list, max_length=32)
    vendor_id: str | None = None
    capability_band: CapabilityBand | None = None
    model_track: str | None = None

    @model_serializer(mode="wrap", when_used="json")
    def _serialize(self, handler: SerializerFunctionWrapHandler):
        # Keep the legacy JSON shape for suites with no vendor association.
        data = handler(self)
        if self.vendor_id is None:
            data.pop("vendor_id", None)
        if self.capability_band is None:
            data.pop("capability_band", None)
        if self.model_track is None:
            data.pop("model_track", None)
        return data


class ValidatorResult(BaseModel):
    validator_id: str
    validator_type: Literal["ast_check", "unit_test", "format_check", "sandbox_state", "vision_captcha", "llm_judge"]
    passed: bool
    score: Score
    weight: float = 1.0
    required: bool = False
    summary: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


def weighted_validator_score(results: list[ValidatorResult]) -> float:
    weights = [max(0.0, item.weight) for item in results]
    total = sum(weights)
    return sum(weight * item.score for weight, item in zip(weights, results)) / total if total else 0.0


def apply_required_cap(
    score: float, deterministic: list[ValidatorResult], effective: list[ValidatorResult] | None = None,
) -> float:
    effective = deterministic if effective is None else effective
    failed_scores = [result.score for result in effective if result.required and not result.passed]
    cap = 100.0
    if weighted_validator_score(deterministic) < 40.0:
        cap = 40.0
    elif failed_scores or any(result.required and not result.passed for result in deterministic):
        cap = max(40.0, round(0.8 * min(failed_scores, default=0.0), 1))
    return round(min(score, cap), 1)


class CaseResult(BaseModel):
    case_id: str
    title: str
    category: str
    status: Literal["passed", "failed", "timeout", "error", "cancelled"]
    score: Score = 0.0
    duration_ms: Milliseconds = 0.0
    input_tokens: Count = 0
    cached_input_tokens: Count = 0
    output_tokens: Count = 0
    reasoning_events_count: Count = 0
    reasoning_tokens: Count = 0
    reasoning_duration_ms: Milliseconds = 0.0
    reasoning_chars: Count = 0
    reasoning_bypass_warning: bool = False
    turns_count: Count = 1
    reasoning_density: float | None = None
    tokens_per_sec: float | None = None
    codex_thread_id: str | None = None
    agent_message_preview: str = ""
    validator_results: list[ValidatorResult] = Field(default_factory=list)
    error_message: str | None = None


class BenchmarkReport(BaseModel):
    suite_id: str
    suite_name: str = ""
    tier: BenchmarkTier
    codex_model: str | None = None
    codex_version: str | None = None
    total_cases: Count = 0
    passed_cases: Count = 0
    pass_rate: Confidence = 0.0
    weighted_score: Score = 0.0
    total_duration_ms: Milliseconds = 0.0
    median_case_duration_ms: Milliseconds = 0.0
    total_tokens: Count = 0
    case_results: list[CaseResult] = Field(default_factory=list)
    reasoning_effort: str | None = None
    total_reasoning_tokens: Count = 0
    median_reasoning_duration_ms: Milliseconds = 0.0
    reasoning_bypass_cases: list[str] = Field(default_factory=list)
    agent_id: AgentId = "codex"
    seed: int | None = None


class SnifferMetricEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=utc_now)
    mode: str
    path: str
    requested_model: str | None = None
    echoed_model: str | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)
    ttft_ms: Milliseconds | None = None
    thinking_duration_ms: Milliseconds | None = None
    total_duration_ms: Milliseconds | None = None
    stream_chunks: Count = 0
    upstream_cf_ray: str | None = None
    anomaly_flags: list[str] = Field(default_factory=list)


class SnifferStatus(BaseModel):
    running: bool = False
    mode: Literal["reverse_proxy", "connect_tunnel"] = "reverse_proxy"
    listen_url: str | None = None
    upstream_base_url: str = "https://api.openai.com/v1"
    captured_requests: Count = 0
    avg_ttft_ms: Milliseconds | None = None
    avg_thinking_ms: Milliseconds | None = None
    recent_anomalies: Count = 0


class BaselineComparison(BaseModel):
    sample_count: Count = 0
    baseline_median_score: Score | None = None
    baseline_median_duration_ms: Milliseconds | None = None
    duration_ratio: float | None = None
    score_delta: float | None = None
    suspicious_fast_downgrade: bool = False
    baseline_median_reasoning_ms: Milliseconds | None = None
    reasoning_bypass_warning: bool = False


class DimensionScore(BaseModel):
    key: Literal["correctness", "reasoning_depth", "discipline", "craft"]
    label: str
    score: Score | None = None
    pass_target: Score
    full_target: Score
    status: Literal["full", "pass", "degraded", "na"]
    evidence: str = ""


class EffortGradientReport(BaseModel):
    low_effort: str
    high_effort: str
    seed: int
    low_score: Score
    high_score: Score
    score_gain: float
    low_reasoning_tokens: Count = 0
    high_reasoning_tokens: Count = 0
    reasoning_token_ratio: float | None = None
    low_reasoning_duration_ms: Milliseconds = 0.0
    high_reasoning_duration_ms: Milliseconds = 0.0
    reasoning_duration_ratio: float | None = None
    low_total_duration_ms: Milliseconds = 0.0
    high_total_duration_ms: Milliseconds = 0.0
    gradient_status: Literal["healthy", "flat_warning", "inverted", "inconclusive"]
    summary: str


TokenizerFamily = Literal[
    "openai_o200k", "openai_cl100k", "anthropic_claude", "google_gemini", "deepseek_qwen", "unknown",
]
TokenizerProbeStatus = Literal["matched", "mismatch", "spoofed_usage", "inconclusive", "skipped"]
TokenizerDimension = Literal["digits", "cjk", "whitespace_code", "multilingual"]


class TokenizerDimensionMeasurement(BaseModel):
    dimension: TokenizerDimension
    char_count: Count
    input_tokens: Count
    delta_tokens: int
    ratio: float


class TokenizerStreamEvidence(BaseModel):
    digit_chunks: Count = 0
    single_digit_ratio: Confidence = 0.0
    multi_digit_ratio: Confidence = 0.0
    digit_mode: Literal["single_digit", "grouped_digits", "unknown"] = "unknown"


class TokenizerFingerprintReport(BaseModel):
    probed_at: datetime = Field(default_factory=utc_now)
    agent_id: AgentId
    claimed_model: str | None = None
    expected_family: TokenizerFamily
    expected_family_label: str
    detected_family: TokenizerFamily = "unknown"
    detected_family_label: str = "未知"
    status: TokenizerProbeStatus = "inconclusive"
    confidence: Confidence = 0.0
    aborted_benchmark: bool = False
    baseline_input_tokens: Count = 0
    measurements: list[TokenizerDimensionMeasurement] = Field(default_factory=list)
    family_distances: dict[str, float] = Field(default_factory=dict)
    stream_evidence: TokenizerStreamEvidence | None = None
    duration_ms: Milliseconds = 0.0
    total_tokens: Count = 0
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)


class SanityScoreResult(BaseModel):
    sanity_score: Score
    grade: Literal["S", "A", "B", "C", "D"]
    confidence: Confidence
    benchmark_component: Score
    ip_component: Score
    latency_component: Score
    sniffer_penalty: float = 0.0
    reasoning_penalty: float = 0.0
    cap_applied: str | None = None
    attribution_code: AttributionCode
    attribution_title: str
    attribution_detail: str
    recommendations: list[str] = Field(default_factory=list)
    baseline: BaselineComparison
    session_poisoning_suspected: bool = False
    profile_id: str = "balanced_coding"
    profile_name: str = "均衡编程主力"
    deterministic_score: Score | None = None
    judge_score: Score | None = None
    judge_divergence_warning: str | None = None
    self_judge_warning: bool = False
    dimensions: list[DimensionScore] = Field(default_factory=list)
    applied_standard: AppliedModelStandard | None = None
    effort_gradient: EffortGradientReport | None = None
    tokenizer_report: TokenizerFingerprintReport | None = None


class DiagnosticRunRecord(BaseModel):
    run_id: str
    status: Literal["running", "completed", "failed", "cancelled"]
    started_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None
    suite_id: str | None = None
    tier: str
    codex_model: str | None = None
    network_report: NetworkProbeReport | None = None
    benchmark_report: BenchmarkReport | None = None
    sanity_result: SanityScoreResult | None = None
    error_message: str | None = None
    agent_id: AgentId = "codex"
    seed: int | None = None
    judge_enabled: bool = False
    effort_gradient: EffortGradientReport | None = None
    tokenizer_report: TokenizerFingerprintReport | None = None


class CodexAuthFileInfo(BaseModel):
    name: str
    size_bytes: Count
    modified_at: datetime
    age_hours: float = Field(ge=0)


class CodexAuthCacheStatus(BaseModel):
    codex_home: str
    exists: bool = False
    has_auth_cache: bool = False
    auth_files: list[CodexAuthFileInfo] = Field(default_factory=list)
    oldest_auth_at: datetime | None = None
    newest_auth_at: datetime | None = None
    max_age_hours: float | None = None


class CodexAuthResetResult(BaseModel):
    backed_up_files: list[str] = Field(default_factory=list)
    backup_dir: str | None = None
    relogin_command: str = "codex login"


class CodexModelOption(BaseModel):
    slug: str
    display_name: str
    description: str = ""
    default_reasoning_level: str | None = None
    supported_reasoning_levels: list[str] = Field(default_factory=list)
    is_current: bool = False


class CodexModelsResponse(BaseModel):
    current_model: str | None = None
    current_reasoning_effort: str | None = None
    configured_model: str | None = None
    models: list[CodexModelOption] = Field(default_factory=list)
    source_available: bool = False
    model_provider: str | None = None


class EventEnvelope(BaseModel):
    seq: int
    run_id: str | None
    event: str
    timestamp: datetime
    payload: dict[str, Any]
