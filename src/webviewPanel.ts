import * as vscode from "vscode";
import * as path from "path";
import * as fs from "fs";

export class CodeVisPanel {
  public static currentPanel: CodeVisPanel | undefined;
  private readonly _panel: vscode.WebviewPanel;
  private readonly _port: number;
  private readonly _outputChannel: vscode.OutputChannel;

  // ── Static API ────────────────────────────────────────────────────────────────

  public static createOrShow(
    extensionUri: vscode.Uri,
    port: number,
    outputChannel: vscode.OutputChannel
  ) {
    const column = vscode.ViewColumn.Beside;

    if (CodeVisPanel.currentPanel) {
      CodeVisPanel.currentPanel._panel.reveal(column);
      // Notify the existing panel of the new port (server restart)
      CodeVisPanel.currentPanel._panel.webview.postMessage({
        type: "server_info",
        port,
      });
      return;
    }

    const panel = vscode.window.createWebviewPanel("codevis", "CodeVis — Code Map", column, {
      enableScripts: true,
      retainContextWhenHidden: true,
      localResourceRoots: [extensionUri],
    });

    CodeVisPanel.currentPanel = new CodeVisPanel(panel, port, outputChannel, extensionUri);
  }

  public static sendMessage(msg: object) {
    CodeVisPanel.currentPanel?._panel.webview.postMessage(msg);
  }

  // ── Instance ──────────────────────────────────────────────────────────────────

  private constructor(
    panel: vscode.WebviewPanel,
    port: number,
    outputChannel: vscode.OutputChannel,
    extensionUri: vscode.Uri
  ) {
    this._panel = panel;
    this._port = port;
    this._outputChannel = outputChannel;

    this._panel.iconPath = vscode.Uri.joinPath(extensionUri, "assets", "icon.png");
    this._panel.webview.html = this._buildHtml(extensionUri);

    this._panel.webview.onDidReceiveMessage((msg) => {
      this._outputChannel.appendLine(`[webview] ${JSON.stringify(msg)}`);
      if (msg.type === "log") {
        this._outputChannel.appendLine(`[webview:log] ${msg.text}`);
      }
    });

    this._panel.onDidDispose(() => {
      CodeVisPanel.currentPanel = undefined;
    });
  }

  // ── HTML Builder ──────────────────────────────────────────────────────────────

  private _buildHtml(extensionUri: vscode.Uri): string {
    // Load the pre-built webview HTML from the extension's webview/ directory
    const webviewDir = vscode.Uri.joinPath(extensionUri, "webview");
    const htmlPath = path.join(webviewDir.fsPath, "index.html");

    let html: string;
    if (fs.existsSync(htmlPath)) {
      html = fs.readFileSync(htmlPath, "utf8");
    } else {
      // Fallback: inline HTML (used during development)
      html = this._fallbackHtml();
    }

    // Inject the WebSocket port
    html = html.replace("__WS_PORT__", String(this._port));
    // Inject CSP nonce-less policy allowing our CDN scripts
    html = html.replace(
      "__CSP__",
      `default-src 'none'; script-src 'unsafe-inline' https://cdnjs.cloudflare.com https://unpkg.com; style-src 'unsafe-inline' https://cdnjs.cloudflare.com https://unpkg.com https://fonts.googleapis.com; font-src https://fonts.gstatic.com; connect-src ws://localhost:${this._port}; img-src data:;`
    );

    return html;
  }

  private _fallbackHtml(): string {
    return `<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="__CSP__">
<title>CodeVis</title>
<style>
  body { background: #0d1117; color: #58a6ff; font-family: monospace;
         display: flex; align-items: center; justify-content: center;
         height: 100vh; margin: 0; flex-direction: column; gap: 12px; }
  p { color: #8b949e; font-size: 13px; }
</style>
</head>
<body>
  <div>⚠️ webview/index.html not found</div>
  <p>Copy the <code>webview/</code> folder into your extension directory.</p>
  <p>WebSocket port: __WS_PORT__</p>
</body>
</html>`;
  }
}
