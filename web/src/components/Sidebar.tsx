import type { DomainName, SessionSummary, UserProfile } from "../types";

interface SidebarProps {
  profile: UserProfile;
  sessions: SessionSummary[];
  activeSessionId: string;
  onNewSession: () => void;
  onSelectSession: (s: SessionSummary) => void;
  onDeleteSession: (sessionId: string) => void;
  onLogout: () => void;
  onCollapse: () => void;
}

const DOMAIN_LABEL: Record<DomainName, string> = {
  code: "Code",
  database: "Database",
  infra: "Infra",
  devsecops: "DevSecOps",
  office: "Office RAG",
};

export function Sidebar({
  profile,
  sessions,
  activeSessionId,
  onNewSession,
  onSelectSession,
  onDeleteSession,
  onLogout,
  onCollapse,
}: SidebarProps) {
  return (
    <aside className="flex h-full w-64 shrink-0 flex-col border-r border-zinc-200 bg-zinc-50/90 dark:border-zinc-800/80 dark:bg-[#16181c]">
      <div className="flex items-center justify-between border-b border-zinc-200 px-3.5 py-3 dark:border-zinc-800/80">
        <span className="text-sm font-semibold tracking-tight text-zinc-900 dark:text-zinc-100">
          Agent Workbench
        </span>
        <button
          type="button"
          onClick={onCollapse}
          title="Sembunyikan sidebar"
          className="rounded-md px-2 py-1 text-xs text-zinc-500 transition-colors hover:bg-zinc-200/70 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
        >
          «
        </button>
      </div>

      <div className="px-3 pt-3">
        <button
          type="button"
          onClick={onNewSession}
          className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 text-left text-xs font-medium text-zinc-800 transition-colors hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
        >
          + Sesi baru
        </button>
      </div>

      <div className="flex-1 overflow-y-auto px-3 py-3">
        <div className="mb-2 px-1 text-[11px] font-medium text-zinc-500 dark:text-zinc-400">
          Riwayat Sesi ({sessions.length})
        </div>
        {sessions.length === 0 ? (
          <div className="px-2 py-6 text-center text-xs text-zinc-400 dark:text-zinc-600">
            Belum ada riwayat sesi.
          </div>
        ) : (
          <div className="space-y-0.5">
            {sessions.map((s) => {
              const active = s.session_id === activeSessionId;
              return (
                <div
                  key={s.session_id}
                  className={`group flex items-start justify-between gap-1 rounded-lg px-2.5 py-2 transition-colors ${
                    active
                      ? "bg-zinc-200/80 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-100"
                      : "text-zinc-600 hover:bg-zinc-200/50 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800/50 dark:hover:text-zinc-200"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelectSession(s)}
                    className="min-w-0 flex-1 text-left"
                  >
                    <div className="truncate text-xs font-medium">{s.title || s.session_id}</div>
                    <div className="mt-0.5 text-[11px] text-zinc-400 dark:text-zinc-500">
                      {DOMAIN_LABEL[s.domain as DomainName] || s.domain || "Auto"}
                    </div>
                  </button>
                  <button
                    type="button"
                    onClick={() => onDeleteSession(s.session_id)}
                    title="Hapus sesi"
                    className="rounded px-1.5 py-0.5 text-xs text-zinc-400 opacity-0 transition-opacity hover:bg-zinc-300/60 hover:text-rose-600 group-hover:opacity-100 dark:hover:bg-zinc-700 dark:hover:text-rose-400"
                  >
                    x
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="border-t border-zinc-200 px-3.5 py-3 dark:border-zinc-800/80">
        <div className="flex items-center justify-between gap-2">
          <div className="min-w-0">
            <div className="truncate text-xs font-semibold text-zinc-900 dark:text-zinc-100">
              {profile.display_name}
            </div>
            <div className="text-[11px] text-zinc-500 dark:text-zinc-400">
              {profile.user_id} · {profile.role}
            </div>
          </div>
          <button
            type="button"
            onClick={onLogout}
            className="rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs text-zinc-600 transition-colors hover:border-rose-300 hover:text-rose-600 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-400 dark:hover:border-rose-800 dark:hover:text-rose-400"
          >
            Keluar
          </button>
        </div>
      </div>
    </aside>
  );
}
