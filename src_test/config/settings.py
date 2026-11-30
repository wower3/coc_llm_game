"""Side-effect-free configuration for new services and local tools."""

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parents[2]
THINKING_MODES = ("provider_default", "low", "disabled")


@dataclass(frozen=True)
class ModelSettings:
    model: str
    api_key: str = field(repr=False)
    base_url: str
    temperature: float
    timeout_seconds: float
    json_mode: bool = False
    thinking_mode: str = "provider_default"
    max_output_tokens: int = 8192

    def __post_init__(self):
        if self.thinking_mode not in THINKING_MODES:
            raise ValueError("thinking_mode must be provider_default, low or disabled")
        if type(self.max_output_tokens) is not int or not 256 <= self.max_output_tokens <= 65536:
            raise ValueError("max_output_tokens must be an integer between 256 and 65536")

    def require_connection(self) -> None:
        if not self.api_key or not self.base_url:
            raise ValueError("Model API key and URL must be configured")

    def thinking_parameters(self) -> dict:
        if self.thinking_mode == "low":
            return {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
        if self.thinking_mode == "disabled":
            return {"thinking": {"type": "disabled"}}
        return {}


@dataclass(frozen=True)
class DatabaseSettings:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    database: str

    def require_connection(self) -> None:
        if not all((self.host, self.user, self.password, self.database)):
            raise ValueError("Database connection fields must be configured")


@dataclass(frozen=True)
class Settings:
    director: ModelSettings
    summary: ModelSettings
    database: DatabaseSettings
    max_model_calls: int
    max_revisions: int
    runtime_table_prefix: str = "coc_"
    preparation_max_calls: int = 6
    preparation: ModelSettings | None = None
    review: ModelSettings | None = None
    narration: ModelSettings | None = None
    narration_render_mode: str = 'approved_source'

    def __post_init__(self):
        if self.narration_render_mode not in ('approved_source','model_rewrite'):
            raise ValueError('narration_render_mode must be approved_source or model_rewrite')


def load_settings(
    env_path: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Read .env and explicit environment overrides without mutating os.environ.

    Existing runtime services retain legacy loading until their migration.
    Pass an isolated file and environ={} for offline tests.
    """
    path = PROJECT_ROOT / ".env" if env_path is None else Path(env_path)
    values = {k: v for k, v in dotenv_values(path).items() if v is not None}
    values.update(os.environ if environ is None else environ)

    def integer(name: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(values.get(name, str(default)))
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be an integer") from None
        if not minimum <= value <= maximum:
            raise ValueError(f"{name} is out of range")
        return value

    def number(name: str, default: float, minimum: float, maximum: float) -> float:
        try:
            value = float(values.get(name, str(default)))
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a finite number") from None
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f"{name} is out of range")
        return value

    def boolean(name: str, default: bool) -> bool:
        value = str(values.get(name, str(default))).lower()
        if value not in ("true", "false"):
            raise ValueError(f"{name} must be true or false")
        return value == "true"

    timeout = number("COC_MODEL_TIMEOUT", 60.0, 0.1, 3600.0)
    return Settings(
        director=ModelSettings(
            model=values.get("COC_DIRECTOR_MODEL", "qwen-max"),
            api_key=values.get("COC_DIRECTOR_API_KEY", values.get("ALIYUN_API_KEY", "")),
            base_url=values.get("COC_DIRECTOR_BASE_URL", values.get("ALIYUN_URL", "")),
            temperature=number("COC_DIRECTOR_TEMPERATURE", 0.7, 0.0, 2.0),
            timeout_seconds=number("COC_DIRECTOR_TIMEOUT", timeout, 0.1, 3600.0),
            json_mode=boolean("COC_DIRECTOR_JSON_MODE", False),
            thinking_mode=values.get("COC_DIRECTOR_THINKING_MODE", "provider_default"),
            max_output_tokens=integer("COC_DIRECTOR_MAX_OUTPUT_TOKENS",8192,256,65536),
        ),
        summary=ModelSettings(
            model=values.get("COC_SUMMARY_MODEL", "Qwen/Qwen3-8B"),
            api_key=values.get("MODELSCOPE_API_KEY", ""),
            base_url=values.get("MODELSCOPE_URL", ""),
            temperature=number("COC_SUMMARY_TEMPERATURE", 0.7, 0.0, 2.0),
            timeout_seconds=timeout,
        ),
        database=DatabaseSettings(
            host=values.get("HOST", ""),
            port=integer("PORT", 3306, 1, 65535),
            user=values.get("USER", ""),
            password=values.get("MYSQL_PW", ""),
            database=values.get("DB_NAME", ""),
        ),
        max_model_calls=integer("COC_MAX_MODEL_CALLS", 6, 1, 100),
        max_revisions=integer("COC_MAX_REVISIONS", 4, 0, 20),
        narration_render_mode=values.get('COC_NARRATION_RENDER_MODE','approved_source'),
        runtime_table_prefix=values.get("COC_RUNTIME_TABLE_PREFIX", "coc_"),
        preparation_max_calls=integer("COC_PREPARATION_MAX_CALLS", 6, 2, 100),
        preparation=ModelSettings(
            model=values.get("COC_PREPARATION_MODEL", values.get("COC_DIRECTOR_MODEL", "qwen-max")),
            api_key=values.get("COC_PREPARATION_API_KEY", values.get("ALIYUN_API_KEY", "")),
            base_url=values.get("COC_PREPARATION_BASE_URL", values.get("ALIYUN_URL", "")),
            temperature=number("COC_PREPARATION_TEMPERATURE", number("COC_DIRECTOR_TEMPERATURE", 0.7, 0.0, 2.0), 0.0, 2.0),
            timeout_seconds=number("COC_PREPARATION_TIMEOUT", timeout, 0.1, 3600.0),
            json_mode=boolean("COC_PREPARATION_JSON_MODE", False),
            thinking_mode=values.get("COC_PREPARATION_THINKING_MODE", "provider_default"),
            max_output_tokens=integer("COC_PREPARATION_MAX_OUTPUT_TOKENS",8192,256,65536),
        ),
        review=ModelSettings(
            model=values.get("COC_REVIEW_MODEL",values.get("COC_DIRECTOR_MODEL","qwen-max")),
            api_key=values.get("COC_REVIEW_API_KEY",values.get("COC_DIRECTOR_API_KEY",values.get("ALIYUN_API_KEY",""))),
            base_url=values.get("COC_REVIEW_BASE_URL",values.get("COC_DIRECTOR_BASE_URL",values.get("ALIYUN_URL",""))),
            temperature=number("COC_REVIEW_TEMPERATURE",0.1,0.0,2.0),
            timeout_seconds=number("COC_REVIEW_TIMEOUT",number("COC_DIRECTOR_TIMEOUT",timeout,0.1,3600.0),0.1,3600.0),
            json_mode=boolean("COC_REVIEW_JSON_MODE",True),
            thinking_mode=values.get("COC_REVIEW_THINKING_MODE",values.get("COC_DIRECTOR_THINKING_MODE","provider_default")),
            max_output_tokens=integer("COC_REVIEW_MAX_OUTPUT_TOKENS",32768,256,65536),
        ),
        narration=ModelSettings(
            model=values.get("COC_NARRATION_MODEL",values.get("COC_DIRECTOR_MODEL","qwen-max")),
            api_key=values.get("COC_NARRATION_API_KEY",values.get("COC_DIRECTOR_API_KEY",values.get("ALIYUN_API_KEY",""))),
            base_url=values.get("COC_NARRATION_BASE_URL",values.get("COC_DIRECTOR_BASE_URL",values.get("ALIYUN_URL",""))),
            temperature=number("COC_NARRATION_TEMPERATURE",0.7,0.0,2.0),
            timeout_seconds=number("COC_NARRATION_TIMEOUT",number("COC_DIRECTOR_TIMEOUT",timeout,0.1,3600.0),0.1,3600.0),
            json_mode=boolean("COC_NARRATION_JSON_MODE",False),
            thinking_mode=values.get("COC_NARRATION_THINKING_MODE",values.get("COC_DIRECTOR_THINKING_MODE","provider_default")),
            max_output_tokens=integer("COC_NARRATION_MAX_OUTPUT_TOKENS",8192,256,65536),
        ),
    )
