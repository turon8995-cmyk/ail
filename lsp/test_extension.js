'use strict';

// 用假的 vscode 模块测试 extension.js 的完整补全链路（不需要打开 VS Code）。
const Module = require('module');
const path = require('path');
const fs = require('fs');

const root = path.resolve(__dirname, '..');
const logs = [];
let provider = null;

class Disposable {
  constructor(fn) { this._fn = fn; }
  dispose() { if (this._fn) this._fn(); }
}
class CompletionItem {
  constructor(label, kind) {
    this.label = label;
    this.kind = kind;
  }
}

const fakeVscode = {
  CompletionItem,
  CompletionItemKind: {
    Text: 0, Method: 1, Function: 2, Constructor: 3, Field: 4, Variable: 5,
    Class: 6, Interface: 7, Module: 8, Property: 9, Unit: 10, Value: 11,
    Enum: 12, Keyword: 13, Snippet: 14, Color: 15, File: 16, Reference: 17,
    Folder: 18, EnumMember: 19, Constant: 20, Struct: 21, Event: 22,
    Operator: 23, TypeParameter: 24,
  },
  window: {
    createOutputChannel: (name) => ({
      name,
      appendLine: (s) => { logs.push(String(s)); },
      append: (s) => { logs.push(String(s)); },
      show: () => {},
      dispose: () => {},
    }),
  },
  languages: {
    registerCompletionItemProvider: (selector, p, ...triggers) => {
      provider = p;
      fakeVscode._triggers = triggers;
      return new Disposable();
    },
  },
  commands: {
    registerCommand: () => new Disposable(),
  },
  workspace: {
    workspaceFolders: [{
      name: 'ail',
      uri: {
        fsPath: root,
        toString: () => 'file:///' + root.replace(/\\/g, '/'),
      },
    }],
    textDocuments: [],
    getConfiguration: () => ({ get: (key, def) => def }),
    onDidOpenTextDocument: () => new Disposable(),
    onDidChangeTextDocument: () => new Disposable(),
    onDidCloseTextDocument: () => new Disposable(),
  },
};

const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'vscode') return fakeVscode;
  return origLoad.call(this, request, parent, isMain);
};

function makeDoc(text, name) {
  const fsPath = path.join(root, name || 'lsp_ext_test.ail');
  return {
    languageId: 'ail',
    version: 1,
    uri: { fsPath, toString: () => 'file:///' + fsPath.replace(/\\/g, '/') },
    getText: () => text,
  };
}

function positionOf(text, needle, column) {
  const lines = text.split('\n');
  const line = lines.indexOf(needle);
  if (line < 0) throw new Error('line not found: ' + needle);
  return { line, character: column === undefined ? lines[line].length : column };
}

(async () => {
  const ext = require(path.join(__dirname, 'vscode-extension', 'extension.js'));
  const ctx = {
    extensionPath: path.join(__dirname, 'vscode-extension'),
    subscriptions: [],
  };
  ext.activate(ctx);
  if (!provider) throw new Error('extension did not register a completion provider');

  const source = [
    'X: int a 1',
    'X: def f(n) { return n }',
    '&test_2 {',
    '    int tes 9',
    '    def twice() { return 1 }',
    '}',
    'l.get(&test_2)',
    'print(X.',
    'print(l.',
    'print(l.tw',
  ].join('\n');
  const doc = makeDoc(source);
  const token = { isCancellationRequested: false };

  const xPos = positionOf(source, 'print(X.');
  const itemsX = await provider.provideCompletionItems(doc, xPos, token, {});
  const labelsX = itemsX.map((i) => i.label).sort();
  console.log('X. ->', labelsX.join(','));
  if (!labelsX.includes('a') || !labelsX.includes('f')) {
    throw new Error('X completion missing a/f: ' + labelsX.join(','));
  }

  const lPos = positionOf(source, 'print(l.');
  const itemsL = await provider.provideCompletionItems(doc, lPos, token, {});
  const labelsL = itemsL.map((i) => i.label).sort();
  console.log('l. ->', labelsL.join(','));
  if (!labelsL.includes('twice') || !labelsL.includes('tes') || !labelsL.includes('run')) {
    throw new Error('l completion missing twice/tes/run: ' + labelsL.join(','));
  }

  const lTwPos = positionOf(source, 'print(l.tw', 'print(l.tw'.indexOf('tw') + 2);
  const itemsLTw = await provider.provideCompletionItems(doc, lTwPos, token, {});
  const labelsLTw = itemsLTw.map((i) => i.label).sort();
  console.log('l.tw ->', labelsLTw.join(','));
  if (labelsLTw.join(',') !== 'twice') {
    throw new Error('l.tw should filter to twice only: ' + labelsLTw.join(','));
  }

  // 检查 insertText / filterText 以及 LSP→VS Code 的 kind 映射（Function 3→2）
  const fnItem = itemsX.find((i) => i.label === 'f');
  if (!fnItem || fnItem.insertText !== 'f()' || fnItem.filterText !== 'f') {
    throw new Error('function item mapping wrong: ' + JSON.stringify(fnItem));
  }
  if (fnItem.kind !== fakeVscode.CompletionItemKind.Method) {
    // X: def f 注册为集合函数/方法（LSP kind=2 → VS Code Method=1）
    throw new Error('kind mapping wrong: ' + fnItem.kind);
  }

  ext.deactivate();
  console.log('OK: extension.js -> ail_lsp.py completion chain passed');
  setTimeout(() => process.exit(0), 100);
})().catch((e) => {
  console.error('FAIL:', e && e.stack || e);
  if (logs.length) console.error('--- server log ---\n' + logs.join(''));
  try { require(path.join(__dirname, 'vscode-extension', 'extension.js')).deactivate(); } catch (_) {}
  process.exit(1);
});
