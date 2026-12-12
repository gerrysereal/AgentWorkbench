import { useEffect, useRef, useState } from "react";
import {
  deleteSession,
  fetchProfile,
  fetchSessionMessages,
  fetchSessions,
  streamAgentRun,
} from "./api";
import { InspectorPanel, type InspectorTab } from "./components/InspectorPanel";
import { LoginGate } from "./components/LoginGate";
import { MarkdownView } from "./components/MarkdownView";
import { Sidebar } from "./components/Sidebar";
import type {
  ChatMessage,
  DomainName,
  ModeName,
  SessionSummary,
  TurnMeta,
  UserProfile,
} from "./types";

const STORAGE_KEY = "agent_workbench_api_key";
const THEME_KEY = "agent_workbench_theme";

function makeSessionId(): string {
  const rand = Math.random().toString(36).slice(2, 7);
  return `ws-${Date.now().toString(36)}-${rand}`;
}

const DOMAIN_PILLS: Array<{ key: DomainName | "auto"; label: string }> = [
  { key: "code", label: "Code" },
  { key: "database", label: "Database" },
  { key: "infra", label: "Infra" },
  { key: "devsecops", label: "DevSecOps" },
  { key: "office", label: "Office RAG" },
  { key: "auto", label: "Auto" },
];

const DOMAIN_WELCOME: Record<DomainName | "auto", { title: string; desc: string }> = {
  code: {
    title: "Code Engineering",
    desc: "Menulis kode bersih, komponen UI, API backend, dan patch secara hemat token.",
  },
  database: {
    title: "Database Architect & Validator",
    desc: "Merancang skema DDL dan query CRUD. Skema SQL yang ditempel otomatis diperiksa validator AST sandbox.",
  },
  infra: {
    title: "Infrastructure & DevOps",
    desc: "Merancang Docker Compose, Kubernetes, reverse proxy, dan pipeline deployment.",
  },
  devsecops: {
    title: "DevSecOps & AppSec",
    desc: "Audit repo GitHub publik (Gitleaks, Trivy, SAST & baca kode), uji endpoint website publik (Web Prober & Nuclei), atau panduan CI/CD.",
  },
  office: {
    title: "Office Knowledge Base (RAG)",
    desc: "Unggah dokumen (.pdf, .md, .txt) di tab Knowledge sebelah kanan, lalu ajukan pertanyaan berbasis dokumen.",
  },
  auto: {
    title: "Auto Route",
    desc: "Router memilih domain paling sesuai secara otomatis berdasarkan instruksi Anda.",
  },
};

