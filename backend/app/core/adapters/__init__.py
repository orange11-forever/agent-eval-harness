"""Agent adapter factories and target resolution."""

from .http_adapter import (
    HttpAgentSession,
    HttpTargetConfig,
    build_http_factory,
    missing_http_env_vars,
)
from .openai_adapter import (
    OpenAIChatSession,
    OpenAIChatTargetConfig,
    ToolSpec,
    build_openai_factory,
    missing_openai_env_vars,
    support_demo_tools,
)
from .python_adapter import configured_factory, load_factory
from .registry import (
    PythonTargetConfig,
    TargetConfigError,
    TargetNotFoundError,
    TargetRegistry,
    TargetsFile,
    load_registry,
)

__all__ = [
    "HttpAgentSession",
    "HttpTargetConfig",
    "OpenAIChatSession",
    "OpenAIChatTargetConfig",
    "PythonTargetConfig",
    "TargetConfigError",
    "TargetNotFoundError",
    "TargetRegistry",
    "TargetsFile",
    "ToolSpec",
    "build_http_factory",
    "build_openai_factory",
    "configured_factory",
    "load_factory",
    "load_registry",
    "missing_http_env_vars",
    "missing_openai_env_vars",
    "support_demo_tools",
]
