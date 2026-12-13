import * as vscode from "vscode";
import { ChatViewProvider } from "./chatView";
import { GatewayClient } from "./client";
import { Config } from "./config";

export function activate(context: vscode.ExtensionContext): void {
  const config = new Config(context);
  const provider = new ChatViewProvider(context, config);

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

  context.subscriptions.push(
    setBaseUrl,
    login,
    logout,
    selectModel,
    vscode.commands.registerCommand("agentworkbench.refreshUsage", () => provider.pushUsage()),
    vscode.commands.registerCommand("agentworkbench.newChat", () => provider.newChat())
  );
}

export function deactivate(): void {
  // tidak ada resource yang perlu dibersihkan
}