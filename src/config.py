"""DriftOps configuration module.

Provides strongly typed configuration management parsed from environment variables
and .env files using pydantic-settings.

Project ID: F26-176-DriftOps
"""

from functools import lru_cache
from typing import Any, Dict, Optional
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration and gate thresholds for DriftOps."""

    # PostgreSQL Connection
    POSTGRES_HOST: str = Field(
        default="localhost",
        description="PostgreSQL hostname or IP address",
    )
    POSTGRES_PORT: int = Field(
        default=5432,
        ge=1,
        le=65535,
        description="PostgreSQL port number",
    )
    POSTGRES_USER: str = Field(
        default="postgres",
        description="PostgreSQL user",
    )
    POSTGRES_PASSWORD: str = Field(
        default="postgres",
        description="PostgreSQL password",
    )
    POSTGRES_DB: str = Field(
        default="driftops_db",
        description="PostgreSQL database name",
    )

    # Docker Sandbox Settings
    DOCKER_SOCKET: str = Field(
        default="unix:///var/run/docker.sock",
        description="Docker daemon socket URI or Windows named pipe",
    )
    SANDBOX_POSTGRES_IMAGE: str = Field(
        default="postgres:15-alpine",
        description="Base Docker image for ephemeral sandbox PostgreSQL instances",
    )

    # Risk Gate Thresholds
    HARD_GATE_C_AST_FLOOR: float = Field(
        default=0.80,
        ge=0.0,
        le=1.0,
        description="Minimum structural AST similarity score (C_AST) required to pass the hard gate",
    )
    TIER_1_MAX_RISK: float = Field(
        default=0.30,
        ge=0.0,
        le=1.0,
        description="Tier 1 autonomous repair when R < TIER_1_MAX_RISK",
    )
    TIER_2_MAX_RISK: float = Field(
        default=0.70,
        ge=0.0,
        le=1.0,
        description="Tier 2 bounded review when TIER_1_MAX_RISK <= R < TIER_2_MAX_RISK; Tier 3 at or above",
    )

    # Risk Score Model: R = w_D * D_impact + w_U * U_ast + w_T * T_risk
    RISK_WEIGHT_D_IMPACT: float = Field(
        default=0.4,
        ge=0.0,
        le=1.0,
        description="Weight of the logarithmic DAG blast radius D_impact in R",
    )
    RISK_WEIGHT_U_AST: float = Field(
        default=0.4,
        ge=0.0,
        le=1.0,
        description="Weight of the floor-rescaled structural uncertainty U_ast in R",
    )
    RISK_WEIGHT_T_RISK: float = Field(
        default=0.2,
        ge=0.0,
        le=1.0,
        description="Weight of the type-cast risk T_risk = 1 - T_compat in R",
    )
    D_IMPACT_N_SAT: int = Field(
        default=10,
        ge=1,
        description="Downstream model count at which D_impact saturates to 1.0",
    )

    # GitHub & App Settings
    GITHUB_TOKEN: Optional[str] = Field(
        default="mock_token",
        description="GitHub personal access or app token for status checks and PR comments",
    )
    github_repo: str = Field(
        default="owner/F26-176-DriftOps",
        description="Target GitHub repository in 'owner/repo' format",
    )
    github_base_branch: str = Field(
        default="main",
        description="Base target branch for DriftOps Pull Requests",
    )
    DRIFTOPS_WEBHOOK_SECRET: Optional[str] = Field(
        default=None,
        description=(
            "Shared secret required in the X-DriftOps-Secret header of every webhook call. "
            "If unset, the webhook endpoint refuses all requests (fail closed)."
        ),
    )
    LOG_LEVEL: str = Field(
        default="INFO",
        description="Application logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_github_aliases(cls, data: Any) -> Any:
        """Allow both uppercase and lowercase GitHub configuration keys."""
        if isinstance(data, dict):
            normalized: Dict[str, Any] = dict(data)
            if "github_token" in normalized and "GITHUB_TOKEN" not in normalized:
                normalized["GITHUB_TOKEN"] = normalized.pop("github_token")
            if "GITHUB_REPO" in normalized and "github_repo" not in normalized:
                normalized["github_repo"] = normalized.pop("GITHUB_REPO")
            if "GITHUB_BASE_BRANCH" in normalized and "github_base_branch" not in normalized:
                normalized["github_base_branch"] = normalized.pop("GITHUB_BASE_BRANCH")
            return normalized
        return data

    @property
    def github_token(self) -> Optional[str]:
        """Return configured GitHub token, or None if unset or mock placeholder."""
        if not self.GITHUB_TOKEN or self.GITHUB_TOKEN == "mock_token":
            return None
        return self.GITHUB_TOKEN

    @field_validator("LOG_LEVEL")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        valid_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper_v = v.upper()
        if upper_v not in valid_levels:
            raise ValueError(f"Invalid LOG_LEVEL '{v}'. Must be one of {valid_levels}")
        return upper_v

    @field_validator("TIER_2_MAX_RISK")
    @classmethod
    def validate_tier_order(cls, v: float, info) -> float:
        tier_1 = info.data.get("TIER_1_MAX_RISK", 0.30)
        if v < tier_1:
            raise ValueError(f"TIER_2_MAX_RISK ({v}) cannot be lower than TIER_1_MAX_RISK ({tier_1})")
        return v

    @model_validator(mode="after")
    def validate_risk_weights(self) -> "Settings":
        """Risk weights must sum to 1.0 so that R stays within [0, 1]."""
        total = self.RISK_WEIGHT_D_IMPACT + self.RISK_WEIGHT_U_AST + self.RISK_WEIGHT_T_RISK
        if abs(total - 1.0) > 1e-6:
            raise ValueError(
                f"Risk weights must sum to 1.0 (RISK_WEIGHT_D_IMPACT + RISK_WEIGHT_U_AST + "
                f"RISK_WEIGHT_T_RISK = {total:.4f})"
            )
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def postgres_uri(self) -> str:
        """Construct standard PostgreSQL connection URI."""
        return (
            f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@"
            f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


@lru_cache
def get_settings() -> Settings:
    """Retrieve cached singleton Settings instance."""
    return Settings()
