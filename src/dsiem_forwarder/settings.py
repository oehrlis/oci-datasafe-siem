"""Configuration from ``DSIEM_*`` environment variables.

Every problem is collected; the caller reports all of them at once and exits
with code 2. Unknown boolean or out-of-range integer values are errors, never
silent defaults.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

from .envelope import hec_source
from .timefmt import parse_ts

PREFIX = "DSIEM_"
TRUE_WORDS = {"true", "yes", "1"}
FALSE_WORDS = {"false", "no", "0"}
LABEL_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,15}$")
METRIC_NS_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
PARTITION_MODES = ("all", "targets", "tag", "untagged")
# Single source for DSIEM_LOG_LEVEL: __main__ reads it before the settings exist, to log configuration errors.
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_LOG_LEVEL = "INFO"


def log_level_from(env: Mapping[str, str]) -> str:
    """``DSIEM_LOG_LEVEL`` for the early logger set-up; an invalid value falls back to the default here and is
    reported by ``load_settings``."""
    level = (env.get(PREFIX + "LOG_LEVEL") or DEFAULT_LOG_LEVEL).strip().upper()
    return level if level in LOG_LEVELS else DEFAULT_LOG_LEVEL


class ConfigError(Exception):
    """Raised with the full list of configuration problems."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Settings:
    environment: str
    worker_name: str
    stack_name: str
    source_compartment: str
    partition_mode: str
    partition_targets: tuple[str, ...]
    partition_tag: str
    partition_value: str
    partition_claimed: tuple[str, ...]
    filter_max_chars: int
    target_refresh_sec: int
    page_limit: int
    list_limit: int
    settle_delay_sec: int
    window_initial_sec: int
    window_min_sec: int
    window_max_sec: int
    window_page_budget: int
    poll_gap_sec: int
    start_at: datetime | None
    start_from_history: bool
    api_timeout_sec: int
    state_bucket: str
    state_prefix: str
    state_namespace: str | None
    hec_url_secret: str | None
    hec_token_secret: str | None
    hec_url: str | None
    hec_token: str | None = field(repr=False)
    hec_index: str | None
    sourcetype_audit: str
    sourcetype_heartbeat: str
    sourcetype_notice: str
    hec_batch_max_bytes: int
    hec_timeout_sec: int
    hec_retry_max_sec: int
    hec_reject_stop: int
    hec_tls_verify: bool
    hec_ca_file: str | None
    heartbeat_sec: int
    metrics_compartment: str | None
    metrics_namespace: str
    log_ocid: str | None
    log_level: str
    recount_every_sec: int
    recount_min_age_sec: int
    recount_max_pages: int
    recount_keep: int
    recount_windows: int
    trail_check_sec: int
    trail_check_compartment: str
    trail_env_map: dict[str, str]
    instance_principal: bool
    oci_config_file: str | None
    oci_profile: str

    @property
    def source(self) -> str:
        """HEC ``source`` value for every event of this forwarder."""
        return hec_source(self.environment)


