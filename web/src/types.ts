export type DomainName = "code" | "database" | "infra" | "devsecops" | "office";
export type ModeName = "auto" | "fast" | "deep" | "offensive";
export type RoleName = "admin" | "dba_ro" | "secops" | "qa" | "viewer";

export interface UserProfile {
  user_id: string;
  display_name: string;
  role: RoleName;
  allowed_domains: DomainName[];
  allowed_modes: ModeName[];
  can_ingest_rag: boolean;
  can_view_stats: boolean;
  can_use_live_mcp: boolean;
  rpm_limit: number;
  daily_token_budget: number;
  tokens_used_today: number;
  tokens_remaining_today: number;
  budget_date: string;
}

export interface SessionSummary {
  session_id: string;
  domain: string;
  title: string;
  updated_at?: string | null;
}

export interface TokenUsage {
  input_tokens: number;
  output_tokens: number;
  reasoning_tokens?: number;
  total_tokens: number;
}

export interface BudgetSnapshot {
  date: string;
  used: number;
  budget: number;
  remaining: number;
}

export interface TurnMeta {
  actor_id?: string;
  role_used?: string;
  domain_used?: string;
  execution_path?: string;
  model_used?: string;
  router_skipped?: boolean;
  session_id?: string;
  latency_ms?: number;
  token_usage?: TokenUsage;
  budget?: BudgetSnapshot;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  meta?: TurnMeta;
  error?: string;
}

export interface KnowledgeDoc {
  id: number;
  owner_id: string;
  source: string;
  title: string;
  category: string;
  chunk_count: number;
  can_delete: boolean;
  created_at?: string | null;
}

export interface ManagedUser {
  user_id: string;
  display_name: string;
  role: RoleName;
  key_prefix: string;
  rpm_limit: number;
  daily_token_budget: number;
  tokens_used_today: number;
  is_active: boolean;
  created_at?: string | null;
  last_used_at?: string | null;
}
