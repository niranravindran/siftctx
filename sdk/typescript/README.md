# slimctx (TypeScript)

Use [Slimctx](../../README.md) from JavaScript and TypeScript. Compression runs
in the local Slimctx proxy, so start one first (`slimctx proxy`, `slimctx
service install`, or any `slimctx wrap …` session).

```sh
npm install slimctx
```

## Route an SDK through Slimctx

Compression then happens on every request, with no other code changes:

```ts
import Anthropic from "@anthropic-ai/sdk";
import OpenAI from "openai";
import { slimctxBaseURL } from "slimctx";

const anthropic = new Anthropic({ baseURL: slimctxBaseURL("anthropic") });
const openai = new OpenAI({ baseURL: slimctxBaseURL("openai") });
```

## Compress messages yourself

```ts
import { compress } from "slimctx";

const result = await compress(messages);              // Anthropic or OpenAI Chat
const r2 = await compress(input, { format: "input" }); // OpenAI Responses
console.log(result.tokensBefore, "->", result.tokensAfter);
send(result.messages);
```

The proxy address defaults to `http://127.0.0.1:8787`; override it with the
`SLIMCTX_URL` environment variable or the `proxyUrl` option.
