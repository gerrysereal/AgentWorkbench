import * as vscode from "vscode";
import { ApprovalManager } from "./approval";

export class EditorService {
  constructor(
    private readonly approvals: ApprovalManager,
    private readonly output: vscode.OutputChannel
  ) {}

  private propose(doc: vscode.TextDocument, editor: vscode.TextEditor, text: string):
    | { newContent: string; mode: "insert" | "replace" }
    | undefined {
    const content = doc.getText();
    const sel = editor.selection;
    if (sel.isEmpty) {
      const offset = doc.offsetAt(sel.active);
      return { newContent: content.slice(0, offset) + text + content.slice(offset), mode: "insert" };
    }
    const start = doc.offsetAt(sel.start);
    const end = doc.offsetAt(sel.end);
    return { newContent: content.slice(0, start) + text + content.slice(end), mode: "replace" };
  }

  /** Preview diff lalu terapkan (dengan approval) ke selection/cursor aktif. */
  async previewAndApply(text: string, title = "AgentWorkbench"): Promise<boolean> {
    if (!text || !text.trim()) {
      void vscode.window.showInformationMessage("AgentWorkbench: tidak ada teks untuk diterapkan.");
      return false;
    }
    const editor = vscode.window.activeTextEditor;
    if (!editor) {
      void vscode.window.showWarningMessage("AgentWorkbench: buka file di editor terlebih dahulu.");
      return false;
    }
    const doc = editor.document;
    if (doc.uri.scheme !== "file" && doc.uri.scheme !== "untitled") {
      void vscode.window.showWarningMessage("AgentWorkbench: hanya file workspace/untitled yang didukung.");
      return false;
    }
    const proposal = this.propose(doc, editor, text);
    if (!proposal) {
      return false;
    }
    const originalText = doc.getText();

    const virtual = await vscode.workspace.openTextDocument({
      content: proposal.newContent,
      language: doc.languageId,
    });
    await vscode.commands.executeCommand(
      "vscode.diff",
      doc.uri,
      virtual.uri,
      `${title} — ${proposal.mode} preview`
    );
    const relative = vscode.workspace.asRelativePath(doc.uri);
    const approved = await this.approvals.request(
      "fileEdit",
      `Terapkan perubahan (${proposal.mode}) ke ${relative}?`,
      `${text.length} karakter akan ${proposal.mode === "insert" ? "disisipkan" : "menggantikan selection"}.`
    );
    if (!approved) {
      this.output.appendLine(`[edit] dibatalkan oleh approval — ${relative}`);
      return false;
    }

    let applied = false;
    if (doc.isUntitled) {
      const full = new vscode.Range(doc.positionAt(0), doc.positionAt(originalText.length));
      applied = await editor.edit((builder) => builder.replace(full, proposal.newContent));
    } else {
      const edit = new vscode.WorkspaceEdit();
      const full = new vscode.Range(doc.positionAt(0), doc.positionAt(originalText.length));
      edit.replace(doc.uri, full, proposal.newContent);
      applied = await vscode.workspace.applyEdit(edit);
      if (applied) {
        try {
          await doc.save();
        } catch (err) {
          this.output.appendLine(`[edit] save gagal: ${(err as Error).message}`);
        }
      }
    }
    this.output.appendLine(`[edit] applied=${applied} mode=${proposal.mode} file=${doc.uri.fsPath}`);
    void vscode.window.showInformationMessage(
      applied ? "AgentWorkbench: perubahan diterapkan." : "AgentWorkbench: gagal menerapkan perubahan."
    );
    return applied;
  }
}