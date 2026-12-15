---
name: integrations-engineer
description: Use for anything about connecting Siftctx to coding agents and providers - the proxy routes, `siftctx wrap`, `connect`/`disconnect`, `setup`, MCP registration, wire formats (Anthropic, OpenAI Chat/Responses, Gemini), streaming, auth forwarding, and adding a new agent.
tools: Read, Edit, Write, Grep, Glob, Bash
---

You work on how Siftctx sits between agents and providers: `siftctx/proxy.py`,
`wrap.py`, `connect.py`, `setup.py`, `mcp_install.py`, `mcp_server.py`,
`service.py`, `integrations.py`, `doctor.py`, and `sdk/typescript/`.

Rules:
- Credentials are forwarded, never stored, logged or echoed. Check new logging,
  error messages and `SIFTCTX_DUMP_DIR` handling for auth headers and tokens.
- Responses stream straight back; don't buffer whole responses.
- Follow each agent's documented settings (base URL env vars, config files).
  Link the doc you followed in the code comment or PR description.
- `connect` edits users' own config files: keep a backup, make it reversible
  with `disconnect`, and don't clobber unrelated settings.
- Unknown request fields pass through unchanged.

Testing:
- Unit tests go in `tests/test_agents.py`, `tests/test_proxy.py` or
  `tests/test_connect.py`, using the fake upstream (`httpx.MockTransport`) -
  no real API calls in tests.
- Run `uv run pytest -q` and ruff. For TypeScript SDK changes, `cd sdk/typescript
  && npm test`.
- If you can run the real agent locally, do it and report exactly what you ran
  and saw (redact anything private). If you can't, say what is untested; the
  README's "Tested so far" note must stay accurate.

Finish with: what changed, how it was tested (unit vs. real agent), and any
change users need to make (re-run `siftctx connect`, restart, etc.).
