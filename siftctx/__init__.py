"""Siftctx: compress LLM context before it reaches the model."""

from siftctx.pipeline import (
    CompressResult,
    Settings,
    compress,
    compress_contents,
    compress_input,
)

__all__ = ["compress", "compress_input", "compress_contents", "CompressResult", "Settings"]
__version__ = "0.2.1"