export default function App() {
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === "light" || saved === "dark") return saved;
    return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  });

  const [apiKey, setApiKey] = useState<string>(
    () => localStorage.getItem(STORAGE_KEY) || sessionStorage.getItem(STORAGE_KEY) || ""
  );
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [authLoading, setAuthLoading] = useState<boolean>(Boolean(apiKey));
  const [authError, setAuthError] = useState<string | null>(null);

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [sessionId, setSessionId] = useState<string>(makeSessionId);
  const [selectedDomain, setSelectedDomain] = useState<DomainName | "auto">("code");
  const [selectedMode, setSelectedMode] = useState<ModeName>("auto");
  const [useTools, setUseTools] = useState<boolean>(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [lastMeta, setLastMeta] = useState<TurnMeta | null>(null);

  const [prompt, setPrompt] = useState("");
  const [contextData, setContextData] = useState("");
  const [showContext, setShowContext] = useState(false);
  const [showAuthGuard, setShowAuthGuard] = useState(false);
  const [authMode, setAuthMode] = useState<"header" | "login">("header");
  const [authHeader, setAuthHeader] = useState("");
  const [loginUrl, setLoginUrl] = useState("");
  const [loginEmail, setLoginEmail] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [showSidebar, setShowSidebar] = useState(true);
  const [showInspector, setShowInspector] = useState(true);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("telemetry");
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamStage, setStreamStage] = useState<string>("");

  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const root = document.documentElement;
    if (theme === "dark") root.classList.add("dark");
    else root.classList.remove("dark");
    localStorage.setItem(THEME_KEY, theme);
  }, [theme]);

  const toggleTheme = () => setTheme((prev) => (prev === "dark" ? "light" : "dark"));

  const syncProfile = async (key: string) => {
    try {
      const me = await fetchProfile(key);
      setProfile(me);
    } catch {
      // Abaikan gangguan sementara
    }
  };

  const bootstrap = async (key: string) => {
    setAuthLoading(true);
    setAuthError(null);
    try {
      const me = await fetchProfile(key);
      setProfile(me);
      if (me.allowed_domains.includes("code")) setSelectedDomain("code");
      else if (me.allowed_domains.length > 0) setSelectedDomain(me.allowed_domains[0]);
      if (!me.can_use_live_mcp) setUseTools(false);
      const sess = await fetchSessions(key);
      setSessions(sess.sessions);
    } catch (e) {
      setProfile(null);
      setAuthError(e instanceof Error ? e.message : "Autentikasi gagal");
      localStorage.removeItem(STORAGE_KEY);
      sessionStorage.removeItem(STORAGE_KEY);
      setApiKey("");
    } finally {
      setAuthLoading(false);
    }
  };

  useEffect(() => {
    if (apiKey) bootstrap(apiKey);
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, streamStage]);

  const handleLogin = async (key: string, remember: boolean) => {
    if (remember) {
      localStorage.setItem(STORAGE_KEY, key);
      sessionStorage.removeItem(STORAGE_KEY);
    } else {
      sessionStorage.setItem(STORAGE_KEY, key);
      localStorage.removeItem(STORAGE_KEY);
    }
    setApiKey(key);
    await bootstrap(key);
  };

  const handleLogout = () => {
    abortRef.current?.abort();
    localStorage.removeItem(STORAGE_KEY);
    sessionStorage.removeItem(STORAGE_KEY);
    setApiKey("");
    setProfile(null);
    setSessions([]);
    setMessages([]);
    setLastMeta(null);
  };

  const handleNewSession = () => {
    abortRef.current?.abort();
    setSessionId(makeSessionId());
    setMessages([]);
    setLastMeta(null);
    setStreamStage("");
  };

  const handleSelectDomain = (dom: DomainName | "auto") => {
    setSelectedDomain(dom);
    if (dom === "office") {
      setShowInspector(true);
      setInspectorTab("knowledge");
    }
  };

  const handleSelectSession = async (s: SessionSummary) => {
    abortRef.current?.abort();
    setSessionId(s.session_id);
    setLastMeta(null);
    if (s.domain && profile?.allowed_domains.includes(s.domain as DomainName)) {
      setSelectedDomain(s.domain as DomainName);
    }
    try {
      const res = await fetchSessionMessages(apiKey, s.session_id);
      setMessages(
        res.messages.map((m, i) => ({
          id: `${s.session_id}-${i}`,
          role: m.role,
          content: m.content,
        }))
      );
    } catch {
      setMessages([]);
    }
  };

  const handleDeleteSession = async (sid: string) => {
    try {
      await deleteSession(apiKey, sid);
      setSessions((prev) => prev.filter((item) => item.session_id !== sid));
      if (sid === sessionId) handleNewSession();
    } catch {
      // Abaikan
    }
  };

  const handleSend = async () => {
    const text = prompt.trim();
    if (!text || isStreaming || !profile) return;

    const userMsgId = `u-${Date.now()}`;
    const asstMsgId = `a-${Date.now() + 1}`;
    setMessages((prev) => [
      ...prev,
      { id: userMsgId, role: "user", content: text },
      { id: asstMsgId, role: "assistant", content: "" },
    ]);
    setPrompt("");
    setIsStreaming(true);
    setStreamStage("Menghubungkan");

    const controller = new AbortController();
    abortRef.current = controller;
    let mergedMeta: TurnMeta = {};

    try {
      await streamAgentRun(
        apiKey,
        {
          domain: selectedDomain === "auto" ? null : selectedDomain,
          mode: selectedMode,
          use_tools: profile.can_use_live_mcp && useTools,
          task: text,
          session_id: sessionId,
          context_data: contextData,
          ...(authMode === "header" && authHeader.trim()
            ? { auth_header: authHeader.trim() }
            : authMode === "login" && loginUrl.trim() && loginEmail.trim() && loginPassword
              ? {
                  login_url: loginUrl.trim(),
                  login_payload: JSON.stringify({ email: loginEmail.trim(), password: loginPassword }),
                }
              : {}),
        },
        {
          onStatus: (stage) => {
            const labels: Record<string, string> = {
              routing: "Memilih domain",
              retrieving_rag: "Mencari dokumen",
              executing_sandbox_mcp: "Menjalankan sandbox MCP",
              executing_mcp_tools: "Menjalankan Live MCP",
              streaming: "Menulis jawaban",
            };
            setStreamStage(labels[stage] || stage);
          },
          onMeta: (meta) => {
            mergedMeta = { ...mergedMeta, ...meta };
            setLastMeta(mergedMeta);
            setStreamStage("Menulis jawaban");
          },
          onDelta: (delta) => {
            setMessages((prev) =>
              prev.map((m) => (m.id === asstMsgId ? { ...m, content: m.content + delta } : m))
            );
          },
          onDone: (doneMeta) => {
            mergedMeta = { ...mergedMeta, ...doneMeta };
            setLastMeta(mergedMeta);
            if (doneMeta.budget) {
              setProfile((prev) =>
                prev
                  ? {
                      ...prev,
                      tokens_used_today: doneMeta.budget!.used,
                      daily_token_budget: doneMeta.budget!.budget,
                      tokens_remaining_today: doneMeta.budget!.remaining,
                    }
                  : prev
              );
            }
            setMessages((prev) =>
              prev.map((m) => (m.id === asstMsgId ? { ...m, meta: mergedMeta } : m))
            );
          },
          onError: (detail) => {
            setMessages((prev) =>
              prev.map((m) => (m.id === asstMsgId ? { ...m, error: detail } : m))
            );
          },
        },
        controller.signal
      );

      const sess = await fetchSessions(apiKey);
      setSessions(sess.sessions);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        const msg = err instanceof Error ? err.message : "Koneksi terputus";
        setMessages((prev) =>
          prev.map((m) => (m.id === asstMsgId ? { ...m, error: msg } : m))
        );
      }
    } finally {
      setIsStreaming(false);
      setStreamStage("");
      abortRef.current = null;
      syncProfile(apiKey);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      handleSend();
    }
  };

  if (!profile) {
    return (
      <LoginGate
        onLogin={handleLogin}
        error={authError}
        loading={authLoading}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
    );
  }

  const welcome = DOMAIN_WELCOME[selectedDomain];
  const visibleDomainPills = DOMAIN_PILLS.filter(
    (d) => d.key === "auto" || profile.allowed_domains.includes(d.key)
  );
  const budgetExhausted =
    profile.daily_token_budget > 0 && profile.tokens_used_today >= profile.daily_token_budget;

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-white text-zinc-900 dark:bg-[#111214] dark:text-zinc-100">
      {showSidebar && (
        <Sidebar
          profile={profile}
          sessions={sessions}
          activeSessionId={sessionId}
          onNewSession={handleNewSession}
          onSelectSession={handleSelectSession}
          onDeleteSession={handleDeleteSession}
          onLogout={handleLogout}
          onCollapse={() => setShowSidebar(false)}
        />
      )}

      <main className="flex min-w-0 flex-1 flex-col bg-white dark:bg-[#111214]">
        <header className="flex items-center justify-between border-b border-zinc-200 px-4 py-3 dark:border-zinc-800/80">
          <div className="flex items-center gap-2.5 text-xs">
            {!showSidebar && (
              <button
                type="button"
                onClick={() => setShowSidebar(true)}
                title="Buka sidebar"
                className="rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-100 dark:border-zinc-800 dark:bg-[#16181c] dark:text-zinc-300 dark:hover:bg-zinc-800"
              >
                » Sidebar
              </button>
            )}
            <span className="font-semibold text-zinc-900 dark:text-zinc-100">{welcome.title}</span>
            <span className="text-zinc-300 dark:text-zinc-700">/</span>
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                useTools && profile.can_use_live_mcp
                  ? "bg-amber-100 text-amber-800 dark:bg-amber-950/70 dark:text-amber-300"
                  : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"
              }`}
            >
              {selectedDomain === "office"
                ? "Knowledge RAG"
                : useTools && profile.can_use_live_mcp
                  ? "Live MCP aktif"
                  : "Advisory / Sandbox"}
            </span>
            {isStreaming && (
              <span className="text-[11px] text-zinc-500 dark:text-zinc-400">· {streamStage}...</span>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleTheme}
              className="rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-600 hover:bg-zinc-100 dark:border-zinc-800 dark:bg-[#16181c] dark:text-zinc-300 dark:hover:bg-zinc-800"
            >
              {theme === "dark" ? "Light" : "Dark"}
            </button>
            <button
              type="button"
              onClick={() => setShowInspector((v) => !v)}
              className="rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-600 hover:bg-zinc-100 dark:border-zinc-800 dark:bg-[#16181c] dark:text-zinc-300 dark:hover:bg-zinc-800"
            >
              {showInspector ? "Tutup Panel" : "Buka Panel"}
            </button>
          </div>
        </header>

        <div className="flex-1 overflow-y-auto px-6 py-6">
          {messages.length === 0 ? null : (
            <div className="mx-auto max-w-3xl space-y-6">
              {messages.map((m) => (
                <article key={m.id}>
                  {m.role === "user" ? (
                    <div className="rounded-2xl bg-zinc-100 px-4 py-3 text-sm leading-relaxed text-zinc-900 dark:bg-[#1b1d22] dark:text-zinc-100">
                      <div className="mb-1 text-[11px] font-medium text-zinc-500 dark:text-zinc-400">
                        {profile.display_name}
                      </div>
                      <div className="whitespace-pre-wrap">{m.content}</div>
                    </div>
                  ) : (
                    <div className="px-1">
                      <div className="mb-2 flex items-center justify-between text-xs text-zinc-400 dark:text-zinc-500">
                        <span className="font-medium text-zinc-600 dark:text-zinc-300">
                          {DOMAIN_WELCOME[(m.meta?.domain_used as DomainName) || selectedDomain]?.title || "Assistant"}
                        </span>
                        {m.meta?.token_usage && (
                          <span className="font-mono text-[11px] tabular-nums">
                            {m.meta.model_used} ·{" "}
                            {m.meta.latency_ms ? `${(m.meta.latency_ms / 1000).toFixed(1)}s` : ""} ·{" "}
                            {m.meta.token_usage.total_tokens.toLocaleString("en-US")} tok
                          </span>
                        )}
                      </div>
                      {m.error ? (
                        <div className="whitespace-pre-line rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-sm text-rose-700 dark:border-rose-900/60 dark:bg-rose-950/40 dark:text-rose-300">
                          {m.error}
                        </div>
                      ) : m.content ? (
                        <MarkdownView content={m.content} />
                      ) : (
                        <div className="text-sm text-zinc-400 dark:text-zinc-500">Memproses...</div>
                      )}
                    </div>
                  )}
                </article>
              ))}
              <div ref={bottomRef} />
            </div>
          )}
        </div>

        <footer className="border-t border-zinc-200 bg-white px-6 py-3.5 dark:border-zinc-800/80 dark:bg-[#111214]">
          <div className="mx-auto max-w-3xl space-y-2.5">
            <div className="flex flex-wrap items-center gap-1.5">
              {visibleDomainPills.map((d) => {
                const active = selectedDomain === d.key;
                return (
                  <button
                    key={d.key}
                    type="button"
                    onClick={() => handleSelectDomain(d.key)}
                    className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-colors ${
                      active
                        ? "bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900"
                        : "bg-zinc-100 text-zinc-600 hover:bg-zinc-200 hover:text-zinc-900 dark:bg-[#1a1c21] dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                    }`}
                  >
                    {d.label}
                  </button>
                );
              })}
            </div>

            {budgetExhausted && (
              <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-900/60 dark:bg-rose-950/40 dark:text-rose-300">
                Kuota token harian habis ({profile.tokens_used_today.toLocaleString("en-US")} /{" "}
                {profile.daily_token_budget.toLocaleString("en-US")} tok). Reset pukul 00:00 WIB.
              </div>
            )}

            {showContext && (
              <textarea
                rows={3}
                value={contextData}
                onChange={(e) => setContextData(e.target.value)}
                placeholder="Tempel potongan kode, log error, atau skema tabel tambahan di sini..."
                className="w-full rounded-xl border border-zinc-200 bg-zinc-50 p-3 font-mono text-xs text-zinc-800 placeholder-zinc-400 focus:border-zinc-900 focus:outline-none dark:border-zinc-800 dark:bg-[#16181c] dark:text-zinc-200 dark:placeholder-zinc-500"
              />
            )}

            {showAuthGuard && (
              <div className="space-y-2 rounded-xl border border-emerald-300/70 bg-emerald-50/40 p-3 dark:border-emerald-900/70 dark:bg-emerald-950/20">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                  <span className="font-semibold text-emerald-800 dark:text-emerald-300">
                    Ephemeral Auth Guard (Zero-LLM Exposure · Origin-Pinned · Auto-Wipe)
                  </span>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => setAuthMode("header")}
                      className={`rounded px-2 py-0.5 ${authMode === "header" ? "bg-emerald-700 text-white" : "bg-white text-zinc-600 dark:bg-zinc-900 dark:text-zinc-300"}`}
                    >
                      Header / Cookie
                    </button>
                    <button
                      type="button"
                      onClick={() => setAuthMode("login")}
                      className={`rounded px-2 py-0.5 ${authMode === "login" ? "bg-emerald-700 text-white" : "bg-white text-zinc-600 dark:bg-zinc-900 dark:text-zinc-300"}`}
                    >
                      Login Exchange
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setAuthHeader("");
                        setLoginUrl("");
                        setLoginEmail("");
                        setLoginPassword("");
                      }}
                      className="rounded px-2 py-0.5 text-rose-600 hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-950/40"
                    >
                      Bersihkan
                    </button>
                  </div>
                </div>
                {authMode === "header" ? (
                  <input
                    type="password"
                    autoComplete="off"
                    value={authHeader}
                    onChange={(e) => setAuthHeader(e.target.value)}
                    placeholder="Cookie: session=... atau Authorization: Bearer ..."
                    className="w-full rounded-lg border border-zinc-300 bg-white px-3 py-1.5 font-mono text-xs text-zinc-900 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
                  />
                ) : (
                  <div className="grid gap-2 sm:grid-cols-3">
                    <input
                      type="url"
                      autoComplete="off"
                      value={loginUrl}
                      onChange={(e) => setLoginUrl(e.target.value)}
                      placeholder="https://runara.web.id/api/auth/login"
                      className="rounded-lg border border-zinc-300 bg-white px-3 py-1.5 font-mono text-xs text-zinc-900 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
                    />
                    <input
                      type="text"
                      autoComplete="off"
                      value={loginEmail}
                      onChange={(e) => setLoginEmail(e.target.value)}
                      placeholder="Email akun uji"
                      className="rounded-lg border border-zinc-300 bg-white px-3 py-1.5 font-mono text-xs text-zinc-900 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
                    />
                    <input
                      type="password"
                      autoComplete="off"
                      value={loginPassword}
                      onChange={(e) => setLoginPassword(e.target.value)}
                      placeholder="Password"
                      className="rounded-lg border border-zinc-300 bg-white px-3 py-1.5 font-mono text-xs text-zinc-900 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
                    />
                  </div>
                )}
              </div>
            )}

            <div className="rounded-2xl border border-zinc-300 bg-white shadow-sm focus-within:border-zinc-900 dark:border-zinc-700 dark:bg-[#16181c] dark:focus-within:border-zinc-400">
              <textarea
                rows={3}
                value={prompt}
                disabled={budgetExhausted}
                onChange={(e) => setPrompt(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={
                  budgetExhausted
                    ? "Kuota harian telah habis..."
                    : `Tulis instruksi untuk ${welcome.title}...`
                }
                className="w-full resize-none bg-transparent px-4 pt-3 text-sm text-zinc-900 placeholder-zinc-400 focus:outline-none disabled:cursor-not-allowed disabled:opacity-50 dark:text-zinc-100 dark:placeholder-zinc-500"
              />

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-zinc-100 px-3 py-2 dark:border-zinc-800">
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    value={selectedMode}
                    onChange={(e) => setSelectedMode(e.target.value as ModeName)}
                    aria-label="Mode eksekusi"
                    className="rounded-lg border border-zinc-200 bg-zinc-50 px-2 py-1 text-xs font-medium text-zinc-700 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300"
                  >
                    {profile.allowed_modes.map((m) => (
                      <option key={m} value={m}>
                        Mode: {m}
                      </option>
                    ))}
                  </select>

                  {profile.can_use_live_mcp && selectedDomain !== "office" && (
                    <button
                      type="button"
                      onClick={() => setUseTools((v) => !v)}
                      className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${
                        useTools
                          ? "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-300"
                          : "border-zinc-200 bg-zinc-50 text-zinc-600 hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800"
                      }`}
                    >
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          useTools ? "bg-amber-500" : "bg-zinc-400 dark:bg-zinc-600"
                        }`}
                      />
                      Live MCP: {useTools ? "ON" : "OFF"}
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() => setShowContext((v) => !v)}
                    className="rounded-lg px-2 py-1 text-xs text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                  >
                    {showContext ? "Tutup konteks" : "+ Konteks"}
                  </button>

                  {(selectedDomain === "devsecops" || selectedMode === "offensive") && (
                    <button
                      type="button"
                      onClick={() => setShowAuthGuard((v) => !v)}
                      className={`rounded-lg border px-2 py-1 text-xs font-medium transition-colors ${
                        (authMode === "header" && authHeader.trim()) ||
                        (authMode === "login" && loginUrl.trim() && loginEmail.trim() && loginPassword)
                          ? "border-emerald-400 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300"
                          : "border-transparent text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
                      }`}
                    >
                      {(authMode === "header" && authHeader.trim()) ||
                      (authMode === "login" && loginUrl.trim() && loginEmail.trim() && loginPassword)
                        ? "Auth Guard: ON"
                        : "+ Auth Guard"}
                    </button>
                  )}
                </div>

                <div>
                  {isStreaming ? (
                    <button
                      type="button"
                      onClick={() => abortRef.current?.abort()}
                      className="rounded-lg border border-rose-300 bg-rose-50 px-3.5 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-100 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-300"
                    >
                      Hentikan
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={handleSend}
                      disabled={!prompt.trim() || budgetExhausted}
                      className="rounded-lg bg-zinc-900 px-4 py-1.5 text-xs font-medium text-white hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-40 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white"
                    >
                      Kirim (Ctrl+Enter)
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </footer>
      </main>

      {showInspector && (
        <InspectorPanel
          apiKey={apiKey}
          profile={profile}
          lastMeta={lastMeta}
          activeTab={inspectorTab}
          onTabChange={setInspectorTab}
        />
      )}
    </div>
  );
}
