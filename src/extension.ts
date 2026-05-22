import * as vscode from "vscode";
import * as cp from "child_process";
import * as path from "path";
import * as net from "net";
import * as fs from "fs";
import { CodeVisPanel } from "./webviewPanel";

let serverProcess: cp.ChildProcess | undefined;
let currentPort: number | undefined;
let outputChannel: vscode.OutputChannel;

// ── Port Utilities ─────────────────────────────────────────────────────────────

async function findFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address() as net.AddressInfo;
      server.close(() => resolve(addr.port));
    });
  });
}

// ── Python Resolver ────────────────────────────────────────────────────────────

function resolvePython(): string {
  const config = vscode.workspace.getConfiguration("codevis");
  const configured = config.get<string>("pythonPath", "").trim();
  if (configured) return configured;

  // Try the Python extension's selected interpreter first
  const pythonExt = vscode.extensions.getExtension("ms-python.python");
  if (pythonExt?.isActive) {
    const api = pythonExt.exports;
    const envPath = api?.environments?.getActiveEnvironmentPath?.()?.path;
    if (envPath) return path.join(envPath, "python");
  }

  return process.platform === "win32" ? "python" : "python3";
}

// ── Server Lifecycle ───────────────────────────────────────────────────────────

async function startServer(workspaceDir: string, extensionPath: string): Promise<number> {
  stopServer();

  const port = await findFreePort();
  const serverScript = path.join(extensionPath, "parser", "server.py");
  const pythonCmd = resolvePython();

  outputChannel.appendLine(`[CodeVis] Starting parser server...`);
  outputChannel.appendLine(`[CodeVis] Python: ${pythonCmd}`);
  outputChannel.appendLine(`[CodeVis] Workspace: ${workspaceDir}`);
  outputChannel.appendLine(`[CodeVis] Port: ${port}`);

  serverProcess = cp.spawn(pythonCmd, [serverScript, workspaceDir, String(port)], {
    cwd: path.join(extensionPath, "parser"),
    env: { ...process.env },
  });

  serverProcess.stdout?.on("data", (data: Buffer) => {
    const text = data.toString().trim();
    outputChannel.appendLine(`[server] ${text}`);
  });

  serverProcess.stderr?.on("data", (data: Buffer) => {
    const text = data.toString().trim();
    outputChannel.appendLine(`[server:err] ${text}`);
  });

  serverProcess.on("exit", (code, signal) => {
    outputChannel.appendLine(`[CodeVis] Server exited (code=${code}, signal=${signal})`);
    if (code !== 0 && code !== null) {
      vscode.window
        .showErrorMessage(
          "CodeVis: Parser server failed. Make sure Python dependencies are installed.",
          "Show Output",
          "Install Dependencies"
        )
        .then((choice) => {
          if (choice === "Show Output") outputChannel.show();
          if (choice === "Install Dependencies") {
            const terminal = vscode.window.createTerminal("CodeVis Setup");
            terminal.show();
            terminal.sendText(
              `cd "${path.join(extensionPath, "parser")}" && "${pythonCmd}" -m pip install websockets watchdog`
            );
          }
        });
    }
  });

  // Wait for CODEVIS_READY signal or timeout
  await new Promise<void>((resolve, reject) => {
    const timeout = setTimeout(() => {
      outputChannel.appendLine("[CodeVis] Server startup timed out, proceeding anyway...");
      resolve();
    }, 8000);

    serverProcess!.stdout?.on("data", (data: Buffer) => {
      if (data.toString().includes("CODEVIS_READY")) {
        clearTimeout(timeout);
        resolve();
      }
    });

    serverProcess!.on("exit", (code) => {
      clearTimeout(timeout);
      if (code !== 0) reject(new Error(`Server exited with code ${code}`));
    });
  });

  return port;
}

function stopServer() {
  if (serverProcess) {
    outputChannel.appendLine("[CodeVis] Stopping server...");
    serverProcess.kill("SIGTERM");
    serverProcess = undefined;
    currentPort = undefined;
  }
}

// ── Activation ─────────────────────────────────────────────────────────────────

export function activate(context: vscode.ExtensionContext) {
  outputChannel = vscode.window.createOutputChannel("CodeVis");
  context.subscriptions.push(outputChannel);

  // ── Open Map Command ──────────────────────────────────────────────────────────
  context.subscriptions.push(
    vscode.commands.registerCommand("codevis.openMap", async () => {
      const workspaceFolder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      if (!workspaceFolder) {
        vscode.window.showErrorMessage("CodeVis: Please open a workspace folder first.");
        return;
      }

      // Check parser files exist
      const serverScript = path.join(context.extensionPath, "parser", "server.py");
      if (!fs.existsSync(serverScript)) {
        vscode.window.showErrorMessage(
          "CodeVis: Parser files not found. Check extension installation."
        );
        return;
      }

      await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: "CodeVis: Starting parser server...",
          cancellable: false,
        },
        async () => {
          try {
            currentPort = await startServer(workspaceFolder, context.extensionPath);
            CodeVisPanel.createOrShow(context.extensionUri, currentPort, outputChannel);
          } catch (err) {
            vscode.window.showErrorMessage(`CodeVis: Failed to start server — ${err}`);
            outputChannel.show();
          }
        }
      );
    })
  );

  // ── Refresh Command ───────────────────────────────────────────────────────────
  context.subscriptions.push(
    vscode.commands.registerCommand("codevis.refreshMap", () => {
      CodeVisPanel.sendMessage({ type: "refresh" });
    })
  );

  context.subscriptions.push({ dispose: stopServer });
}

export function deactivate() {
  stopServer();
}
