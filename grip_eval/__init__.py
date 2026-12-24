"""Shared utilities for GRIP model evaluation."""

from typing import Any

from .config import MODELS, PRICE_TABLE_USD_PER_MILLION

__all__ = ["MODELS", "PRICE_TABLE_USD_PER_MILLION", "load_manifest"]


def __getattr__(name: str) -> Any:
    if name == "load_manifest":
        from .manifest import load_manifest

        return load_manifest
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
