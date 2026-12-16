"""Siftctx: compress LLM context before it reaches the model."""

from siftctx.pipeline import (
    CompressResult,
    Settings,
    compress,
    compress_contents,
    compress_input,
)

__all__ = ["compress", "compress_input", "compress_contents", "CompressResult", "Settings"]
try:  # one source of truth: the version in pyproject.toml, as installed
    from importlib.metadata import PackageNotFoundError, version

    __version__ = version("siftctx")
except PackageNotFoundError:  # running from a source tree that isn't installed
    __version__ = "0.0.0+unknown"
