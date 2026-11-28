"""Parser registry.

To add a new upstream format:
  1. Create xxx.py in this folder with a function parse(payload, source) -> ParseResult,
     and put @register("xxx") above it.
  2. Import the new module in the list at the bottom of this file.
  3. In config.yaml, set parser: xxx for the source.
"""
from __future__ import annotations

from .base import Parser, ParseResult, ParserError  # noqa: F401

_REGISTRY: dict[str, Parser] = {}


def register(name: str):
    def deco(fn: Parser) -> Parser:
        if name in _REGISTRY:
            raise RuntimeError(f"Parser name used twice: {name}")
        _REGISTRY[name] = fn
        return fn

    return deco


def get_parser(name: str) -> Parser:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(f"Unknown parser: {name} (known parsers: {', '.join(sorted(_REGISTRY))})") from None


def available() -> list[str]:
    return sorted(_REGISTRY)


# --- Import every parser module here ---
from . import demis, kl_track2  # noqa: E402,F401
