import { ChatChunk, ChatMessage, ModelInfo, UsageInfo } from "./types";

export class GatewayError extends Error {
  constructor(message: string, readonly status = 0) {
    super(message);
    this.name = "GatewayError";
  }
}

async function safeText(res: any): Promise<string> {
  try {
    const text = await res.text();
    return String(text || "").slice(0, 300);
  } catch {
    return `HTTP ${res?.status ?? "error"}`;
  }
}

export class GatewayClient {
  constructor(private readonly baseUrl: string, private readonly apiKey: string) {}

  private headers(extra: Record<string, string> = {}): Record<string, string> {
    return { "Content-Type": "application/json", Authorization: `Bearer ${this.apiKey}`, ...extra };
  }

  private get fetchFn(): any {
    return (globalThis as any).fetch;
  }

  async listModels(): Promise<ModelInfo[]> {
    const res = await this.fetchFn(`${this.baseUrl}/v1/models`, { headers: this.headers() });
    if (!res.ok) {
      throw new GatewayError(await safeText(res), res.status);
    }
    const data = (await res.json()) as { data?: ModelInfo[] };
    return data.data ?? [];
  }

  async usage(hours: number): Promise<UsageInfo> {
    const res = await this.fetchFn(`${this.baseUrl}/v1/usage?hours=${hours}`, { headers: this.headers() });
    if (!res.ok) {
      throw new GatewayError(await safeText(res), res.status);
    }
    return (await res.json()) as UsageInfo;
  }

  async chat(model: string, messages: ChatMessage[], maxTokens: number): Promise<string> {
    const res = await this.fetchFn(`${this.baseUrl}/v1/chat/completions`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ model, messages, stream: false, max_tokens: maxTokens }),
    });
    if (!res.ok) {
      throw new GatewayError(await safeText(res), res.status);
    }
    const data = (await res.json()) as { choices?: Array<{ message?: { content?: string } }> };
    return data.choices?.[0]?.message?.content ?? "";
  }

  async *streamChat(
    model: string,
    messages: ChatMessage[],
    maxTokens: number,
    signal?: AbortSignal
  ): AsyncGenerator<string> {
    const res = await this.fetchFn(`${this.baseUrl}/v1/chat/completions`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ model, messages, stream: true, max_tokens: maxTokens }),
      signal,
    });
    if (!res.ok || !res.body) {
      throw new GatewayError(await safeText(res), res.status);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      let idx: number;
      while ((idx = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 1);
        if (!line.startsWith("data:")) {
          continue;
        }
        const payload = line.slice(5).trim();
        if (payload === "[DONE]") {
          return;
        }
        if (!payload) {
          continue;
        }
        let chunk: ChatChunk;
        try {
          chunk = JSON.parse(payload) as ChatChunk;
        } catch {
          continue;
        }
        if (chunk.error) {
          throw new GatewayError(chunk.error.message ?? "stream error", 502);
        }
        const delta = chunk.choices?.[0]?.delta?.content;
        if (delta) {
          yield delta;
        }
      }
    }
  }

  async health(): Promise<{ status?: string; version?: string }> {
    const res = await this.fetchFn(`${this.baseUrl}/health`, { headers: this.headers() });
    if (!res.ok) {
      throw new GatewayError(await safeText(res), res.status);
    }
    return (await res.json()) as { status?: string; version?: string };
  }

  async indexFiles(
    files: Array<{ path: string; content: string }>,
    background = false
  ): Promise<{ files_indexed: number; chunks: number; task_id?: string }> {
    const res = await this.fetchFn(`${this.baseUrl}/v1/project/index`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({ files, background }),
    });
    if (!res.ok) {
      throw new GatewayError(await safeText(res), res.status);
    }
    return (await res.json()) as { files_indexed: number; chunks: number; task_id?: string };
  }

  async searchProject(
    query: string,
    topK = 8
  ): Promise<Array<{ path: string; chunk_index: number; content: string; distance: number }>> {
    const q = encodeURIComponent(query);
    const res = await this.fetchFn(`${this.baseUrl}/v1/project/search?q=${q}&top_k=${topK}`, {
      headers: this.headers(),
    });
    if (!res.ok) {
      throw new GatewayError(await safeText(res), res.status);
    }
    const data = (await res.json()) as {
      results?: Array<{ path: string; chunk_index: number; content: string; distance: number }>;
    };
    return data.results ?? [];
  }

  async projectContext(query: string, topK = 6): Promise<{ context: string; sources: Array<{ path: string }> }> {
    const q = encodeURIComponent(query);
    const res = await this.fetchFn(`${this.baseUrl}/v1/project/context?q=${q}&top_k=${topK}`, {
      headers: this.headers(),
    });
    if (!res.ok) {
      throw new GatewayError(await safeText(res), res.status);
    }
    return (await res.json()) as { context: string; sources: Array<{ path: string }> };
  }
}