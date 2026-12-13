export interface ModelInfo {
  id: string;
  owned_by?: string;
}

export type ChatRole = "user" | "assistant" | "system";

export interface ChatMessage {
  role: ChatRole;
  content: string;
}

export interface UsageInfo {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  requests: number;
  cache_hits: number;
  cost_usd: number;
  budget?: {
    used?: number;
    budget?: number;
    remaining?: number;
  };
}

export interface ChatChunk {
  choices?: Array<{ delta?: { content?: string }; finish_reason?: string | null }>;
  error?: { message?: string };
}