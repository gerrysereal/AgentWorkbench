import * as vscode from "vscode";
import { WorkspaceInfo, buildContextBlock } from "./pure";

const EXCLUDE_GLOB =
  "**/{node_modules,.git,dist,out,build,.venv,venv,target,__pycache__,coverage,.next}/**";

export interface SearchHit {
  uri: vscode.Uri;
  line: number;
  text: string;
}

export class WorkspaceService {
  constructor(private readonly output: vscode.OutputChannel) {}

  root(): string | undefined {
    return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  }

  async listFiles(limit = 300): Promise<vscode.Uri[]> {
    if (!vscode.workspace.workspaceFolders?.length) {
      return [];
    }
    return await vscode.workspace.findFiles("**/*", EXCLUDE_GLOB, Math.max(1, limit));
  }

  async readFile(uri: vscode.Uri, maxChars = 20000): Promise<string> {
    const doc = await vscode.workspace.openTextDocument(uri);
    const text = doc.getText();
    if (text.length <= maxChars) {
      return text;
    }
    return text.slice(0, maxChars) + "\n[...file dipotong...]";
  }

  async search(pattern: string, maxResults = 50): Promise<SearchHit[]> {
    const needle = (pattern || "").trim();
    if (!needle) {
      return [];
    }
    let rx: RegExp;
    try {
      rx = new RegExp(needle, "i");
    } catch {
      rx = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i");
    }
    const results: SearchHit[] = [];
    const files = await this.listFiles(400);
    for (const uri of files) {
      if (results.length >= maxResults) {
        break;
      }
      try {
        const data = await vscode.workspace.fs.readFile(uri);
        if (data.byteLength > 200_000) {
          continue;
        }
        const lines = Buffer.from(data).toString("utf8").split(/\r?\n/);
        for (let i = 0; i < lines.length && results.length < maxResults; i++) {
          if (rx.test(lines[i])) {
            results.push({ uri, line: i + 1, text: lines[i].trim().slice(0, 200) });
          }
        }
      } catch (err) {
        this.output.appendLine(`[search] skip ${uri.fsPath}: ${(err as Error).message}`);
      }
    }
    return results;
  }

  diagnostics(uri?: vscode.Uri): { errors: number; warnings: number; lines: string[] } {
    const entries: Array<[vscode.Uri, readonly vscode.Diagnostic[]]> = uri
      ? [[uri, vscode.languages.getDiagnostics(uri)]]
      : (vscode.languages.getDiagnostics() as Array<[vscode.Uri, readonly vscode.Diagnostic[]]>);
    let errors = 0;
    let warnings = 0;
    const lines: string[] = [];
    for (const [u, diags] of entries) {
      for (const d of diags) {
        if (d.severity === vscode.DiagnosticSeverity.Error) {
          errors++;
        } else if (d.severity === vscode.DiagnosticSeverity.Warning) {
          warnings++;
        }
        if (lines.length < 8) {
          lines.push(
            `${vscode.workspace.asRelativePath(u)}:${d.range.start.line + 1} ${d.message.slice(0, 160)}`
          );
        }
      }
    }
    return { errors, warnings, lines };
  }

  selectionText(): string | undefined {
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.selection.isEmpty) {
      return undefined;
    }
    return editor.document.getText(editor.selection);
  }

  async contextBlock(maxChars = 1500): Promise<string> {
    const folders = (vscode.workspace.workspaceFolders ?? []).map((f) => f.name);
    const editor = vscode.window.activeTextEditor;
    const activeFile = editor ? vscode.workspace.asRelativePath(editor.document.uri) : undefined;
    const languageId = editor?.document.languageId;
    const openFiles = (vscode.workspace.textDocuments ?? [])
      .filter((d) => !d.isUntitled)
      .map((d) => vscode.workspace.asRelativePath(d.uri))
      .slice(0, 8);
    const diag = this.diagnostics(editor?.document.uri);
    const info: WorkspaceInfo = {
      folders,
      activeFile,
      languageId,
      openFiles,
      selectionPreview: this.selectionText(),
      errors: diag.errors,
      warnings: diag.warnings,
      diagnosticLines: diag.lines,
      maxChars,
    };
    return buildContextBlock(info);
  }
}