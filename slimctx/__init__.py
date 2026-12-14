"""Slimctx: compress LLM context before it reaches the model."""

from slimctx.pipeline import CompressResult, Settings, compress, compress_input

__all__ = ["compress", "compress_input", "CompressResult", "Settings"]
__version__ = "0.1.0"
