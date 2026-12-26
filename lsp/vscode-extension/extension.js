'use strict';

const vscode = require('vscode');
const cp = require('child_process');
const path = require('path');

let client;
let output;

class LspClient {
  constructor(context, out) {
    this.context = context;
    this.out = out;
    this.proc = null;
    this.buffer = Buffer.alloc(0);
    this.nextId = 1;
    this.pending = new Map();
    this.readyPromise = null;
    this.opened = new Set();
    this.stopped = false;
  }

  start() {
    if (this.readyPromise) return this.readyPromise;
    const cfg = vscode.workspace.getConfiguration('ail');
    const python = cfg.get('pythonPath', 'python') || 'python';
    const serverPath = path.join(this.context.extensionPath, 'ail_lsp.py');
    const ws = vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0];
    const cwd = ws ? ws.uri.fsPath : this.context.extensionPath;
    this.out.appendLine('[ail-lsp] starting: ' + python + ' ' + serverPath + ' (cwd=' + cwd + ')');
    try {
      this.proc = cp.spawn(python, [serverPath, '--stdio'], {
        cwd: cwd,
        env: process.env,
        stdio: ['pipe', 'pipe', 'pipe'],
      });
    } catch (e) {
      this.readyPromise = Promise.reject(e);
      return this.readyPromise;
    }
    this.proc.stdout.on('data', (chunk) => this.onData(chunk));
    this.proc.stderr.on('data', (chunk) => this.out.append(chunk.toString()));
    this.proc.on('error', (err) => {
      this.out.appendLine('[ail-lsp] spawn error: ' + (err && err.stack || err));
      this.failAll(err);
    });
    this.proc.on('exit', (code, signal) => {
      this.out.appendLine('[ail-lsp] server exited (code=' + code + ', signal=' + signal + ')');
      this.failAll(new Error('AIL language server exited (code=' + code + ')'));
    });
    const rootUri = ws ? ws.uri.toString() : null;
    const params = {
      processId: process.pid,
      rootUri: rootUri,
      rootPath: ws ? ws.uri.fsPath : null,
      capabilities: {
        textDocument: {
          completion: { completionItem: { snippetSupport: false, documentationFormat: ['plaintext', 'markdown'] } },
          synchronization: { didSave: false, dynamicRegistration: false },
        },
      },
      workspaceFolders: ws ? [{ uri: ws.uri.toString(), name: ws.name }] : null,
    };
    this.readyPromise = this.request('initialize', params).then((res) => {
      this.out.appendLine('[ail-lsp] initialized ' + (res && res.serverInfo ? res.serverInfo.name + ' ' + res.serverInfo.version : ''));
      this.notify('initialized', {});
      return res;
    });
    return this.readyPromise;
  }

  ready() {
    return this.start();
  }

  failAll(err) {
    for (const p of this.pending.values()) p.reject(err);
    this.pending.clear();
  }

  send(obj) {
    if (!this.proc || this.stopped) return false;
    try {
      const body = Buffer.from(JSON.stringify(obj), 'utf8');
      this.proc.stdin.write('Content-Length: ' + body.length + '\r\n\r\n');
      this.proc.stdin.write(body);
      return true;
    } catch (e) {
      this.out.appendLine('[ail-lsp] write error: ' + e);
      return false;
    }
  }

  request(method, params) {
    return new Promise((resolve, reject) => {
      const id = this.nextId++;
      this.pending.set(id, { resolve, reject, method });
      if (!this.send({ jsonrpc: '2.0', id: id, method: method, params: params })) {
        this.pending.delete(id);
        reject(new Error('AIL language server is not running'));
      }
    });
  }

  notify(method, params) {
    this.send({ jsonrpc: '2.0', method: method, params: params });
  }

  onData(chunk) {
    this.buffer = Buffer.concat([this.buffer, chunk]);
    for (;;) {
      let sep = this.buffer.indexOf('\r\n\r\n');
      let sepLen = 4;
      if (sep < 0) {
        sep = this.buffer.indexOf('\n\n');
        sepLen = 2;
      }
      if (sep < 0) return;
      const head = this.buffer.slice(0, sep).toString('ascii');
      const m = /Content-Length:\s*(\d+)/i.exec(head);
      if (!m) {
        this.buffer = this.buffer.slice(sep + sepLen);
        continue;
      }
      const len = parseInt(m[1], 10);
      const start = sep + sepLen;
      if (this.buffer.length < start + len) return;
      const body = this.buffer.slice(start, start + len).toString('utf8');
      this.buffer = this.buffer.slice(start + len);
      let msg;
      try {
        msg = JSON.parse(body);
      } catch (e) {
        continue;
      }
      this.dispatch(msg);
    }
  }

  dispatch(msg) {
    if (msg.id !== undefined && (msg.result !== undefined || msg.error !== undefined)) {
      const p = this.pending.get(msg.id);
      if (p) {
        this.pending.delete(msg.id);
        if (msg.error) p.reject(new Error(msg.error.message || 'LSP error'));
        else p.resolve(msg.result);
      }
      return;
    }
    if (msg.method === 'window/logMessage' && msg.params) {
      this.out.appendLine(String(msg.params.message || ''));
    }
  }

  ensureOpen(document) {
    const uri = document.uri.toString();
    if (!this.opened.has(uri)) {
      this.opened.add(uri);
      this.notify('textDocument/didOpen', {
        textDocument: {
          uri: uri,
          languageId: document.languageId || 'ail',
          version: document.version,
          text: document.getText(),
        },
      });
    } else {
      this.notify('textDocument/didChange', {
        textDocument: { uri: uri, version: document.version },
        contentChanges: [{ text: document.getText() }],
      });
    }
  }

  syncDocument(document) {
    return this.ready().then(() => {
      this.ensureOpen(document);
    });
  }

  closeDocument(document) {
    const uri = document.uri.toString();
    if (!this.opened.has(uri)) return;
    this.opened.delete(uri);
    this.notify('textDocument/didClose', { textDocument: { uri: uri } });
  }

  dispose() {
    this.stopped = true;
    this.failAll(new Error('AIL client disposed'));
    if (this.proc) {
      try {
        this.proc.kill();
      } catch (e) {
        // ignore
      }
      this.proc = null;
    }
    this.readyPromise = null;
  }
}

