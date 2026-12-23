"""`siftctx discover`: which tool output still costs tokens, and what would help."""

from __future__ import annotations

from siftctx.pipeline import MEMORY_TOOLS, RETRIEVE_TOOL, _is_read, is_edit

REASONS = {
    "protected": "never compressed",
    "recent": "too recent",
    "below_threshold": "below the size limit",
    "saved_little": "compressing saved too little",
    "compressed_little": "compressed, over half still sent",
}
DAY = 86400


def advice(tool: str, reason: str, kind: str) -> dict[str, str | None]:
    """The setting that would shrink these results, if there is one.

    Never a setting for edit tools: their results stay exact.
    """
    setting = hint = None
    if is_edit(tool):
        hint = "kept exact: edits depend on it"
    elif RETRIEVE_TOOL in tool or any(m in tool for m in MEMORY_TOOLS):
        hint = "the agent asked Siftctx for this text"
    elif reason == "protected":
        if _is_read(tool):
            setting = "compression.aggressive"
            hint = "true compresses old file reads; recent ones stay exact"
        else:
            setting = "compression.protected_tools"
            hint = "you listed this tool; remove it if exact text isn't needed"
    elif reason == "recent":
        if _is_read(tool):
            setting, hint = "compression.keep_fresh", "a lower number compresses reads sooner"
        else:
            setting, hint = "compression.protect_recent", "0 compresses results right away"
    elif reason == "below_threshold":
        name = "code_min_tokens" if kind == "code" else "min_tokens"
        setting, hint = f"compression.{name}", "a lower number includes smaller results"
    else:
        setting, hint = "rules", "drop lines you never need; preview with `siftctx rules test`"
    return {"setting": setting, "hint": hint}


def print_report(report: dict, days: float, limit: int = 15) -> None:
    rows = report["rows"]
    if not rows:
        print("Nothing recorded yet. Use your agents through Siftctx, then run this again.")
        return
    print(f"Tool output still sent in the last {days:g} days, each distinct output counted once\n")
    print(f"{'Tool':28} {'Why':33} {'Type':7} {'Outputs':>7} {'Tokens':>10} {'Share':>6}")
    print("-" * 96)
    for r in rows[:limit]:
        tool = r["tool"] if len(r["tool"]) <= 28 else r["tool"][:27] + "…"
        print(
            f"{tool:28} {REASONS[r['reason']]:33} {r['kind']:7} {r['outputs']:>7,}"
            f" {r['tokens']:>10,} {r['percent']:>5.1f}%"
        )
    if len(rows) > limit:
        rest = sum(r["tokens"] for r in rows[limit:])
        print(f"{len(rows) - limit} more rows, {rest:,} tokens (--json lists all)")
    tips: dict[tuple[str, str], list[str]] = {}
    for r in rows[:limit]:
        if r["setting"]:
            tools = tips.setdefault((r["setting"], r["hint"]), [])
            if r["tool"] not in tools:
                tools.append(r["tool"])
    if tips:
        print("\nSettings that would help (~/.siftctx/config.toml):")
        for (setting, hint), tools in tips.items():
            print(f"  {setting}: {hint}\n      for {', '.join(tools)}")
    print(
        "\nTokens are the size of each output, not what you were billed: agents resend"
        "\nhistory every turn, mostly from the provider's cache. Small outputs (under about"
        "\n200 tokens) aren't recorded. Compressing more can hide details an agent needs."
    )