class _Reader:
    """Reads and validates variables, collecting problems."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = env
        self.problems: list[str] = []

    def raw(self, name: str) -> str | None:
        value = self.env.get(PREFIX + name)
        if value is None:
            return None
        value = value.strip()
        return value or None

    def text(self, name: str, default: str | None = None, required: bool = False) -> str | None:
        value = self.raw(name)
        if value is None:
            if required:
                self.problems.append(f"{PREFIX}{name} is required")
            return default
        return value

    def boolean(self, name: str, default: bool) -> bool:
        value = self.raw(name)
        if value is None:
            return default
        word = value.lower()
        if word in TRUE_WORDS:
            return True
        if word in FALSE_WORDS:
            return False
        self.problems.append(f"{PREFIX}{name}={value!r} is not a boolean (true|false|yes|no|1|0)")
        return default

    def integer(self, name: str, default: int, low: int | None = None, high: int | None = None) -> int:
        value = self.raw(name)
        if value is None:
            return default
        try:
            number = int(value)
        except ValueError:
            self.problems.append(f"{PREFIX}{name}={value!r} is not an integer")
            return default
        if (low is not None and number < low) or (high is not None and number > high):
            self.problems.append(f"{PREFIX}{name}={number} is outside the range {low}-{high}")
            return default
        return number

    def ocid(self, name: str, default: str | None = None, required: bool = False) -> str | None:
        value = self.text(name, default, required)
        if value and not value.startswith("ocid1."):
            self.problems.append(f"{PREFIX}{name} does not look like an OCID (must start with 'ocid1.')")
        return value

    def csv(self, name: str, default: str = "") -> tuple[str, ...]:
        value = self.raw(name)
        if value is None:
            value = default
        return tuple(part.strip() for part in value.split(",") if part.strip())


def load_settings(env: Mapping[str, str]) -> Settings:
    """Build settings from an environment mapping or raise ``ConfigError``."""
    r = _Reader(env)

    allowed = r.csv("ENVIRONMENT_ALLOWED", "prod,test,dev,lab")
    for label in allowed:
        if not LABEL_PATTERN.match(label):
            r.problems.append(f"{PREFIX}ENVIRONMENT_ALLOWED entry {label!r} does not match {LABEL_PATTERN.pattern}")
    environment = r.text("ENVIRONMENT", required=True) or ""
    if environment and environment not in allowed:
        r.problems.append(f"{PREFIX}ENVIRONMENT={environment!r} is not one of {','.join(allowed)}")

    worker_name = r.text("WORKER_NAME", "worker-01") or "worker-01"
    stack_name = r.text("STACK_NAME", "default") or "default"
    source_compartment = r.ocid("SOURCE_COMPARTMENT_OCID", required=True) or ""

    mode = (r.text("PARTITION_MODE", "all") or "all").lower()
    if mode not in PARTITION_MODES:
        r.problems.append(f"{PREFIX}PARTITION_MODE={mode!r} is not one of {','.join(PARTITION_MODES)}")
    targets = r.csv("PARTITION_TARGETS")
    if mode == "targets" and not targets:
        r.problems.append(f"{PREFIX}PARTITION_MODE=targets needs {PREFIX}PARTITION_TARGETS")
    for target in targets:
        if not target.startswith("ocid1."):
            r.problems.append(f"{PREFIX}PARTITION_TARGETS entry {target!r} does not look like an OCID")
    if mode != "targets" and targets:
        r.problems.append(f"{PREFIX}PARTITION_TARGETS is set but {PREFIX}PARTITION_MODE is {mode!r}")
    partition_tag = r.text("PARTITION_TAG", "dsiem-partition") or "dsiem-partition"
    if partition_tag.count(".") > 1:
        r.problems.append(f"{PREFIX}PARTITION_TAG={partition_tag!r} must be 'key' or 'namespace.key'")
    partition_value = r.text("PARTITION_VALUE", worker_name) or worker_name
    claimed = r.csv("PARTITION_CLAIMED")
    if mode != "untagged" and claimed:
        r.problems.append(f"{PREFIX}PARTITION_CLAIMED is only valid with {PREFIX}PARTITION_MODE=untagged")

    window_initial = r.integer("WINDOW_INITIAL_SEC", 30, 1, 3600)
    window_min = r.integer("WINDOW_MIN_SEC", 5, 1, 3600)
    window_max = r.integer("WINDOW_MAX_SEC", 300, 1, 86400)
    if not window_min <= window_initial <= window_max:
        r.problems.append(
            f"window bounds must satisfy {PREFIX}WINDOW_MIN_SEC <= {PREFIX}WINDOW_INITIAL_SEC <= "
            f"{PREFIX}WINDOW_MAX_SEC (got {window_min}, {window_initial}, {window_max})"
        )

    start_at: datetime | None = None
    start_raw = r.text("START_AT")
    if start_raw is not None:
        try:
            start_at = parse_ts(start_raw)
        except ValueError:
            r.problems.append(f"{PREFIX}START_AT={start_raw!r} is not an ISO-8601 timestamp")

    hec_url_secret = r.ocid("HEC_URL_SECRET_OCID")
    hec_token_secret = r.ocid("HEC_TOKEN_SECRET_OCID")
    hec_url = r.text("HEC_URL")
    hec_token = r.text("HEC_TOKEN")
    if not hec_url_secret and not hec_url:
        r.problems.append(f"{PREFIX}HEC_URL_SECRET_OCID or {PREFIX}HEC_URL is required")
    if not hec_token_secret and not hec_token:
        r.problems.append(f"{PREFIX}HEC_TOKEN_SECRET_OCID or {PREFIX}HEC_TOKEN is required")
    tls_verify = r.boolean("HEC_TLS_VERIFY", True)
    if hec_url and not hec_url_secret:
        problem = check_hec_url(hec_url, tls_verify)
        if problem:
            r.problems.append(f"{PREFIX}HEC_URL {problem}")

    metrics_namespace = r.text("METRICS_NAMESPACE", "dsiem_forwarder") or "dsiem_forwarder"
    if not METRIC_NS_PATTERN.match(metrics_namespace) or metrics_namespace.startswith("oci_"):
        r.problems.append(
            f"{PREFIX}METRICS_NAMESPACE={metrics_namespace!r} must use letters, digits, underscore and not start "
            "with 'oci_'"
        )
    log_level = (r.text("LOG_LEVEL", DEFAULT_LOG_LEVEL) or DEFAULT_LOG_LEVEL).upper()
    if log_level not in LOG_LEVELS:
        r.problems.append(f"{PREFIX}LOG_LEVEL={log_level!r} is not one of {','.join(LOG_LEVELS)}")

    env_map: dict[str, str] = {}
    env_map_raw = r.text("TRAIL_ENV_MAP")
    if env_map_raw is not None:
        try:
            loaded = json.loads(env_map_raw)
            if not isinstance(loaded, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in loaded.items()
            ):
                raise ValueError("not an object of strings")
            env_map = loaded
        except ValueError as exc:
            r.problems.append(f"{PREFIX}TRAIL_ENV_MAP is not a JSON object of strings ({exc})")

    settings = Settings(
        environment=environment,
        worker_name=worker_name,
        stack_name=stack_name,
        source_compartment=source_compartment,
        partition_mode=mode,
        partition_targets=targets,
        partition_tag=partition_tag,
        partition_value=partition_value,
        partition_claimed=claimed,
        filter_max_chars=r.integer("FILTER_MAX_CHARS", 3000, 500, 8000),
        target_refresh_sec=r.integer("TARGET_REFRESH_SEC", 900, 60, 86400),
        page_limit=r.integer("PAGE_LIMIT", 2000, 100, 5000),
        list_limit=r.integer("LIST_LIMIT", 500, 10, 1000),
        settle_delay_sec=r.integer("SETTLE_DELAY_SEC", 180, 30, 3600),
        window_initial_sec=window_initial,
        window_min_sec=window_min,
        window_max_sec=window_max,
        window_page_budget=r.integer("WINDOW_PAGE_BUDGET", 20, 2, 500),
        poll_gap_sec=r.integer("POLL_GAP_SEC", 120, 10, 3600),
        start_at=start_at,
        start_from_history=r.boolean("START_FROM_HISTORY", False),
        api_timeout_sec=r.integer("API_TIMEOUT_SEC", 120, 10, 900),
        state_bucket=r.text("STATE_BUCKET", required=True) or "",
        state_prefix=r.text("STATE_PREFIX", f"dsiem/{worker_name}/") or f"dsiem/{worker_name}/",
        state_namespace=r.text("STATE_NAMESPACE"),
        hec_url_secret=hec_url_secret,
        hec_token_secret=hec_token_secret,
        hec_url=hec_url,
        hec_token=hec_token,
        hec_index=r.text("HEC_INDEX"),
        sourcetype_audit=r.text("HEC_SOURCETYPE_AUDIT", "oci:datasafe:audit") or "",
        sourcetype_heartbeat=r.text("HEC_SOURCETYPE_HEARTBEAT", "oci:datasafe:forwarder") or "",
        sourcetype_notice=r.text("HEC_SOURCETYPE_NOTICE", "oci:datasafe:notice") or "",
        hec_batch_max_bytes=r.integer("HEC_BATCH_MAX_BYTES", 524288, 4096, 10485760),
        hec_timeout_sec=r.integer("HEC_TIMEOUT_SEC", 30, 1, 300),
        hec_retry_max_sec=r.integer("HEC_RETRY_MAX_SEC", 120, 1, 3600),
        hec_reject_stop=r.integer("HEC_REJECT_STOP", 50, 1, 100000),
        hec_tls_verify=tls_verify,
        hec_ca_file=r.text("HEC_CA_FILE"),
        heartbeat_sec=r.integer("HEARTBEAT_SEC", 300, 30, 3600),
        metrics_compartment=r.ocid("METRICS_COMPARTMENT_OCID"),
        metrics_namespace=metrics_namespace,
        log_ocid=r.ocid("LOG_OCID"),
        log_level=log_level,
        recount_every_sec=r.integer("RECOUNT_EVERY_SEC", 1800, 0, 604800),
        recount_min_age_sec=r.integer("RECOUNT_MIN_AGE_SEC", 3600, 0, 2592000),
        recount_max_pages=r.integer("RECOUNT_MAX_PAGES", 25, 1, 10000),
        recount_keep=r.integer("RECOUNT_KEEP", 200, 1, 10000),
        recount_windows=r.integer("RECOUNT_WINDOWS", 1, 1, 100),
        trail_check_sec=r.integer("TRAIL_CHECK_SEC", 86400, 0, 2592000),
        trail_check_compartment=r.ocid("TRAIL_CHECK_COMPARTMENT_OCID", source_compartment) or "",
        trail_env_map=env_map,
        instance_principal=r.boolean("INSTANCE_PRINCIPAL", False),
        oci_config_file=r.text("OCI_CONFIG_FILE"),
        oci_profile=r.text("OCI_PROFILE", "DEFAULT") or "DEFAULT",
    )
    if r.problems:
        raise ConfigError(r.problems)
    return settings


def check_hec_url(url: str, tls_verify: bool) -> str | None:
    """Return a problem description for a HEC base URL, or None when it is usable."""
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return "must be an absolute URL like https://host:8088"
    if parsed.scheme != "https" and tls_verify:
        return "must use https unless DSIEM_HEC_TLS_VERIFY=false"
    return None
