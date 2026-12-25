from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from scraper_orchestration.core.contracts import DataSensitivity, ScrapeTask


class SourceRunState(str, Enum):
    ACTIVE = "active"
    SOURCE_ONLY = "source_only"
    MANUAL = "manual"
    QUARANTINED = "quarantined"


class SourceTransport(str, Enum):
    JSON_API = "json_api"
    NDJSON = "ndjson"
    CSV = "csv"
    HTML = "html"
    XML = "xml"
    RSS_ATOM = "rss_atom"
    BINARY = "binary"


class SourceAccess(str, Enum):
    PUBLIC = "public"
    API_KEY = "api_key"
    LICENSED = "licensed"
    AUTHORIZED_SESSION = "authorized_session"


class QueryKind(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    DATE = "date"
    ENUM = "enum"


class QueryParameter(BaseModel):
    """Один проверенный параметр задачи и его точное wire-представление."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    wire_name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.\[\]-]{0,127}$")
    kind: QueryKind = QueryKind.STRING
    required: bool = False
    pattern: str | None = None
    allowed_values: list[str] = Field(default_factory=list, max_length=200)
    min_value: int | None = None
    max_value: int | None = None
    max_length: int = Field(default=256, ge=1, le=4_096)
    json_template: str | None = Field(default=None, max_length=4_096)

    @model_validator(mode="after")
    def validate_constraints(self) -> "QueryParameter":
        if self.kind == QueryKind.ENUM and not self.allowed_values:
            raise ValueError("enum query parameter requires allowed_values")
        if self.kind != QueryKind.ENUM and self.allowed_values:
            raise ValueError("allowed_values are only valid for enum parameters")
        if self.pattern is not None:
            if len(self.pattern) > 1_024:
                raise ValueError("query parameter pattern is too large")
            re.compile(self.pattern)
        if self.json_template is not None:
            if self.json_template.count("{value}") != 1:
                raise ValueError("json_template must contain exactly one {value} placeholder")
            try:
                json.loads(self.json_template.replace("{value}", json.dumps("sample")))
            except json.JSONDecodeError as exc:
                raise ValueError("json_template must render a JSON value") from exc
        if (
            self.min_value is not None
            and self.max_value is not None
            and self.min_value > self.max_value
        ):
            raise ValueError("min_value cannot exceed max_value")
        return self

    def validate_value(self, value: JsonValue) -> str:
        if isinstance(value, bool) or value is None or isinstance(value, (dict, list)):
            raise ValueError(f"query.{self.name} must be a scalar value")
        text = str(value).strip()
        if not text:
            raise ValueError(f"query.{self.name} must not be empty")
        if len(text) > self.max_length:
            raise ValueError(f"query.{self.name} exceeds max_length={self.max_length}")
        if self.kind == QueryKind.INTEGER:
            if not re.fullmatch(r"-?\d+", text):
                raise ValueError(f"query.{self.name} must be an integer")
            numeric = int(text)
            if self.min_value is not None and numeric < self.min_value:
                raise ValueError(f"query.{self.name} is below the allowed minimum")
            if self.max_value is not None and numeric > self.max_value:
                raise ValueError(f"query.{self.name} exceeds the allowed maximum")
            text = str(numeric)
        elif self.kind == QueryKind.DATE:
            try:
                date.fromisoformat(text)
            except ValueError as exc:
                raise ValueError(f"query.{self.name} must use YYYY-MM-DD") from exc
        elif self.kind == QueryKind.ENUM and text not in self.allowed_values:
            raise ValueError(f"query.{self.name} is not in the reviewed value set")
        if self.pattern is not None and re.fullmatch(self.pattern, text) is None:
            raise ValueError(f"query.{self.name} does not match the reviewed pattern")
        if self.json_template is not None:
            return self.json_template.replace("{value}", json.dumps(text, ensure_ascii=False))
        return text


class RegionalSourceProfile(BaseModel):
    """Проверенные metadata источника: policy, а не input от scraper-а."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    profile_revision: str = Field(pattern=r"^v[1-9][0-9]*$")
    source_id: str = Field(pattern=r"^[a-z]{2}_[a-z0-9][a-z0-9_]{1,62}$")
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    region_codes: list[str] = Field(default_factory=list, max_length=500)
    title: str = Field(min_length=1, max_length=300)
    owner: str = Field(min_length=1, max_length=300)
    homepage_url: AnyHttpUrl
    endpoint_url: AnyHttpUrl | None = None
    transport: SourceTransport
    run_state: SourceRunState
    access: SourceAccess
    method: Literal["GET"] = "GET"
    automated_collection_allowed: bool = False
    robots_policy: Literal[
        "api_or_dataset",
        "explicitly_allowed",
        "operator_review_required",
        "not_applicable",
    ]
    terms_url: AnyHttpUrl | None = None
    license_name: str | None = Field(default=None, max_length=200)
    license_url: AnyHttpUrl | None = None
    auth_header_name: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z][A-Za-z0-9-]{0,63}$",
    )
    auth_env_var: str | None = Field(
        default=None,
        pattern=r"^[A-Z][A-Z0-9_]{1,127}$",
    )
    auth_query_name: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z][A-Za-z0-9_.\[\]-]{0,127}$",
    )
    auth_query_env_var: str | None = Field(
        default=None,
        pattern=r"^[A-Z][A-Z0-9_]{1,127}$",
    )
    query_parameters: list[QueryParameter] = Field(default_factory=list, max_length=100)
    static_query: dict[str, str] = Field(default_factory=dict)
    content_types: list[str] = Field(default_factory=list, max_length=20)
    allow_redirect_hosts: list[str] = Field(default_factory=list, max_length=20)
    languages: list[str] = Field(default_factory=list, max_length=30)
    data_classes: list[
        Literal[
            "aggregate",
            "organization",
            "public_official",
            "public_channel",
            "person",
            "geospatial",
            "document",
        ]
    ] = Field(default_factory=list)
    source_schema: str = Field(min_length=1, max_length=200)
    sensitivity: DataSensitivity = DataSensitivity.RESTRICTED
    retention_days: int = Field(default=90, ge=1, le=3_650)
    max_response_bytes: int = Field(default=5_000_000, ge=1_024, le=50_000_000)
    requests_per_minute: int = Field(default=12, ge=1, le=600)
    verified_at: date
    verification_urls: list[AnyHttpUrl] = Field(min_length=1, max_length=20)
    notes: str | None = Field(default=None, max_length=4_000)
    challenge_policy: Literal["fail_closed"] = "fail_closed"

    @field_validator("query_parameters")
    @classmethod
    def unique_query_parameters(
        cls,
        parameters: list[QueryParameter],
    ) -> list[QueryParameter]:
        names = [item.name for item in parameters]
        wire_names = [item.wire_name for item in parameters]
        if len(names) != len(set(names)):
            raise ValueError("query parameter names must be unique")
        if len(wire_names) != len(set(wire_names)):
            raise ValueError("query wire names must be unique")
        return parameters

    @field_validator("allow_redirect_hosts")
    @classmethod
    def normalize_redirect_hosts(cls, hosts: list[str]) -> list[str]:
        normalized: list[str] = []
        for host in hosts:
            value = host.strip().lower().rstrip(".")
            if not value or ":" in value or "/" in value:
                raise ValueError("allow_redirect_hosts entries must be DNS hostnames")
            normalized.append(value)
        return list(dict.fromkeys(normalized))

    @model_validator(mode="after")
    def validate_execution_policy(self) -> "RegionalSourceProfile":
        if self.run_state == SourceRunState.ACTIVE:
            if not self.automated_collection_allowed:
                raise ValueError("active source must allow automated collection")
            if self.endpoint_url is None:
                raise ValueError("active source requires endpoint_url")
            if self.robots_policy == "operator_review_required":
                raise ValueError("active source cannot await robots/operator review")
        if self.automated_collection_allowed and self.endpoint_url is None:
            raise ValueError("automated source requires endpoint_url")
        if self.access == SourceAccess.PUBLIC:
            if any(
                value is not None
                for value in (
                    self.auth_header_name,
                    self.auth_env_var,
                    self.auth_query_name,
                    self.auth_query_env_var,
                )
            ):
                raise ValueError("public source cannot declare authentication")
        else:
            header_auth = self.auth_header_name is not None or self.auth_env_var is not None
            query_auth = self.auth_query_name is not None or self.auth_query_env_var is not None
            if header_auth and query_auth:
                raise ValueError("source authentication must use a header or query, not both")
            if header_auth and (self.auth_header_name is None or self.auth_env_var is None):
                raise ValueError("header authentication requires name and env var")
            if query_auth and (
                self.auth_query_name is None or self.auth_query_env_var is None
            ):
                raise ValueError("query authentication requires name and env var")
            if (
                self.run_state == SourceRunState.ACTIVE
                and not header_auth
                and not query_auth
            ):
                raise ValueError("authenticated source requires a reviewed credential binding")
        if self.access in {SourceAccess.LICENSED, SourceAccess.AUTHORIZED_SESSION}:
            if self.run_state == SourceRunState.ACTIVE:
                raise ValueError(
                    "licensed/session sources stay source_only until a dedicated adapter is reviewed"
                )
        return self

    def validated_query(self, task: ScrapeTask) -> dict[str, str]:
        raw_query = task.payload.get("query", {})
        if not isinstance(raw_query, dict):
            raise ValueError("payload.query must be a JSON object")
        definitions = {item.name: item for item in self.query_parameters}
        unknown = sorted(set(raw_query) - set(definitions))
        if unknown:
            raise ValueError(f"unreviewed query parameters: {unknown}")
        missing = sorted(
            item.name
            for item in self.query_parameters
            if item.required and item.name not in raw_query
        )
        if missing:
            raise ValueError(f"missing required query parameters: {missing}")
        validated = dict(self.static_query)
        for name, value in raw_query.items():
            definition = definitions[name]
            validated[definition.wire_name] = definition.validate_value(value)
        return validated

    def verify_task_target(self, task: ScrapeTask) -> None:
        if self.endpoint_url is None:
            raise ValueError("source has no automated endpoint")
        expected = urlsplit(str(self.endpoint_url))
        supplied = urlsplit(str(task.target_url))
        expected_port = expected.port or (443 if expected.scheme == "https" else 80)
        supplied_port = supplied.port or (443 if supplied.scheme == "https" else 80)
        if (
            supplied.scheme.lower() != expected.scheme.lower()
            or (supplied.hostname or "").lower() != (expected.hostname or "").lower()
            or supplied_port != expected_port
            or supplied.path.rstrip("/") != expected.path.rstrip("/")
            or supplied.query
            or supplied.fragment
        ):
            raise ValueError("target_url must exactly match the reviewed profile endpoint")


