import { useEffect, useState } from "react";
import {
  createUser,
  deleteKnowledgeDoc,
  deleteUser,
  fetchKnowledgeDocs,
  fetchUsers,
  rotateUserKey,
  updateUser,
  uploadKnowledgeDoc,
} from "../api";
import type { KnowledgeDoc, ManagedUser, RoleName, TurnMeta, UserProfile } from "../types";

export type InspectorTab = "telemetry" | "knowledge" | "users";

interface InspectorPanelProps {
  apiKey: string;
  profile: UserProfile;
  lastMeta: TurnMeta | null;
  activeTab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
}

export function InspectorPanel({
  apiKey,
  profile,
  lastMeta,
  activeTab,
  onTabChange,
}: InspectorPanelProps) {
  const [docs, setDocs] = useState<KnowledgeDoc[]>([]);
  const [docLoading, setDocLoading] = useState(false);
  const [docError, setDocError] = useState<string | null>(null);
  const [uploadTitle, setUploadTitle] = useState("");
  const [uploadCategory, setUploadCategory] = useState("sop");
  const [uploadScope, setUploadScope] = useState<"personal" | "global">("personal");

  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [usersLoading, setUsersLoading] = useState(false);
  const [userError, setUserError] = useState<string | null>(null);
  const [issuedKey, setIssuedKey] = useState<string | null>(null);

  const [newUid, setNewUid] = useState("");
  const [newName, setNewName] = useState("");
  const [newRole, setNewRole] = useState<RoleName>("qa");
  const [newRpm, setNewRpm] = useState(20);
  const [newBudget, setNewBudget] = useState(100000);

  const loadDocs = async () => {
    setDocLoading(true);
    setDocError(null);
    try {
      const res = await fetchKnowledgeDocs(apiKey);
      setDocs(res.documents);
    } catch (e) {
      setDocError(e instanceof Error ? e.message : "Gagal memuat dokumen");
    } finally {
      setDocLoading(false);
    }
  };

  const loadUsers = async () => {
    if (profile.role !== "admin") return;
    setUsersLoading(true);
    setUserError(null);
    try {
      const res = await fetchUsers(apiKey);
      setUsers(res.users);
    } catch (e) {
      setUserError(e instanceof Error ? e.message : "Gagal memuat daftar user");
    } finally {
      setUsersLoading(false);
    }
  };

  useEffect(() => {
    if (activeTab === "knowledge") loadDocs();
    if (activeTab === "users" && profile.role === "admin") loadUsers();
  }, [activeTab]);

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setDocLoading(true);
    setDocError(null);
    try {
      await uploadKnowledgeDoc(apiKey, file, uploadTitle.trim() || file.name, uploadCategory, uploadScope);
      setUploadTitle("");
      await loadDocs();
    } catch (err) {
      setDocError(err instanceof Error ? err.message : "Upload gagal");
    } finally {
      setDocLoading(false);
      e.target.value = "";
    }
  };

  const handleDeleteDoc = async (docId: number) => {
    try {
      await deleteKnowledgeDoc(apiKey, docId);
      setDocs((prev) => prev.filter((d) => d.id !== docId));
    } catch (err) {
      setDocError(err instanceof Error ? err.message : "Hapus gagal");
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newUid.trim() || !newName.trim()) return;
    setUserError(null);
    try {
      const created = await createUser(apiKey, {
        user_id: newUid.trim().toLowerCase(),
        display_name: newName.trim(),
        role: newRole,
        rpm_limit: Number(newRpm),
        daily_token_budget: Number(newBudget),
      });
      setIssuedKey(`${created.user_id}: ${created.api_key}`);
      setNewUid("");
      setNewName("");
      await loadUsers();
    } catch (err) {
      setUserError(err instanceof Error ? err.message : "Gagal membuat user");
    }
  };

  const handleRotate = async (uid: string) => {
    try {
      const res = await rotateUserKey(apiKey, uid);
      setIssuedKey(`${res.user_id}: ${res.api_key}`);
      await loadUsers();
    } catch (err) {
      setUserError(err instanceof Error ? err.message : "Rotasi gagal");
    }
  };

  const handleToggleActive = async (u: ManagedUser) => {
    try {
      await updateUser(apiKey, u.user_id, { is_active: !u.is_active });
      await loadUsers();
    } catch (err) {
      setUserError(err instanceof Error ? err.message : "Update gagal");
    }
  };

  const handleDeleteUser = async (uid: string) => {
    try {
      await deleteUser(apiKey, uid);
      setUsers((prev) => prev.filter((u) => u.user_id !== uid));
    } catch (err) {
      setUserError(err instanceof Error ? err.message : "Hapus user gagal");
    }
  };

  const usedToday = Math.max(profile.tokens_used_today, lastMeta?.budget?.used ?? 0);
  const dailyBudget = profile.daily_token_budget;
  const pct = dailyBudget > 0 ? Math.min(100, Math.round((usedToday / dailyBudget) * 100)) : 0;

  return (
    <aside className="flex h-full w-80 shrink-0 flex-col border-l border-zinc-200 bg-zinc-50/70 dark:border-zinc-800/80 dark:bg-[#16181c]">
      <div className="flex border-b border-zinc-200 px-2 pt-2 dark:border-zinc-800/80">
        {(
          [
            { id: "telemetry", label: "Info" },
            { id: "knowledge", label: "Knowledge" },
            ...(profile.role === "admin" ? [{ id: "users" as const, label: "Users" }] : []),
          ] as Array<{ id: InspectorTab; label: string }>
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => onTabChange(tab.id)}
            className={`flex-1 border-b-2 pb-2.5 text-xs font-medium transition-colors ${
              activeTab === tab.id
                ? "border-zinc-900 text-zinc-900 dark:border-zinc-100 dark:text-zinc-100"
                : "border-transparent text-zinc-500 hover:text-zinc-800 dark:text-zinc-400 dark:hover:text-zinc-200"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto p-3.5 text-xs">
        {activeTab === "telemetry" && (
          <div className="space-y-3.5">
            <div className="rounded-xl border border-zinc-200 bg-white p-3.5 dark:border-zinc-800 dark:bg-[#111214]">
              <div className="flex items-center justify-between text-[11px] text-zinc-500 dark:text-zinc-400">
                <span>Kuota Harian ({profile.budget_date})</span>
                <span>{dailyBudget > 0 ? `${pct}%` : "Unlimited"}</span>
              </div>
              <div className="mt-1.5 font-mono text-sm font-semibold tabular-nums text-zinc-900 dark:text-zinc-100">
                {usedToday.toLocaleString("en-US")}
                {dailyBudget > 0 && (
                  <span className="text-xs font-normal text-zinc-500">
                    {" "}
                    / {dailyBudget.toLocaleString("en-US")} tok
                  </span>
                )}
              </div>
              {dailyBudget > 0 && (
                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-800">
                  <div
                    className={`h-full transition-all ${pct >= 90 ? "bg-rose-500" : "bg-zinc-900 dark:bg-zinc-200"}`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
              )}
              <div className="mt-2 text-[11px] text-zinc-500 dark:text-zinc-400">
                Batas kecepatan: {profile.rpm_limit} req/menit
              </div>
            </div>

            <div className="rounded-xl border border-zinc-200 bg-white p-3.5 dark:border-zinc-800 dark:bg-[#111214]">
              <div className="mb-2.5 text-[11px] font-semibold text-zinc-700 dark:text-zinc-300">
                Telemetri Respons Terakhir
              </div>
              {lastMeta ? (
                <dl className="space-y-1.5 text-[11px]">
                  <div className="flex justify-between gap-2">
                    <dt className="text-zinc-500">Model</dt>
                    <dd className="truncate font-mono text-zinc-900 dark:text-zinc-100">
                      {lastMeta.model_used || "-"}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-zinc-500">Jalur</dt>
                    <dd className="truncate font-mono text-zinc-900 dark:text-zinc-100">
                      {lastMeta.execution_path || "-"}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-zinc-500">Latensi</dt>
                    <dd className="font-mono tabular-nums text-zinc-900 dark:text-zinc-100">
                      {lastMeta.latency_ms ? `${(lastMeta.latency_ms / 1000).toFixed(2)}s` : "-"}
                    </dd>
                  </div>
                  {lastMeta.token_usage && (
                    <>
                      <div className="my-1.5 border-t border-zinc-100 dark:border-zinc-800" />
                      <div className="flex justify-between">
                        <dt className="text-zinc-500">Input</dt>
                        <dd className="font-mono tabular-nums">
                          {lastMeta.token_usage.input_tokens.toLocaleString("en-US")}
                        </dd>
                      </div>
                      <div className="flex justify-between">
                        <dt className="text-zinc-500">Output</dt>
                        <dd className="font-mono tabular-nums">
                          {lastMeta.token_usage.output_tokens.toLocaleString("en-US")}
                        </dd>
                      </div>
                      {Boolean(lastMeta.token_usage.reasoning_tokens) && (
                        <div className="flex justify-between">
                          <dt className="text-zinc-500">Reasoning</dt>
                          <dd className="font-mono tabular-nums text-amber-600 dark:text-amber-400">
                            {lastMeta.token_usage.reasoning_tokens?.toLocaleString("en-US")}
                          </dd>
                        </div>
                      )}
                      <div className="flex justify-between font-semibold">
                        <dt className="text-zinc-700 dark:text-zinc-300">Total</dt>
                        <dd className="font-mono tabular-nums">
                          {lastMeta.token_usage.total_tokens.toLocaleString("en-US")}
                        </dd>
                      </div>
                    </>
                  )}
                </dl>
              ) : (
                <p className="text-[11px] text-zinc-400 dark:text-zinc-500">
                  Belum ada telemetri pada sesi ini.
                </p>
              )}
            </div>
          </div>
        )}

        {activeTab === "knowledge" && (
          <div className="space-y-3.5">
            <div className="space-y-2 rounded-xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-[#111214]">
              <div className="font-semibold text-zinc-800 dark:text-zinc-200">Unggah Dokumen RAG</div>
              <input
                type="text"
                value={uploadTitle}
                onChange={(e) => setUploadTitle(e.target.value)}
                placeholder="Judul dokumen (opsional)"
                className="w-full rounded-lg border border-zinc-200 bg-zinc-50 px-2.5 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900"
              />
              <div className="flex gap-2">
                <input
                  type="text"
                  value={uploadCategory}
                  onChange={(e) => setUploadCategory(e.target.value)}
                  placeholder="Kategori"
                  className="w-1/2 rounded-lg border border-zinc-200 bg-zinc-50 px-2.5 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900"
                />
                <select
                  value={uploadScope}
                  onChange={(e) => setUploadScope(e.target.value as "personal" | "global")}
                  disabled={!profile.can_ingest_rag}
                  className="w-1/2 rounded-lg border border-zinc-200 bg-zinc-50 px-2 py-1.5 text-xs disabled:opacity-60 dark:border-zinc-700 dark:bg-zinc-900"
                >
                  <option value="personal">Personal</option>
                  {profile.can_ingest_rag && <option value="global">Global</option>}
                </select>
              </div>
              <label className="block cursor-pointer rounded-lg border border-dashed border-zinc-300 px-3 py-2 text-center text-xs font-medium text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800">
                {docLoading ? "Memproses..." : "Pilih File (.pdf, .md, .txt)"}
                <input
                  type="file"
                  accept=".pdf,.md,.txt,.csv,.json,.yaml,.yml"
                  onChange={handleUpload}
                  disabled={docLoading}
                  className="hidden"
                />
              </label>
              {docError && <div className="text-[11px] text-rose-600 dark:text-rose-400">{docError}</div>}
            </div>

            <div className="space-y-2">
              <div className="text-[11px] font-medium text-zinc-500">Dokumen Terindeks ({docs.length})</div>
              {docs.map((d) => (
                <div
                  key={d.id}
                  className="flex items-start justify-between gap-2 rounded-lg border border-zinc-200 bg-white p-2.5 dark:border-zinc-800 dark:bg-[#111214]"
                >
                  <div className="min-w-0">
                    <div className="truncate font-medium text-zinc-900 dark:text-zinc-100">{d.title}</div>
                    <div className="mt-0.5 text-[11px] text-zinc-500">
                      {d.owner_id} · {d.chunk_count} chunks
                    </div>
                  </div>
                  {d.can_delete && (
                    <button
                      type="button"
                      onClick={() => handleDeleteDoc(d.id)}
                      className="rounded px-1.5 py-0.5 text-[11px] text-zinc-400 hover:text-rose-600"
                    >
                      Hapus
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {activeTab === "users" && profile.role === "admin" && (
          <div className="space-y-3.5">
            <form
              onSubmit={handleCreateUser}
              className="space-y-2 rounded-xl border border-zinc-200 bg-white p-3 dark:border-zinc-800 dark:bg-[#111214]"
            >
              <div className="font-semibold text-zinc-800 dark:text-zinc-200">Buat User Baru</div>
              <input
                type="text"
                value={newUid}
                onChange={(e) => setNewUid(e.target.value)}
                placeholder="user_id (huruf kecil)"
                className="w-full rounded-lg border border-zinc-200 bg-zinc-50 px-2.5 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900"
              />
              <input
                type="text"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="Nama tampilan"
                className="w-full rounded-lg border border-zinc-200 bg-zinc-50 px-2.5 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900"
              />
              <div className="grid grid-cols-3 gap-1.5">
                <select
                  value={newRole}
                  onChange={(e) => setNewRole(e.target.value as RoleName)}
                  className="rounded-lg border border-zinc-200 bg-zinc-50 px-2 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900"
                >
                  <option value="qa">qa</option>
                  <option value="viewer">viewer</option>
                  <option value="secops">secops</option>
                  <option value="dba_ro">dba_ro</option>
                  <option value="admin">admin</option>
                </select>
                <input
                  type="number"
                  value={newRpm}
                  onChange={(e) => setNewRpm(Number(e.target.value))}
                  placeholder="RPM"
                  className="rounded-lg border border-zinc-200 bg-zinc-50 px-2 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900"
                />
                <input
                  type="number"
                  value={newBudget}
                  onChange={(e) => setNewBudget(Number(e.target.value))}
                  placeholder="Budget"
                  className="rounded-lg border border-zinc-200 bg-zinc-50 px-2 py-1.5 text-xs dark:border-zinc-700 dark:bg-zinc-900"
                />
              </div>
              <button
                type="submit"
                className="w-full rounded-lg bg-zinc-900 py-1.5 text-xs font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-900"
              >
                Tambah User
              </button>
              {userError && <div className="text-[11px] text-rose-600">{userError}</div>}
            </form>

            {issuedKey && (
              <div className="rounded-xl border border-amber-300 bg-amber-50 p-2.5 text-[11px] text-amber-900 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200">
                <div className="font-semibold">API Key Baru (tampil sekali):</div>
                <div className="mt-1 break-all font-mono">{issuedKey}</div>
              </div>
            )}

            <div className="space-y-2">
              <div className="text-[11px] font-medium text-zinc-500">
                Daftar User ({usersLoading ? "..." : users.length})
              </div>
              {users.map((u) => (
                <div
                  key={u.user_id}
                  className="space-y-1.5 rounded-lg border border-zinc-200 bg-white p-2.5 dark:border-zinc-800 dark:bg-[#111214]"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-zinc-900 dark:text-zinc-100">
                      {u.user_id} <span className="font-normal text-zinc-500">({u.role})</span>
                    </span>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] ${
                        u.is_active
                          ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300"
                          : "bg-zinc-200 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400"
                      }`}
                    >
                      {u.is_active ? "Aktif" : "Nonaktif"}
                    </span>
                  </div>
                  <div className="font-mono text-[11px] text-zinc-500">
                    {u.tokens_used_today.toLocaleString("en-US")} /{" "}
                    {u.daily_token_budget === 0 ? "∞" : u.daily_token_budget.toLocaleString("en-US")} tok ·{" "}
                    {u.rpm_limit} rpm
                  </div>
                  <div className="flex gap-1.5 pt-1">
                    <button
                      type="button"
                      onClick={() => handleRotate(u.user_id)}
                      className="rounded border border-zinc-200 px-2 py-0.5 text-[11px] hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
                    >
                      Rotate Key
                    </button>
                    <button
                      type="button"
                      onClick={() => handleToggleActive(u)}
                      className="rounded border border-zinc-200 px-2 py-0.5 text-[11px] hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
                    >
                      {u.is_active ? "Disable" : "Enable"}
                    </button>
                    <button
                      type="button"
                      onClick={() => handleDeleteUser(u.user_id)}
                      className="rounded border border-rose-200 px-2 py-0.5 text-[11px] text-rose-600 hover:bg-rose-50 dark:border-rose-900 dark:hover:bg-rose-950"
                    >
                      Hapus
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}
