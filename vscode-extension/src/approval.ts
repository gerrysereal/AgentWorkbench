import * as vscode from "vscode";

export type ApprovalKind = "terminal" | "fileEdit" | "tests";

export class ApprovalManager {
  constructor(private readonly output: vscode.OutputChannel) {}

  private policy(kind: ApprovalKind): "ask" | "allow" | "deny" {
    const value = vscode.workspace
      .getConfiguration("agentworkbench")
      .get<string>(`approvals.${kind}`) || "ask";
    return value === "allow" || value === "deny" ? value : "ask";
  }

  async request(kind: ApprovalKind, action: string, detail = ""): Promise<boolean> {
    const policy = this.policy(kind);
    if (policy === "allow") {
      this.output.appendLine(`[approval] ${kind}: ALLOW (policy=allow) — ${action}`);
      return true;
    }
    if (policy === "deny") {
      this.output.appendLine(`[approval] ${kind}: DENY (policy=deny) — ${action}`);
      return false;
    }
    const pick = await vscode.window.showWarningMessage(
      action,
      { modal: true, detail: detail || undefined },
      "Allow",
      "Deny"
    );
    const approved = pick === "Allow";
    this.output.appendLine(`[approval] ${kind}: ${approved ? "ALLOW" : "DENY"} (ask) — ${action}`);
    return approved;
  }
}