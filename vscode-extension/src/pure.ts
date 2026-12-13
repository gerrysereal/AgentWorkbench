export const DEFAULT_ALLOWED_COMMANDS = [
  "npm", "npx", "pnpm", "yarn", "node", "tsc", "eslint", "prettier",
  "python", "python3", "pytest", "pip", "poetry", "uv",
  "go", "cargo", "rustc", "make", "cmake", "dotnet", "java", "mvn", "gradle",
  "git", "bash", "sh", "zsh",
];

/**
 * Tokenizer aman: tanpa shell, tanpa metacharacter. Mengembalikan null bila
 * perintah kosong, kutip tidak seimbang, atau memuat operator shell berbahaya.
 */
export function parseCommandLine(input: string): string[] | null {
  const raw = (input || "").trim();
  if (!raw) {
    return null;
  }
  if (/[;&|<>`]/.test(raw) || raw.includes("$(") || raw.includes("${")) {
    return null;
  }
  const out: string[] = [];
  let cur = "";
  let quote: string | null = null;
  let has = false;
  for (const ch of raw) {
    if (quote) {
      if (ch === quote) {
        quote = null;
      } else {
        cur += ch;
      }
      has = true;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      has = true;
      continue;
    }
    if (/\s/.test(ch)) {
      if (has) {
        out.push(cur);
        cur = "";
        has = false;
      }
      continue;
    }
    cur += ch;
    has = true;
  }
  if (quote) {
    return null;
  }
  if (has) {
    out.push(cur);
  }
  return out.length ? out : null;
}

export function isAllowedBinary(command: string, allowlist: string[]): boolean {
  const base = (command || "").split(/[\\/]/).pop() || "";
  const normalized = base.toLowerCase().replace(/\.(exe|cmd|bat)$/, "");
  if (!normalized) {
    return false;
  }
  return allowlist.some((x) => x.toLowerCase() === normalized);
}

export interface ProjectSignals {
  hasPackageJson?: boolean;
  packageTestScript?: string;
  hasPytestIni?: boolean;
  hasPyproject?: boolean;
  hasGoMod?: boolean;
  hasCargoToml?: boolean;
}

export interface TestCommand {
  command: string;
  reason: string;
}

export function detectTestCommand(signals: ProjectSignals): TestCommand | null {
  if (signals.hasPackageJson && signals.packageTestScript && signals.packageTestScript.trim()) {
    return { command: "npm test", reason: "package.json scripts.test" };
  }
  if (signals.hasGoMod) {
    return { command: "go test ./...", reason: "go.mod terdeteksi" };
  }
  if (signals.hasCargoToml) {
    return { command: "cargo test", reason: "Cargo.toml terdeteksi" };
  }
  if (signals.hasPytestIni) {
    return { command: "pytest -q", reason: "pytest.ini terdeteksi" };
  }
  if (signals.hasPyproject) {
    return { command: "python -m pytest -q", reason: "pyproject.toml terdeteksi" };
  }
  if (signals.hasPackageJson) {
    return { command: "npm test", reason: "package.json (fallback)" };
  }
  return null;
}

export interface WorkspaceInfo {
  folders: string[];
  activeFile?: string;
  languageId?: string;
  openFiles?: string[];
  selectionPreview?: string;
  errors?: number;
  warnings?: number;
  diagnosticLines?: string[];
  maxChars?: number;
}

/**
 * Bangun blok `<workspace_context>` ringkas untuk ditempel ke system message.
 * Dibatasi maxChars agar hemat token.
 */
export function buildContextBlock(info: WorkspaceInfo): string {
  const maxChars = info.maxChars && info.maxChars > 0 ? info.maxChars : 1500;
  const lines: string[] = ["<workspace_context>"];
  if (info.folders.length) {
    lines.push(`folders: ${info.folders.join(", ")}`);
  }
  if (info.activeFile) {
    lines.push(`active_file: ${info.activeFile}`);
  }
  if (info.languageId) {
    lines.push(`language: ${info.languageId}`);
  }
  if (info.openFiles && info.openFiles.length) {
    lines.push(`open_files: ${info.openFiles.slice(0, 8).join(", ")}`);
  }
  if (typeof info.errors === "number" || typeof info.warnings === "number") {
    lines.push(`diagnostics: ${info.errors ?? 0} error(s), ${info.warnings ?? 0} warning(s)`);
  }
  if (info.diagnosticLines && info.diagnosticLines.length) {
    lines.push("diagnostic_items:");
    for (const d of info.diagnosticLines.slice(0, 5)) {
      lines.push(`- ${d}`);
    }
  }
  if (info.selectionPreview && info.selectionPreview.trim()) {
    lines.push("selection:");
    lines.push(info.selectionPreview.slice(0, 600));
  }
  lines.push("</workspace_context>");
  const joined = lines.join("\n");
  if (joined.length <= maxChars) {
    return joined;
  }
  return joined.slice(0, Math.max(0, maxChars - 30)) + "\n[...context dipangkas...]\n</workspace_context>";
}

export function parseSemver(version: string): [number, number, number] {
  const match = (version || "").trim().replace(/^v/, "").match(/^(\d+)\.(\d+)\.(\d+)/);
  if (!match) {
    return [0, 0, 0];
  }
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

export function compareVersions(a: string, b: string): number {
  const pa = parseSemver(a);
  const pb = parseSemver(b);
  for (let i = 0; i < 3; i++) {
    if (pa[i] !== pb[i]) {
      return pa[i] < pb[i] ? -1 : 1;
    }
  }
  return 0;
}

/** Kompatibilitas mengikuti kebijakan: gateway >= versi minimum yang didukung extension. */
export function isCompatibleVersion(version: string, minimum: string): boolean {
  return compareVersions(version, minimum) >= 0;
}