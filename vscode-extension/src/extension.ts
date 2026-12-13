import * as vscode from "vscode";
import { ApprovalManager } from "./approval";
import { ChatViewProvider } from "./chatView";
import { GatewayClient } from "./client";
import { Config } from "./config";
import { EditorService } from "./editor";
import { CommandExecutor } from "./exec";
import { TestRunner } from "./testRunner";
import { WorkspaceService } from "./workspace";

export function activate(context: vscode.ExtensionContext): void {
  const output = vscode.window.createOutputChannel("AgentWorkbench");
  context.subscriptions.push(output);
  const approvals = new ApprovalManager(output);
  const workspaceService = new WorkspaceService(output);
  const executor = new CommandExecutor(approvals, output, () => workspaceService.root());
  const editorService = new EditorService(approvals, output);
  const testRunner = new TestRunner((command, kind) => executor.run(command, kind), output);

  const config = new Config(context);
  const provider = new ChatViewProvider(context, config, () =>
    workspaceService.contextBlock(config.contextMaxChars)
  );

  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider(ChatViewProvider.viewType, provider, {
      webviewOptions: { retainContextWhenHidden: true },
    })
  );

  const setBaseUrl = vscode.commands.registerCommand("agentworkbench.setBaseUrl", async () => {
    const value = await vscode.window.showInputBox({
      title: "AgentWorkbench: Gateway URL",
      value: config.baseUrl,
      prompt: "Contoh: http://127.0.0.1:8000",
      validateInput: (v) => (/^https?:\/\//.test(v) ? undefined : "Harus diawali http:// atau https://"),
    });
    if (!value) {
      return;
    }
    await config.setBaseUrl(value.trim());
    await provider.refreshState();
    void vscode.window.showInformationMessage(`AgentWorkbench: gateway ${config.baseUrl}`);
  });

  const login = vscode.commands.registerCommand("agentworkbench.login", async () => {
    const base = await vscode.window.showInputBox({
      title: "AgentWorkbench 1/2: Gateway URL",
      value: config.baseUrl,
      prompt: "Base URL gateway AgentWorkbench",
      validateInput: (v) => (/^https?:\/\//.test(v) ? undefined : "Harus diawali http:// atau https://"),
    });
    if (!base) {
      return;
    }
    await config.setBaseUrl(base.trim());
    const key = await vscode.window.showInputBox({
      title: "AgentWorkbench 2/2: API Key",
      password: true,
      prompt: "Tempel API key (GATEWAY_API_KEY atau key dari /v1/keys)",
      ignoreFocusOut: true,
      validateInput: (v) => (v.trim().length >= 8 ? undefined : "API key terlalu pendek"),
    });
    if (!key) {
      return;
    }
    try {
      const models = await new GatewayClient(config.baseUrl, key.trim()).listModels();
      await config.setApiKey(key.trim());
      await provider.refreshState();
      void vscode.window.showInformationMessage(`AgentWorkbench: login berhasil (${models.length} model).`);
    } catch (err) {
      void vscode.window.showErrorMessage(`Login gagal: ${(err as Error).message}`);
    }
  });

  const logout = vscode.commands.registerCommand("agentworkbench.logout", async () => {
    await config.clearApiKey();
    await provider.refreshState();
    void vscode.window.showInformationMessage("AgentWorkbench: logout.");
  });

  const selectModel = vscode.commands.registerCommand("agentworkbench.selectModel", async () => {
    const key = await config.getApiKey();
    if (!key) {
      const pick = await vscode.window.showWarningMessage("Belum login.", "Login");
      if (pick) {
        await vscode.commands.executeCommand("agentworkbench.login");
      }
      return;
    }
    try {
      const models = await new GatewayClient(config.baseUrl, key).listModels();
      const picked = await vscode.window.showQuickPick(
        models.map((m) => ({ label: m.id, description: m.owned_by ?? "" })),
        { placeHolder: "Pilih model AgentWorkbench" }
      );
      if (picked) {
        await config.setDefaultModel(picked.label);
        provider.setModel(picked.label);
      }
    } catch (err) {
      void vscode.window.showErrorMessage(`Gagal memuat model: ${(err as Error).message}`);
    }
  });

  const workspaceContext = vscode.commands.registerCommand("agentworkbench.workspaceContext", async () => {
    const block = await workspaceService.contextBlock(4000);
    const doc = await vscode.workspace.openTextDocument({ content: block, language: "markdown" });
    await vscode.window.showTextDocument(doc, { preview: true });
  });

  const readFile = vscode.commands.registerCommand("agentworkbench.readFile", async () => {
    const files = await workspaceService.listFiles(400);
    if (!files.length) {
      void vscode.window.showInformationMessage("AgentWorkbench: tidak ada file workspace.");
      return;
    }
    const picks = files.map((uri) => ({ label: vscode.workspace.asRelativePath(uri), uri }));
    const picked = await vscode.window.showQuickPick(picks, { placeHolder: "Pilih file untuk dibuka" });
    if (!picked) {
      return;
    }
    const doc = await vscode.workspace.openTextDocument(picked.uri);
    await vscode.window.showTextDocument(doc, { preview: true });
  });

  const searchCode = vscode.commands.registerCommand("agentworkbench.searchCode", async () => {
    const pattern = await vscode.window.showInputBox({
      title: "AgentWorkbench: Cari kode",
      prompt: "Regex atau teks (contoh: auth_ref|TODO|validate_public_url)",
    });
    if (!pattern) {
      return;
    }
    const hits = await workspaceService.search(pattern, 80);
    if (!hits.length) {
      void vscode.window.showInformationMessage(`AgentWorkbench: tidak ada hasil untuk '${pattern}'.`);
      return;
    }
    const picked = await vscode.window.showQuickPick(
      hits.map((h) => ({
        label: `${vscode.workspace.asRelativePath(h.uri)}:${h.line}`,
        description: h.text,
        hit: h,
      })),
      { placeHolder: `${hits.length} hasil` }
    );
    if (!picked) {
      return;
    }
    const doc = await vscode.workspace.openTextDocument(picked.hit.uri);
    const editor = await vscode.window.showTextDocument(doc, { preview: true });
    const pos = new vscode.Position(picked.hit.line - 1, 0);
    editor.selection = new vscode.Selection(pos, pos);
    editor.revealRange(new vscode.Range(pos, pos), vscode.TextEditorRevealType.InCenter);
  });

  const diagnostics = vscode.commands.registerCommand("agentworkbench.diagnostics", async () => {
    const d = workspaceService.diagnostics();
    const content = [
      "# Diagnostik Workspace",
      "",
      `Errors: ${d.errors}`,
      `Warnings: ${d.warnings}`,
      "",
      ...d.lines.map((line) => `- ${line}`),
    ].join("\n");
    const doc = await vscode.workspace.openTextDocument({ content, language: "markdown" });
    await vscode.window.showTextDocument(doc, { preview: true });
  });

  const runCommand = vscode.commands.registerCommand("agentworkbench.runCommand", async () => {
    const raw = await vscode.window.showInputBox({
      title: "AgentWorkbench: Jalankan perintah",
      prompt: "Allowlist, tanpa shell. Contoh: npm test",
    });
    if (!raw) {
      return;
    }
    const result = await executor.run(raw, "terminal");
    output.show(true);
    if (result.error) {
      void vscode.window.showErrorMessage(`AgentWorkbench: ${result.error}`);
      return;
    }
    if (result.denied) {
      void vscode.window.showInformationMessage("AgentWorkbench: perintah dibatalkan (approval).");
      return;
    }
    const summary = result.ok
      ? `Perintah sukses (exit ${result.code ?? 0}).`
      : result.timedOut
        ? "Perintah timeout."
        : `Perintah gagal (exit ${result.code ?? "?"}).`;
    void (result.ok ? vscode.window.showInformationMessage(summary) : vscode.window.showErrorMessage(summary));
  });

  const runTests = vscode.commands.registerCommand("agentworkbench.runTests", () => testRunner.run());

  const applyResponse = vscode.commands.registerCommand("agentworkbench.applyResponse", async () => {
    const text = provider.getLastAssistant();
    if (!text.trim()) {
      void vscode.window.showInformationMessage("AgentWorkbench: belum ada balasan agent untuk diterapkan.");
      return;
    }
    await editorService.previewAndApply(text);
  });

  context.subscriptions.push(
    setBaseUrl,
    login,
    logout,
    selectModel,
    workspaceContext,
    readFile,
    searchCode,
    diagnostics,
    runCommand,
    runTests,
    applyResponse,
    vscode.commands.registerCommand("agentworkbench.refreshUsage", () => provider.pushUsage()),
    vscode.commands.registerCommand("agentworkbench.newChat", () => provider.newChat())
  );
}

export function deactivate(): void {
  // tidak ada resource yang perlu dibersihkan
}