function activate(context) {
  output = vscode.window.createOutputChannel('AIL LSP');
  client = new LspClient(context, output);

  const provider = {
    async provideCompletionItems(document, position, token) {
      try {
        await client.syncDocument(document);
        if (token && token.isCancellationRequested) return [];
        const res = await client.request('textDocument/completion', {
          textDocument: { uri: document.uri.toString() },
          position: { line: position.line, character: position.character },
        });
        const raw = Array.isArray(res) ? res : (res && Array.isArray(res.items) ? res.items : []);
        return raw.map((it) => {
          // LSP 的 CompletionItemKind 从 1 开始，VS Code 从 0 开始
          const kind = typeof it.kind === 'number'
            ? Math.max(0, it.kind - 1)
            : vscode.CompletionItemKind.Text;
          const ci = new vscode.CompletionItem(it.label, kind);
          if (it.detail) ci.detail = it.detail;
          if (it.documentation) {
            ci.documentation = typeof it.documentation === 'string'
              ? it.documentation
              : (it.documentation.value || '');
          }
          ci.insertText = it.insertText || it.label;
          if (it.filterText) ci.filterText = it.filterText;
          if (it.sortText) ci.sortText = it.sortText;
          return ci;
        });
      } catch (e) {
        output.appendLine('[ail-lsp] completion error: ' + (e && e.stack || e));
        return [];
      }
    },
  };

  const selector = [
    { language: 'ail', scheme: 'file' },
    { language: 'ail', scheme: 'untitled' },
  ];
  context.subscriptions.push(
    vscode.languages.registerCompletionItemProvider(selector, provider, '.', ':', '&', '>', '@')
  );

  context.subscriptions.push(
    vscode.commands.registerCommand('ail.restartServer', () => {
      if (client) client.dispose();
      client = new LspClient(context, output);
      client.start().catch((e) => output.appendLine('[ail-lsp] restart failed: ' + (e && e.stack || e)));
      return 'AIL language server restarted';
    })
  );

  context.subscriptions.push(
    vscode.workspace.onDidOpenTextDocument((doc) => {
      if (doc.languageId !== 'ail') return;
      client.ready().then(() => client.ensureOpen(doc)).catch(() => {});
    })
  );
  context.subscriptions.push(
    vscode.workspace.onDidChangeTextDocument((e) => {
      if (e.document.languageId !== 'ail') return;
      client.ready().then(() => {
        if (!client.opened.has(e.document.uri.toString())) client.ensureOpen(e.document);
        else client.ensureOpen(e.document);
      }).catch(() => {});
    })
  );
  context.subscriptions.push(
    vscode.workspace.onDidCloseTextDocument((doc) => {
      if (doc.languageId !== 'ail') return;
      client.ready().then(() => client.closeDocument(doc)).catch(() => {});
    })
  );

  for (const doc of vscode.workspace.textDocuments) {
    if (doc.languageId === 'ail') {
      client.ready().then(() => client.ensureOpen(doc)).catch(() => {});
    }
  }
  client.start().catch((e) => output.appendLine('[ail-lsp] start failed: ' + (e && e.stack || e)));
  return client;
}

function deactivate() {
  if (client) {
    client.dispose();
    client = null;
  }
}

module.exports = { activate: activate, deactivate: deactivate };
