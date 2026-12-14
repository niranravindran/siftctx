# siftctx (TypeScript)

Use [Siftctx](../../README.md) from JavaScript and TypeScript. Compression runs
in the local Siftctx proxy, so start one first (`siftctx proxy`, `siftctx
service install`, or any `siftctx wrap …` session).

```sh
npm install siftctx
```

## Route an SDK through Siftctx

Compression then happens on every request, with no other code changes:

```ts
import Anthropic from "@anthropic-ai/sdk";
import OpenAI from "openai";
import { siftctxBaseURL } from "siftctx";

const anthropic = new Anthropic({ baseURL: siftctxBaseURL("anthropic") });
const openai = new OpenAI({ baseURL: siftctxBaseURL("openai") });
```

## Compress messages yourself

```ts
import { compress } from "siftctx";

const result = await compress(messages);              // Anthropic or OpenAI Chat
const r2 = await compress(input, { format: "input" }); // OpenAI Responses
console.log(result.tokensBefore, "->", result.tokensAfter);
send(result.messages);
```

The proxy address defaults to `http://127.0.0.1:8787`; override it with the
`SIFTCTX_URL` environment variable or the `proxyUrl` option.
