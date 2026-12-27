# AIL Completion LSP

只提供补全的最小 AIL 语言服务（Python 标准库实现，stdio + JSON-RPC）以及一个不依赖 npm 包的 VS Code 扩展。

## 功能

- 当前文件内的关键字、内置函数与常量、函数、变量、类、集合
- `.` 后的成员/方法补全：类、实例、`&类(...)`、集合成员、`var.get(&Class)` 变量（含 `with` 父类继承、内置 `run/get/id/with/new/init/forward`）
- `X: ` 后的集合成员/函数补全与 `int/float/string/list/train/bool/def/layer` 关键字
- `&` 后的类名与内置 `main`/`exit`/`try` 补全
- `train ` 后的 `layer` 补全
- `>` / `@` 后的函数/装饰器补全
- 普通上下文的用户符号、内置与关键字（按已输入前缀过滤）
- 优先使用项目内 `ailc` 前端 + 语义分析解析当前文件；解析失败或不在 AIL 工程内时退回轻量文本解析，仍能补全基本符号
- LSP `position.character` 按 UTF-16 code unit 处理（emoji 行内位置正确）

## 包扩展补全（package LSP）

核心 LSP 会按工程的 `config/packages.acfg` 查找包目录，读取各包 `package.acfg` 的 `lsp:` 字段（未写时默认查找同目录 `lsp.py`），把包自带的 Python 模块作为补全扩展加载。扩展入口是：

```python
def completions(text, line, character, context=None):
    # 返回 None，或 {"items": [...], "exclusive": True/False}
```

`exclusive=True` 时只用包扩展的补全项，`False` 时与核心补全合并。目前参考实现为 `package/tk/tk_lsp.py`（经 `package/tk/package.acfg` 的 `lsp:"tk_lsp.py"` 加载），为 tk 窗口 DSL 提供窗口块、段名、控件/图形类型、属性、颜色、信号 id、`tk.` 函数、块外链式 set、`group.id(1)` 组管理块和 `group(N).属性` 等补全。协议细节见 `包桥接设计规范.md`。

## 注释高亮与续行

AIL 使用 `//` 作为行注释。已更新本机 AIL Language 扩展的语法与语言配置（副本在 `lsp/ail-language/`）：

- `// ...` 到行尾会被识别为 `comment.line.double-slash.ail`，按主题渲染成注释（灰色/斜体）
- 在 `//` 注释行按回车，下一行自动续上 `// `，新行同样是注释（虚的）

## 在 VS Code 中使用

扩展已安装到本机用户扩展目录：

```
C:\Users\xu091\.vscode\extensions\ail.ail-completion-0.0.1
```

安装后请重载 VS Code 窗口：`Ctrl+Shift+P` → `Developer: Reload Window`（或重启 VS Code），打开任意 `.ail` 文件即可。

- 查看启动日志：输出面板（Output）选择 **AIL LSP**
- 如果 `python` 不在 PATH：设置里搜索 `ail.pythonPath`，填 Python 可执行文件完整路径
- 手动重载服务：命令面板运行 `AIL: Restart Completion Server`
- 扩展元数据在 `lsp/vscode-extension/package.json`；重新安装时把该目录的 `package.json`、`extension.js`、`ail_lsp.py` 复制到 `%USERPROFILE%\.vscode\extensions\ail.ail-completion-0.0.1\`（包 LSP 扩展从工程包目录读取，不需要写进扩展目录；修改 `lsp/ail_lsp.py` 后同步该副本并 Reload Window）

项目根目录需要包含 `ailc/` 与 `ail_errors.py`（用于 AST 级精确补全）；没有时使用文本兜底。

## 直接运行服务

```bat
python lsp\ail_lsp.py --stdio
```

它使用 LSP 标准 `Content-Length` 帧；也可以加 `--root <工程目录>` 让 `ailc` 可导入。

## 自测

```bat
python -m py_compile lsp\ail_lsp.py
python lsp\test_lsp.py
node --check lsp\vscode-extension\extension.js
node lsp\test_extension.js
```

`test_lsp.py` 直接通过 stdio 测协议与补全内容；`test_extension.js` 用假的 `vscode` 模块走通 `extension.js -> ail_lsp.py` 的完整补全链路（其中 `node` 启动子进程通过管道通信，在受限沙箱里需要允许子进程）。

## 文件

- `lsp/ail_lsp.py` — LSP 服务
- `lsp/vscode-extension/` — 扩展源码（`package.json`、`extension.js`、随扩展打包的 `ail_lsp.py` 副本）
- `lsp/test_lsp.py` — LSP 协议自测
- `lsp/test_extension.js` — VS Code 扩展链路自测（mock vscode）
- `lsp/README.md` — 本说明
