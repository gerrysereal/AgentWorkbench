import { spawn } from "child_process";
import * as vscode from "vscode";
import { ApprovalManager } from "./approval";
import { DEFAULT_ALLOWED_COMMANDS, isAllowedBinary, parseCommandLine } from "./pure";

export interface ExecResult {
  ok: boolean;
  code: number | null;
  stdout: string;
  stderr: string;
  command: string;
  timedOut?: boolean;
  denied?: boolean;
  error?: string;
}

const MAX_CAPTURE = 200_000;
const SAFE_ENV_KEYS = [
  "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TMP",
  "SystemRoot", "ComSpec", "PATHEXT", "APPDATA", "LOCALAPPDATA", "USERPROFILE",
  "NPM_CONFIG_CACHE", "NODE_OPTIONS",
];

function safeEnv(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const key of SAFE_ENV_KEYS) {
    const value = process.env[key];
    if (value !== undefined) {
      env[key] = value;
    }
  }
  return env;
}

export class CommandExecutor {
  constructor(
    private readonly approvals: ApprovalManager,
    private readonly output: vscode.OutputChannel,
    private readonly getRoot: () => string | undefined
  ) {}

  async run(
    raw: string,
    kind: "terminal" | "tests" = "terminal",
    opts: { timeoutSec?: number } = {}
  ): Promise<ExecResult> {
    const argv = parseCommandLine(raw);
    if (!argv) {
      return {
        ok: false, code: null, stdout: "", stderr: "", command: raw,
        error: "Perintah tidak valid atau memuat operator shell berbahaya (; & | < > ` $).",
      };
    }
    const cfg = vscode.workspace.getConfiguration("agentworkbench");
    const allowlist = cfg.get<string[]>("allowedCommands") || DEFAULT_ALLOWED_COMMANDS;
    if (!isAllowedBinary(argv[0], allowlist)) {
      return {
        ok: false, code: null, stdout: "", stderr: "", command: argv.join(" "),
        error: `Binary '${argv[0]}' tidak diizinkan oleh allowlist AgentWorkbench.`,
      };
    }
    const root = this.getRoot();
    if (!root) {
      return {
        ok: false, code: null, stdout: "", stderr: "", command: argv.join(" "),
        error: "Tidak ada workspace terbuka untuk menjalankan perintah.",
      };
    }

    const approved = await this.approvals.request(
      kind,
      `Jalankan perintah: ${argv.join(" ")}?`,
      `cwd: ${root}`
    );
    if (!approved) {
      return { ok: false, code: null, stdout: "", stderr: "", command: argv.join(" "), denied: true };
    }

    const timeoutSec = opts.timeoutSec ?? (cfg.get<number>("commandTimeoutSec") || 120);
    return await new Promise<ExecResult>((resolve) => {
      let stdout = "";
      let stderr = "";
      let timedOut = false;
      let settled = false;
      let timer: NodeJS.Timeout | undefined;
      this.output.show(true);
      this.output.appendLine(`$ ${argv.join(" ")}  (cwd=${root})`);

      const finish = (result: ExecResult) => {
        if (settled) {
          return;
        }
        settled = true;
        clearTimeout(timer);
        this.output.appendLine(`[exit ${result.code ?? "?"}]`);
        resolve(result);
      };

      const child = spawn(argv[0], argv.slice(1), {
        cwd: root,
        shell: false,
        env: safeEnv(),
      });

      const timerHandle = setTimeout(() => {
        timedOut = true;
        child.kill("SIGKILL");
      }, Math.max(5, timeoutSec) * 1000);
      timer = timerHandle;

      child.stdout?.on("data", (buf: Buffer) => {
        stdout = (stdout + buf.toString("utf8")).slice(-MAX_CAPTURE);
      });
      child.stderr?.on("data", (buf: Buffer) => {
        stderr = (stderr + buf.toString("utf8")).slice(-MAX_CAPTURE);
      });
      child.on("error", (err) => {
        finish({
          ok: false, code: null, stdout, stderr, command: argv.join(" "),
          error: `Gagal menjalankan '${argv[0]}': ${err.message}`,
        });
      });
      child.on("close", (code) => {
        finish({
          ok: !timedOut && code === 0,
          code,
          stdout,
          stderr,
          command: argv.join(" "),
          timedOut: timedOut || undefined,
        });
      });
    });
  }
}