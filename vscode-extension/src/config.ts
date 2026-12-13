import * as vscode from "vscode";

const SECRET_API_KEY = "agentworkbench.apiKey";

export class Config {
  constructor(private readonly context: vscode.ExtensionContext) {}

  private section(): vscode.WorkspaceConfiguration {
    return vscode.workspace.getConfiguration("agentworkbench");
  }

  get baseUrl(): string {
    const raw = this.section().get<string>("baseUrl") || "http://127.0.0.1:8000";
    return raw.replace(/\/+$/, "");
  }

  async setBaseUrl(url: string): Promise<void> {
    await this.section().update("baseUrl", url.replace(/\/+$/, ""), vscode.ConfigurationTarget.Global);
  }

  get defaultModel(): string {
    return this.section().get<string>("defaultModel") || "fast";
  }

  async setDefaultModel(model: string): Promise<void> {
    await this.section().update("defaultModel", model, vscode.ConfigurationTarget.Global);
  }

  get maxTokens(): number {
    return this.section().get<number>("maxTokens") || 1024;
  }

  get stream(): boolean {
    return this.section().get<boolean>("stream") ?? true;
  }

  get usageWindowHours(): number {
    return this.section().get<number>("usageWindowHours") || 24;
  }

  get includeWorkspaceContext(): boolean {
    return this.section().get<boolean>("includeWorkspaceContext") ?? true;
  }

  get contextMaxChars(): number {
    return this.section().get<number>("contextMaxChars") || 1500;
  }

  async getApiKey(): Promise<string | undefined> {
    return this.context.secrets.get(SECRET_API_KEY);
  }

  async setApiKey(key: string): Promise<void> {
    await this.context.secrets.store(SECRET_API_KEY, key);
  }

  async clearApiKey(): Promise<void> {
    await this.context.secrets.delete(SECRET_API_KEY);
  }
}