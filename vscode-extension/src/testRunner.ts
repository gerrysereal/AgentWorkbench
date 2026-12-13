import * as vscode from "vscode";
import { ExecResult } from "./exec";
import { TestCommand, detectTestCommand } from "./pure";

export class TestRunner {
  constructor(
    private readonly runCommand: (command: string, kind: "tests") => Promise<ExecResult>,
    private readonly output: vscode.OutputChannel
  ) {}

  private async exists(root: string, rel: string): Promise<boolean> {
    try {
      await vscode.workspace.fs.stat(vscode.Uri.joinPath(vscode.Uri.file(root), rel));
      return true;
    } catch {
      return false;
    }
  }

  async detect(): Promise<TestCommand | null> {
    const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!root) {
      return null;
    }
    let packageTestScript: string | undefined;
    try {
      const uri = vscode.Uri.joinPath(vscode.Uri.file(root), "package.json");
      const data = await vscode.workspace.fs.readFile(uri);
      const pkg = JSON.parse(Buffer.from(data).toString("utf8")) as {
        scripts?: Record<string, string>;
      };
      packageTestScript = pkg?.scripts?.test;
    } catch {
      packageTestScript = undefined;
    }
    return detectTestCommand({
      hasPackageJson: await this.exists(root, "package.json"),
      packageTestScript,
      hasPytestIni: await this.exists(root, "pytest.ini"),
      hasPyproject: await this.exists(root, "pyproject.toml"),
      hasGoMod: await this.exists(root, "go.mod"),
      hasCargoToml: await this.exists(root, "Cargo.toml"),
    });
  }

  async run(): Promise<void> {
    const detected = await this.detect();
    if (!detected) {
      void vscode.window.showWarningMessage(
        "AgentWorkbench: test runner tidak terdeteksi (package.json/go.mod/Cargo.toml/pytest)."
      );
      return;
    }
    this.output.appendLine(`[tests] deteksi: ${detected.command} (${detected.reason})`);
    const result = await this.runCommand(detected.command, "tests");
    if (result.denied) {
      void vscode.window.showInformationMessage("AgentWorkbench: test dibatalkan (approval).");
      return;
    }
    if (result.error) {
      void vscode.window.showErrorMessage(`AgentWorkbench: ${result.error}`);
      return;
    }
    const summary = result.ok
      ? `Test lulus (exit ${result.code ?? 0}).`
      : result.timedOut
        ? "Test timeout."
        : `Test gagal (exit ${result.code ?? "?"}).`;
    void (result.ok
      ? vscode.window.showInformationMessage(summary)
      : vscode.window.showErrorMessage(summary));
  }
}