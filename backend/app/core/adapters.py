"""Resolve a local adapter named by the operator, outside the request payload."""
import importlib
import os
from collections.abc import Callable


def configured_factory() -> Callable:
    spec = os.getenv("HARNESS_AGENT_FACTORY", "")
    module_name, separator, attribute = spec.partition(":")
    if not separator or not all(part.isidentifier() for part in module_name.split(".")) or not attribute.isidentifier():
        raise ValueError("Set HARNESS_AGENT_FACTORY to module:factory for a custom agent.")
    try:
        factory = getattr(importlib.import_module(module_name), attribute)
    except (ImportError, AttributeError) as exc:
        raise ValueError("The configured agent factory could not be imported.") from exc
    if not callable(factory):
        raise ValueError("The configured agent factory must be callable.")
    return factory