class RegionalSourceCatalog:
    def __init__(self, profiles: list[RegionalSourceProfile]) -> None:
        by_id: dict[str, RegionalSourceProfile] = {}
        for profile in profiles:
            if profile.source_id in by_id:
                raise ValueError(f"duplicate regional source_id: {profile.source_id}")
            by_id[profile.source_id] = profile
        self._profiles = by_id
        canonical = [
            profile.model_dump(mode="json")
            for profile in sorted(profiles, key=lambda item: item.source_id)
        ]
        payload = json.dumps(
            canonical,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self.revision = "sha256:" + hashlib.sha256(payload).hexdigest()

    @classmethod
    def from_directory(cls, directory: str | Path) -> "RegionalSourceCatalog":
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"regional source catalog directory does not exist: {root}")
        profiles: list[RegionalSourceProfile] = []
        paths = sorted(root.glob("*.json"))
        if not paths:
            raise ValueError(f"regional source catalog is empty: {root}")
        for path in paths:
            parsed: Any = json.loads(path.read_text(encoding="utf-8"))
            entries = parsed if isinstance(parsed, list) else [parsed]
            if not entries:
                raise ValueError(f"regional source catalog file is empty: {path}")
            profiles.extend(RegionalSourceProfile.model_validate(item) for item in entries)
        return cls(profiles)

    def get(self, source_id: str) -> RegionalSourceProfile:
        try:
            return self._profiles[source_id]
        except KeyError as exc:
            raise ValueError(f"unknown regional source_id: {source_id}") from exc

    def active(self, source_id: str) -> RegionalSourceProfile:
        profile = self.get(source_id)
        if profile.run_state != SourceRunState.ACTIVE:
            raise ValueError(
                f"regional source {source_id!r} is not active: {profile.run_state.value}"
            )
        return profile

    def profiles(self) -> tuple[RegionalSourceProfile, ...]:
        return tuple(self._profiles[key] for key in sorted(self._profiles))
