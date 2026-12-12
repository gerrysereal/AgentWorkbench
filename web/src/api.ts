import type {
  DomainName,
  KnowledgeDoc,
  ManagedUser,
  ModeName,
  RoleName,
  SessionSummary,
  TurnMeta,
  UserProfile,
} from "./types";

async function reqJson<T>(path: string, apiKey: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers || {});
  headers.set("X-API-Key", apiKey);
  if (init?.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(path, { ...init, headers });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      if (data?.detail) detail = String(data.detail);
    } catch {
      const txt = await resp.text();
      if (txt) detail = txt.slice(0, 200);
    }
    throw new Error(detail);
  }
  return resp.json();
}

export function fetchProfile(apiKey: string): Promise<UserProfile> {
  return reqJson<UserProfile>("/v1/me", apiKey);
}

export function fetchSessions(apiKey: string): Promise<{ sessions: SessionSummary[] }> {
  return reqJson<{ sessions: SessionSummary[] }>("/v1/sessions", apiKey);
}

export function fetchSessionMessages(
  apiKey: string,
  sessionId: string
): Promise<{ messages: Array<{ role: "user" | "assistant"; content: string }> }> {
  return reqJson(`/v1/sessions/${encodeURIComponent(sessionId)}/messages`, apiKey);
}

export function deleteSession(apiKey: string, sessionId: string): Promise<{ deleted: boolean }> {
  return reqJson(`/v1/sessions/${encodeURIComponent(sessionId)}`, apiKey, { method: "DELETE" });
}

export function fetchKnowledgeDocs(apiKey: string): Promise<{ documents: KnowledgeDoc[] }> {
  return reqJson("/v1/knowledge/documents", apiKey);
}

export function uploadKnowledgeDoc(
  apiKey: string,
  file: File,
  title: string,
  category: string,
  scope: "personal" | "global"
): Promise<{ id: number; title: string; owner_id: string; chunks: number }> {
  const form = new FormData();
  form.append("file", file);
  form.append("title", title);
  form.append("category", category);
  form.append("scope", scope);
  return reqJson("/v1/knowledge/upload", apiKey, { method: "POST", body: form });
}

export function deleteKnowledgeDoc(apiKey: string, docId: number): Promise<{ deleted: boolean }> {
  return reqJson(`/v1/knowledge/documents/${docId}`, apiKey, { method: "DELETE" });
}

export function fetchUsers(apiKey: string): Promise<{ users: ManagedUser[] }> {
  return reqJson("/v1/admin/users", apiKey);
}

export function createUser(
  apiKey: string,
  payload: {
    user_id: string;
    display_name: string;
    role: RoleName;
    rpm_limit: number;
    daily_token_budget: number;
  }
): Promise<{ user_id: string; api_key: string; key_prefix: string }> {
  return reqJson("/v1/admin/users", apiKey, { method: "POST", body: JSON.stringify(payload) });
}

export function updateUser(
  apiKey: string,
  userId: string,
  payload: Partial<{
    display_name: string;
    role: RoleName;
    rpm_limit: number;
    daily_token_budget: number;
    is_active: boolean;
  }>
): Promise<{ updated: boolean }> {
  return reqJson(`/v1/admin/users/${encodeURIComponent(userId)}`, apiKey, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function rotateUserKey(
  apiKey: string,
  userId: string
): Promise<{ user_id: string; key_prefix: string; api_key: string }> {
  return reqJson(`/v1/admin/users/${encodeURIComponent(userId)}/rotate-key`, apiKey, {
    method: "POST",
  });
}

export function deleteUser(apiKey: string, userId: string): Promise<{ deleted: boolean }> {
  return reqJson(`/v1/admin/users/${encodeURIComponent(userId)}`, apiKey, { method: "DELETE" });
}

export interface StreamCallbacks {
  onStatus: (stage: string) => void;
  onMeta: (meta: TurnMeta) => void;
  onDelta: (text: string) => void;
  onDone: (meta: TurnMeta) => void;
  onError: (detail: string) => void;
}

export async function streamAgentRun(
  apiKey: string,
  payload: {
    domain: DomainName | null;
    mode: ModeName;
    use_tools: boolean;
    task: string;
    session_id: string;
    context_data: string;
    auth_header?: string;
    login_url?: string;
    login_payload?: string;
  },
  callbacks: StreamCallbacks,
  signal?: AbortSignal
): Promise<void> {
  const resp = await fetch("/v1/agent/stream", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": apiKey,
    },
    body: JSON.stringify(payload),
    signal,
  });

  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      if (err?.detail) detail = String(err.detail);
    } catch {
      // Abaikan
    }
    throw new Error(detail);
  }

  if (!resp.body) throw new Error("Stream body tidak tersedia.");

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const dispatch = (block: string) => {
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) eventName = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return;
    try {
      const parsed = JSON.parse(dataLines.join("\n"));
      if (eventName === "status") callbacks.onStatus(String(parsed.stage || ""));
      else if (eventName === "meta") callbacks.onMeta(parsed);
      else if (eventName === "delta") callbacks.onDelta(String(parsed.text || ""));
      else if (eventName === "done") callbacks.onDone(parsed);
      else if (eventName === "error") callbacks.onError(String(parsed.detail || "Terjadi kesalahan."));
    } catch {
      // Abaikan frame tidak valid
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sepIdx = buffer.indexOf("\n\n");
    while (sepIdx !== -1) {
      const chunk = buffer.slice(0, sepIdx).trim();
      buffer = buffer.slice(sepIdx + 2);
      if (chunk) dispatch(chunk);
      sepIdx = buffer.indexOf("\n\n");
    }
  }
  if (buffer.trim()) dispatch(buffer.trim());
}
