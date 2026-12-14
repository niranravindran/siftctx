/**
 * Slimctx TypeScript client.
 *
 * Compression runs in the local Slimctx proxy (`slimctx proxy`, or any
 * `slimctx wrap ...` session). This package talks to it over HTTP, so JS/TS
 * apps get exactly the same compression as the Python library.
 *
 * Two ways to use it:
 *  1. Route an SDK through the proxy (compression happens automatically):
 *       new Anthropic({ baseURL: slimctxBaseURL("anthropic") })
 *       new OpenAI({ baseURL: slimctxBaseURL("openai") })
 *  2. Compress messages yourself, then send them anywhere:
 *       const { messages } = await compress(myMessages)
 */

export const DEFAULT_PROXY = "http://127.0.0.1:8787";

export type Provider = "anthropic" | "openai" | "copilot" | "gemini";

export interface CompressedItem {
  ref: string | null;
  tool: string | null;
  kind: string;
  tokens_before: number;
  tokens_after: number;
}

export interface CompressResult<T = unknown> {
  messages: T[];
  tokensBefore: number;
  tokensAfter: number;
  tokensSaved: number;
  compressionRatio: number;
  items: CompressedItem[];
}

export interface Options {
  /** Proxy address. Defaults to SLIMCTX_URL or http://127.0.0.1:8787. */
  proxyUrl?: string;
  /** Request format: Anthropic/OpenAI Chat `messages` (default), Responses `input`, Gemini `contents`. */
  format?: "messages" | "input" | "contents";
  fetch?: typeof fetch;
}

function proxyUrl(opts?: Options): string {
  const env = typeof process !== "undefined" ? process.env?.SLIMCTX_URL : undefined;
  return (opts?.proxyUrl ?? env ?? DEFAULT_PROXY).replace(/\/+$/, "");
}

/** Base URL to give an SDK client so its requests go through Slimctx. */
export function slimctxBaseURL(provider: Provider, opts?: Options): string {
  const base = proxyUrl(opts);
  switch (provider) {
    case "anthropic":
      return base;
    case "openai":
      return `${base}/v1`;
    case "copilot":
      return `${base}/copilot`;
    case "gemini":
      return `${base}/gemini`;
  }
}

/** Compress a conversation through the local proxy. The input is not modified. */
export async function compress<T = unknown>(
  conversation: T[],
  opts?: Options,
): Promise<CompressResult<T>> {
  const key = opts?.format ?? "messages";
  const doFetch = opts?.fetch ?? fetch;
  const res = await doFetch(`${proxyUrl(opts)}/slimctx/api/compress`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ [key]: conversation }),
  });
  if (!res.ok) {
    throw new Error(`Slimctx compress failed: HTTP ${res.status} ${await res.text()}`);
  }
  const data = (await res.json()) as Record<string, unknown>;
  return {
    messages: data[key] as T[],
    tokensBefore: data.tokens_before as number,
    tokensAfter: data.tokens_after as number,
    tokensSaved: data.tokens_saved as number,
    compressionRatio: data.compression_ratio as number,
    items: data.items as CompressedItem[],
  };
}

/** True if a Slimctx proxy is answering at the configured address. */
export async function isRunning(opts?: Options): Promise<boolean> {
  try {
    const res = await (opts?.fetch ?? fetch)(`${proxyUrl(opts)}/slimctx/health`);
    return res.ok && ((await res.json()) as { service?: string }).service === "slimctx";
  } catch {
    return false;
  }
}
