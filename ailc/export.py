"""导出：把 AIL import 进来的源文件按相对路径复制到导出目录，并去掉注释。

规则：
- `.py`：只去 `#` 注释（字符串与 docstring 原样保留，源码位置行号基本不变）；
- `.ail`：去 `//` 注释（字符串里的 // 不动）；
- 递归：被导入的 `.py` 自己 import 的本地模块（位于项目根目录下）也一起复制并去注释；
  标准库 / 第三方库（numpy 等）不复制；
- 原项目里的源文件不会被修改，只改导出目录里的那一份。
"""
import ast
import io
import os
import tokenize


# ---------------- 去注释 ----------------
def strip_py_comments(source):
    """去掉 Python 源码里的 # 注释，保留字符串、docstring 与换行。"""
    try:
        comments = {}
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                row, start_col = tok.start
                comments.setdefault(row, []).append((start_col, tok.end[1]))
        if not comments:
            return source
        lines = source.splitlines(keepends=True)
        for row, spans in comments.items():
            if row - 1 >= len(lines):
                continue
            line = lines[row - 1]
            for start_col, end_col in sorted(spans, reverse=True):
                line = line[:start_col] + line[end_col:]
            if line.endswith("\r\n"):
                body, newline = line[:-2], "\r\n"
            elif line.endswith("\n"):
                body, newline = line[:-1], "\n"
            elif line.endswith("\r"):
                body, newline = line[:-1], "\r"
            else:
                body, newline = line, ""
            lines[row - 1] = body.rstrip(" \t") + newline
        return "".join(lines)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return _strip_hash_fallback(source)


def _strip_hash_fallback(source):
    out = []
    i, n = 0, len(source)
    while i < n:
        c = source[i]
        if c == "#":
            while i < n and source[i] not in "\r\n":
                i += 1
            continue
        if c in "\"'":
            quote = c
            if source[i:i + 3] == quote * 3:
                end = source.find(quote * 3, i + 3)
                end = n - 3 if end == -1 else end
                out.append(source[i:end + 3])
                i = end + 3
                continue
            j = i + 1
            while j < n and source[j] != quote and source[j] not in "\r\n":
                if source[j] == "\\":
                    j += 1
                j += 1
            out.append(source[i:min(j + 1, n)])
            i = min(j + 1, n)
            continue
        out.append(c)
        i += 1
    return "".join(out)


def strip_ail_comments(source):
    """去掉 AIL 源码里的 // 注释；双引号字符串里的 // 原样保留。"""
    out = []
    i, n = 0, len(source)
    in_string = False
    while i < n:
        c = source[i]
        if in_string:
            out.append(c)
            if c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and source[i + 1] == "/":
            while i < n and source[i] not in "\r\n":
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


# ---------------- 本地模块解析 ----------------
def _is_under(path, root):
    try:
        return (os.path.commonpath([os.path.abspath(path),
                                    os.path.abspath(root)])
                == os.path.abspath(root))
    except ValueError:
        return False


def _resolve_module(module, level, source_file, root):
    """返回项目根目录下的模块文件（.py 或包 __init__.py）；找不到返回 None。"""
    if not module and level == 0:
        return None
    parts = module.split(".") if module else []
    if level >= 1:
        base = os.path.dirname(os.path.abspath(source_file))
        for _ in range(level - 1):
            base = os.path.dirname(base)
        bases = [base]
    else:
        bases = [root, os.path.dirname(os.path.abspath(source_file))]
    for base in bases:
        target = os.path.join(base, *parts) if parts else base
        candidates = []
        if parts:
            candidates.append(target + ".py")
        candidates.append(os.path.join(target, "__init__.py"))
        for cand in candidates:
            if os.path.isfile(cand) and _is_under(cand, root):
                return os.path.abspath(cand)
    return None


def _py_imported_files(path, root):
    """解析一个 .py 里 import 的本地模块文件（不递归，调用方负责）。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            source = f.read()
        tree = ast.parse(source, filename=path)
    except (OSError, SyntaxError, ValueError):
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                dep = _resolve_module(alias.name, 0, path, root)
                if dep:
                    found.append(dep)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            level = node.level
            if mod:
                dep = _resolve_module(mod, level, path, root)
                if dep:
                    found.append(dep)
            for alias in node.names:
                if alias.name == "*":
                    continue
                full = (mod + "." + alias.name) if mod else alias.name
                dep = _resolve_module(full, level, path, root)
                if dep:
                    found.append(dep)
    return found


def _collect_local_py(py_paths, root):
    queue = list(py_paths)
    seen = set()
    ordered = []
    while queue:
        path = queue.pop(0)
        if path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        ordered.append(path)
        if not path.endswith(".py"):
            continue
        for dep in _py_imported_files(path, root):
            if dep not in seen:
                queue.append(dep)
    return ordered


def _rel_dest(path, root):
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return os.path.basename(path)
    if rel.startswith(".."):
        return os.path.basename(path)
    return rel.replace(os.sep, "/")


def _protected(rel):
    base = os.path.basename(rel)
    return (rel in ("app.py", "ailrt.py", "run.bat")
            or base.startswith("ailmod_"))


def _write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def export_sources(project, out_dir, root=None):
    """把 project 导入的 .py/.ail 源文件复制到 out_dir（保持相对路径并去注释）。

    返回 [(相对路径, "py"/"ail"), ...]。原文件不动。
    """
    root = os.path.abspath(root or getattr(project, "root", None) or os.getcwd())
    py_roots = list(getattr(project, "py_imports", []) or [])
    ail_paths = list(getattr(project, "ail_imports", []) or [])

    exported = []
    for path in _collect_local_py(py_roots, root):
        rel = _rel_dest(path, root)
        if _protected(rel):
            continue
        try:
            with open(path, encoding="utf-8-sig") as f:
                source = f.read()
        except OSError:
            continue
        dest = os.path.join(out_dir, *rel.split("/"))
        _write_text(dest, strip_py_comments(source))
        exported.append((rel, "py"))

    for path in ail_paths:
        rel = _rel_dest(path, root)
        if _protected(rel):
            continue
        try:
            with open(path, encoding="utf-8-sig") as f:
                source = f.read()
        except OSError:
            continue
        dest = os.path.join(out_dir, *rel.split("/"))
        _write_text(dest, strip_ail_comments(source))
        exported.append((rel, "ail"))

    return exported
