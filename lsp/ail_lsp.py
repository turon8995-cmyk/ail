#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AIL 最小 LSP 服务：只做补全（completion），stdio JSON-RPC。

用法：python ail_lsp.py --stdio

补全内容：
- 关键字、内置函数、当前文件里的函数/变量/类/集合
- `.` 后的成员/方法（集合和类/实例，继承的父类成员也会带上）
- `&` 后的类名和 main/exit/try
- `X: ` 后的集合成员、集合函数和类型关键字
- `train ` 后的 layer
- `>`/`@` 后的函数名

不依赖第三方库；如果能从工作区导入 ailc，就用 frontend/sema 解析当前文档，
解析失败（比如写到一半）时退回轻量文本扫描，尽量不打扰补全。
"""
import importlib.util
import json
import os
import re
import sys
import traceback
from urllib.parse import unquote, urlparse

KEYWORDS = [
    "def", "return", "print", "input", "len", "if", "else", "while", "for",
    "break", "import", "save", "int", "float", "string", "list", "train",
    "layer", "bool", "signal", "case", "callback", "and", "or", "not",
    "True", "False", "mode",
]

BUILTINS = [
    "len", "int", "float", "str", "bool", "abs", "round", "sum", "min",
    "max", "sorted", "list", "tuple", "dict", "set", "type", "ord", "chr",
    "repr", "hash", "hex", "oct", "input", "print",
]

# 内置方法/常用类操作；实例和类都给出，补全只是提示，不强行限制。
BUILTIN_METHODS = [
    ("run", "运行类/实例"),
    ("get", "获取实例（l.get(&类)）"),
    ("id", "指定实例 id"),
    ("with", "指定父类"),
    ("new", "新建实例/类定义"),
    ("init", "初始化实例"),
    ("forward", "前向计算"),
]

KIND_TEXT = 1
KIND_METHOD = 2
KIND_FUNCTION = 3
KIND_FIELD = 5
KIND_VARIABLE = 6
KIND_CLASS = 7
KIND_MODULE = 9
KIND_KEYWORD = 14

WORD_END_RE = re.compile(r"[A-Za-z_]\w*$")


def _strip_comments(text):
    """去掉 // 注释（保留字符串与换行）。"""
    out = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == '"':
                in_str = False
            i += 1
        elif c == '"':
            in_str = True
            out.append(c)
            i += 1
        elif c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            if j == -1:
                break
            out.append("\n")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _matching_brace(text, open_idx):
    depth = 0
    in_str = False
    i = open_idx
    n = len(text)
    while i < n:
        c = text[i]
        if in_str:
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parse_params(raw):
    raw = raw.strip()
    if not raw:
        return []
    # 参数可能有默认值/参数规格，补全只取名称部分
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"([A-Za-z_]\w*)", part)
        if m:
            out.append(m.group(1))
    return out


class Symbols:
    def __init__(self):
        self.functions = {}      # name -> [params]
        self.vars = {}           # name -> type/kind
        self.var_class = {}      # var -> class name
        self.classes = set()
        self.parents = {}        # class -> parent class
        self.members = {}        # class -> {name: kind}
        self.funcs = {}          # class -> {name: [params]}
        self.collections = {}    # name -> {"members": {name: kind}, "funcs": {name: [params]}}


def _coll(sym, name):
    return sym.collections.setdefault(name, {"members": {}, "funcs": {}})


def _add_member(sym, owner, name, kind):
    sym.members.setdefault(owner, {}).setdefault(name, kind or "any")


def _add_func(sym, owner, name, params):
    if owner is None:
        sym.functions.setdefault(name, list(params or []))
    else:
        sym.funcs.setdefault(owner, {}).setdefault(name, list(params or []))


def _collect_ast(text, sym):
    """用 ailc 的解析器收集符号；成功返回 True，失败返回 False。"""
    try:
        from ailc import ast as A
        from ailc.frontend import compile_source
        from ailc.sema import analyze

        program = compile_source(text)
        info = analyze(program)
    except Exception:
        return False

    def walk(stmts, owner=None):
        for s in stmts:
            if isinstance(s, A.Decl):
                if owner is None:
                    sym.vars.setdefault(s.name, s.kind)
                else:
                    _add_member(sym, owner, s.name, s.kind)
            elif isinstance(s, A.Assign):
                if owner is None:
                    sym.vars.setdefault(s.name, "变量")
                    if isinstance(s.value, A.AmpRef):
                        sym.var_class[s.name] = s.value.base
                else:
                    _add_member(sym, owner, s.name, "变量")
            elif isinstance(s, A.For):
                if owner is None:
                    sym.vars.setdefault(s.var, "int")
                walk(s.body, owner)
            elif isinstance(s, A.Def):
                _add_func(sym, owner, s.name, s.params)
                # def 内部也可以有嵌套 def/变量，扁平收集为当前 owner 的符号
                walk(s.body, owner)
            elif isinstance(s, A.ClassDef):
                _add_func(sym, s.cls, s.func.name, s.func.params)
                walk(s.func.body, s.cls)
            elif isinstance(s, A.ClassMember):
                _add_member(sym, s.cls, s.member, s.kind)
            elif isinstance(s, A.CollectionFunc):
                _coll(sym, s.collection)["funcs"].setdefault(s.func.name, list(s.func.params))
            elif isinstance(s, A.CollectionMember):
                _coll(sym, s.collection)["members"].setdefault(s.member, s.kind)
            elif isinstance(s, A.AmpStmt):
                if s.block is not None:
                    if s.base not in ("main", "exit", "try"):
                        sym.classes.add(s.base)
                        walk(s.block, s.base)
                    else:
                        walk(s.block, None)
                elif s.base not in ("main", "exit", "try"):
                    sym.classes.add(s.base)
                if s.collection:
                    _coll(sym, s.collection)
                # .with(Parent)
                for mname, margs in (s.methods or []):
                    if mname == "with" and margs:
                        arg = margs[0]
                        pname = None
                        if isinstance(arg, A.Name):
                            pname = arg.name.split(".")[-1]
                        elif isinstance(arg, A.Call):
                            pname = arg.name.split(".")[-1]
                        elif isinstance(arg, A.AmpRef):
                            pname = arg.base
                        if pname:
                            sym.parents[s.base] = pname
            elif isinstance(s, A.If):
                walk(s.then, owner)
                walk(s.otherwise or [], owner)
            elif isinstance(s, A.While):
                walk(s.body, owner)
            elif isinstance(s, A.Case):
                walk(s.body, owner)
            elif isinstance(s, A.BoolDecl):
                if owner is None:
                    sym.vars.setdefault(s.name, "bool")
                else:
                    _add_member(sym, owner, s.name, "bool")
            elif isinstance(s, A.ExprStmt):
                e = s.expr
                if isinstance(e, A.Call) and e.name.endswith(".get") and e.args:
                    a0 = e.args[0]
                    if isinstance(a0, A.AmpRef):
                        head = e.name[:-4].strip()
                        if head and "." not in head and owner is None:
                            sym.var_class[head] = a0.base

    walk(program.stmts)

    for fi in info.functions.values():
        if fi.collection:
            _coll(sym, fi.collection)["funcs"].setdefault(fi.node.name, list(fi.node.params))
        elif fi.owner:
            _add_func(sym, fi.owner, fi.node.name, fi.node.params)
        else:
            _add_func(sym, None, fi.node.name, fi.node.params)
    return True


def _collect_regex(text, sym):
    """文本兜底：即使代码写了一半，也能给出大致符号。"""
    clean = _strip_comments(text)

    # 集合成员/函数
    for m in re.finditer(
        r"(?m)^\s*([A-Za-z_]\w*)\s*:\s*(int|float|string|list|train|bool)\s+([A-Za-z_]\w*)",
        clean,
    ):
        _coll(sym, m.group(1))["members"].setdefault(m.group(3), m.group(2))
    for m in re.finditer(
        r"(?m)^\s*([A-Za-z_]\w*)\s*:\s*def\s+([A-Za-z_]\w*)\s*\(([^)]*)\)", clean
    ):
        _coll(sym, m.group(1))["funcs"].setdefault(m.group(2), _parse_params(m.group(3)))
    for m in re.finditer(
        r"(?m)^\s*([A-Za-z_]\w*)\s*:\s*([A-Za-z_]\w*)\s*\(([^)]*)\)", clean
    ):
        _coll(sym, m.group(1))["funcs"].setdefault(m.group(2), _parse_params(m.group(3)))

    # 类/实例块：&xxx... { ... }
    for m in re.finditer(r"&\s*([A-Za-z_]\w*)", clean):
        base = m.group(1)
        if base in ("main", "exit", "try"):
            continue
        sym.classes.add(base)
        # 父类：&xxx.with(Parent)
        wm = re.match(
            r"\s*(?:\.\s*with\s*\(\s*&?\s*([A-Za-z_]\w*)\s*\))?", clean[m.end():m.end() + 120]
        )
        if wm:
            # 只处理紧邻的 .with(Parent) 形态；更复杂的方法链忽略
            tail = clean[m.end():m.end() + 160]
            pm = re.search(r"\.\s*with\s*\(\s*&?\s*([A-Za-z_]\w*)", tail)
            if pm:
                sym.parents.setdefault(base, pm.group(1))
        brace = clean.find("{", m.end())
        if brace == -1:
            continue
        # 防止把后面别的块的 { 错配过来：中间不应出现其他语句行
        between = clean[m.end():brace]
        if "\n" in between and len(between.strip()) > 0:
            continue
        end = _matching_brace(clean, brace)
        if end == -1:
            continue
        block = clean[brace + 1:end]
        for fm in re.finditer(r"\bdef\s+([A-Za-z_]\w*)\s*\(([^)]*)\)", block):
            _add_func(sym, base, fm.group(1), _parse_params(fm.group(2)))
        for dm in re.finditer(
            r"(?m)^\s*(int|float|string|list|train|bool)\s+([A-Za-z_]\w*)", block
        ):
            _add_member(sym, base, dm.group(2), dm.group(1))

    # 顶层变量 / 变量指向的类
    depth = 0
    for line in clean.splitlines():
        stripped = line.strip()
        if depth == 0:
            dm = re.match(r"(int|float|string|list|train|bool)\s+([A-Za-z_]\w*)", stripped)
            if dm:
                sym.vars.setdefault(dm.group(2), dm.group(1))
            am = re.match(r"([A-Za-z_]\w*)\s*=\s*&\s*([A-Za-z_]\w*)", stripped)
            if am:
                sym.vars.setdefault(am.group(1), "变量")
                sym.var_class.setdefault(am.group(1), am.group(2))
            gm = re.search(r"([A-Za-z_]\w*)\s*\.\s*get\s*\(\s*&\s*([A-Za-z_]\w*)", stripped)
            if gm:
                sym.vars.setdefault(gm.group(1), "变量")
                sym.var_class.setdefault(gm.group(1), gm.group(2))
        # 简单大括号深度（字符串内不算）
        in_str = False
        for c in line:
            if c == '"':
                in_str = not in_str
            elif not in_str:
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth = max(0, depth - 1)


def collect_symbols(text):
    sym = Symbols()
    parsed = _collect_ast(text, sym)
    # 无论 AST 成败都跑一遍文本兜底，补上写了一半/解析器失败的符号
    try:
        _collect_regex(text, sym)
    except Exception:
        pass
    return sym


def _class_members(sym, cls, seen=None):
    seen = seen or set()
    if cls in seen:
        return {}, {}
    seen.add(cls)
    members = dict(sym.members.get(cls, {}))
    funcs = dict(sym.funcs.get(cls, {}))
    parent = sym.parents.get(cls)
    if parent:
        pm, pf = _class_members(sym, parent, seen)
        for k, v in pm.items():
            members.setdefault(k, v)
        for k, v in pf.items():
            funcs.setdefault(k, v)
    return members, funcs


def _trailing_receiver(s):
    s = s.rstrip()
    pat = re.compile(
        r"(&\s*[A-Za-z_]\w*(?:\s*\([^()]*\))?(?:\s*\.\s*[A-Za-z_]\w*(?:\s*\([^()]*\))?)*"
        r"|[A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*(?:\s*\([^()]*\))?)*)$"
    )
    m = pat.search(s)
    return m.group(1) if m else s


class Collector:
    def __init__(self, prefix):
        self.prefix = prefix
        self.items = {}
        self.order = 0

    def _keep(self, label):
        return not self.prefix or label.lower().startswith(self.prefix.lower())

    def add(self, label, kind, detail=None, insert=None):
        if not label or not self._keep(label):
            return
        key = label.lower()
        if key in self.items:
            return
        item = {
            "label": label,
            "kind": kind,
            "sortText": "%03d" % self.order,
        }
        if detail:
            item["detail"] = detail
        if insert is not None:
            item["insertText"] = insert
            item["filterText"] = label
        else:
            item["insertText"] = label
        self.items[key] = item
        self.order += 1

    def result(self):
        return {"isIncomplete": False, "items": list(self.items.values())}


def _params_str(params):
    return ", ".join(params or [])


def _member_items(sym, receiver, prefix):
    col = Collector(prefix)
    r = receiver.strip().rstrip(".")
    # 去掉尾部复杂的调用链，只取最外层对象
    r = r.strip()
    if not r:
        return col.result()

    target_kind = None
    name = None
    if r.startswith("&"):
        m = re.match(r"&\s*([A-Za-z_]\w*)", r)
        if m:
            target_kind = "class"
            name = m.group(1)
    elif r in sym.collections:
        target_kind = "collection"
        name = r
    elif r in sym.var_class:
        target_kind = "class"
        name = sym.var_class[r]
    elif r in sym.classes:
        target_kind = "class"
        name = r
    elif "." in r:
        # X.member 形式：先看 X 是不是集合，补全集合成员/函数
        head = r.split(".", 1)[0].strip()
        if head in sym.collections:
            target_kind = "collection"
            name = head
    elif r in sym.vars:
        # 变量本身没记录类型，但如果它是类名同名的变量就按类处理
        if r in sym.classes:
            target_kind = "class"
            name = r

    if target_kind == "collection":
        c = sym.collections.get(name, {})
        for mname, mkind in sorted(c.get("members", {}).items()):
            col.add(mname, KIND_FIELD, "集合成员 %s" % mkind)
        for fname, params in sorted(c.get("funcs", {}).items()):
            col.add(fname, KIND_METHOD, "集合函数 %s(%s)" % (fname, _params_str(params)),
                    insert=fname + "()")
        return col.result()

    if target_kind == "class" and name:
        members, funcs = _class_members(sym, name)
        for mname, mkind in sorted(members.items()):
            col.add(mname, KIND_FIELD, "成员 %s" % mkind)
        for fname, params in sorted(funcs.items()):
            col.add(fname, KIND_METHOD, "方法 %s(%s)" % (fname, _params_str(params)),
                    insert=fname + "()")
        for bname, bdetail in BUILTIN_METHODS:
            col.add(bname, KIND_METHOD, bdetail, insert=bname + "()")
        return col.result()
    return col.result()


_PACKAGE_LSP_CACHE = {}


def _strip_quotes(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _acfg_line(raw):
    """去掉注释（不碰引号里的 //）并返回去首尾空白的行。"""
    out = []
    in_str = None
    i = 0
    n = len(raw)
    while i < n:
        c = raw[i]
        if in_str:
            out.append(c)
            if c == in_str:
                in_str = None
            i += 1
            continue
        if c in "\"'":
            in_str = c
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and raw[i + 1] == "/":
            break
        out.append(c)
        i += 1
    return "".join(out).strip()


def _read_package_index(root):
    """读 config/packages.acfg，返回 name 段的 .ail 路径列表和 path 根目录列表。"""
    names = []
    paths = []
    index = os.path.join(root, "config", "packages.acfg")
    if not os.path.isfile(index):
        return names, paths
    section = None
    try:
        with open(index, "r", encoding="utf-8-sig") as f:
            for raw in f:
                s = _acfg_line(raw)
                if not s:
                    continue
                if s.endswith(":") and ":" not in s[:-1]:
                    section = s[:-1].strip()
                    continue
                if ":" not in s:
                    continue
                k, v = s.split(":", 1)
                k = _strip_quotes(k)
                v = _strip_quotes(v)
                if section == "name" and k:
                    names.append(k)
                elif section == "path" and k:
                    paths.append(k)
    except OSError:
        pass
    return names, paths


def _package_acfg_lsp(directory):
    """读包目录 package.acfg 的顶层 lsp: 字段；没写时尝试 lsp.py。"""
    rel = None
    acfg = os.path.join(directory, "package.acfg")
    if os.path.isfile(acfg):
        section = None
        try:
            with open(acfg, "r", encoding="utf-8-sig") as f:
                for raw in f:
                    s = _acfg_line(raw)
                    if not s:
                        continue
                    if s.endswith(":") and ":" not in s[:-1]:
                        section = s[:-1].strip()
                        continue
                    if section is not None or ":" not in s:
                        continue
                    k, v = s.split(":", 1)
                    if k.strip() == "lsp":
                        rel = _strip_quotes(v)
                        break
        except OSError:
            rel = None
    if rel:
        if os.path.isabs(rel):
            return rel if os.path.isfile(rel) else None
        cand = os.path.join(directory, rel)
        return cand if os.path.isfile(cand) else None
    cand = os.path.join(directory, "lsp.py")
    return cand if os.path.isfile(cand) else None


def _package_lsp_dirs(root):
    names, paths = _read_package_index(root)
    dirs = []
    for rel in names:
        p = rel if os.path.isabs(rel) else os.path.join(root, rel)
        if os.path.isfile(p):
            dirs.append(os.path.dirname(p))
        elif os.path.isdir(p):
            dirs.append(p)
    base_dirs = paths or ["package", "packages"]
    for base in base_dirs:
        b = base if os.path.isabs(base) else os.path.join(root, base)
        if not os.path.isdir(b):
            continue
        try:
            entries = sorted(os.listdir(b))
        except OSError:
            continue
        for name in entries:
            d = os.path.join(b, name)
            if os.path.isdir(d) and os.path.isfile(os.path.join(d, "package.acfg")):
                dirs.append(d)
    seen = set()
    out = []
    for d in dirs:
        key = os.path.normcase(os.path.abspath(d))
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def _load_package_lsp(path):
    key = os.path.normcase(os.path.abspath(path))
    if key in _PACKAGE_LSP_CACHE:
        return _PACKAGE_LSP_CACHE[key]
    mod = None
    try:
        mod_name = "_ail_pkg_lsp_%s_%d" % (re.sub(r"\W+", "_", os.path.splitext(os.path.basename(path))[0]), len(_PACKAGE_LSP_CACHE))
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        mod = None
    _PACKAGE_LSP_CACHE[key] = mod
    return mod


def _package_lsps(root):
    if not root or not os.path.isdir(root):
        return []
    mods = []
    for d in _package_lsp_dirs(root):
        path = _package_acfg_lsp(d)
        if not path:
            continue
        mod = _load_package_lsp(path)
        if mod is not None and callable(getattr(mod, "completions", None)):
            mods.append(mod)
    return mods


def _package_completions(root, text, line, character, context):
    items = []
    exclusive = False
    for mod in _package_lsps(root):
        fn = getattr(mod, "completions")
        try:
            res = fn(text, line, character, context)
        except TypeError:
            try:
                res = fn(text, line, character)
            except Exception:
                traceback.print_exc(file=sys.stderr)
                continue
        except Exception:
            traceback.print_exc(file=sys.stderr)
            continue
        if not res:
            continue
        if isinstance(res, dict):
            if res.get("exclusive"):
                exclusive = True
            for it in res.get("items") or []:
                if isinstance(it, dict) and it.get("label") is not None:
                    items.append(it)
        elif isinstance(res, list):
            for it in res:
                if isinstance(it, dict) and it.get("label") is not None:
                    items.append(it)
    seen = set()
    deduped = []
    for it in items:
        key = str(it.get("label", "")).lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(it)
    return deduped, exclusive


def _merge_pkg(result, pkg_items):
    if not pkg_items:
        return result
    items = list(pkg_items)
    seen = set(str(it.get("label", "")).lower() for it in items)
    for it in result.get("items") or []:
        key = str(it.get("label", "")).lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(it)
    return {"isIncomplete": False, "items": items}


def build_completions(text, line, character, root=None):
    """根据文档文本与 LSP 位置（UTF-16 列）返回补全结果。"""
    lines = text.split("\n")
    line = max(0, min(line, len(lines) - 1))
    line_text = lines[line]
    # LSP 的 character 是 UTF-16 code unit；转成 Python 字符下标
    raw = line_text.encode("utf-16-le")
    before_line = raw[:2 * max(0, character)].decode("utf-16-le", errors="ignore")
    before_line = before_line[:len(line_text)]

    m = WORD_END_RE.search(before_line)
    prefix = m.group(0) if m else ""
    before_word = before_line[:m.start()] if m else before_line
    sym = collect_symbols(text)

    # 包扩展 LSP（如 tk）：根目录默认取当前目录，查找 package.acfg 的 lsp: 字段。
    if root is None:
        cwd = os.getcwd()
        if os.path.isdir(os.path.join(cwd, "package")) or os.path.isfile(os.path.join(cwd, "config", "packages.acfg")):
            root = cwd
    taken = set(sym.collections) | set(sym.classes) | set(sym.var_class) | set(sym.vars)
    pkg_context = {
        "prefix": prefix,
        "before_line": before_line,
        "before_word": before_word,
        "taken_names": taken,
    }
    pkg_items, pkg_exclusive = _package_completions(root, text, line, character, pkg_context)
    if pkg_exclusive:
        return {"isIncomplete": False, "items": pkg_items}

    # 1) `.` 成员补全
    bw_stripped = before_word.rstrip()
    if bw_stripped.endswith("."):
        receiver = _trailing_receiver(bw_stripped[:-1])
        return _merge_pkg(_member_items(sym, receiver, prefix), pkg_items)

    # 2) `X: ` 集合上下文
    mcoll = re.search(r"([A-Za-z_]\w*)\s*:\s*$", before_word)
    if mcoll:
        cname = mcoll.group(1)
        col = Collector(prefix)
        for kw in ("int", "float", "string", "list", "train", "bool", "def", "layer"):
            col.add(kw, KIND_KEYWORD, "类型/声明关键字")
        c = sym.collections.get(cname, {})
        for mname, mkind in sorted(c.get("members", {}).items()):
            col.add(mname, KIND_FIELD, "集合成员 %s" % mkind)
        for fname, params in sorted(c.get("funcs", {}).items()):
            col.add(fname, KIND_METHOD, "集合函数 %s(%s)" % (fname, _params_str(params)),
                    insert=fname + "()")
        return _merge_pkg(col.result(), pkg_items)

    # 3) `&` 类/内置类上下文
    if bw_stripped.endswith("&"):
        col = Collector(prefix)
        for name in sorted(sym.classes):
            col.add(name, KIND_CLASS, "类/实例")
        for name in ("main", "exit", "try"):
            col.add(name, KIND_KEYWORD, "内置类 &" + name)
        return _merge_pkg(col.result(), pkg_items)

    # 4) `train ` / `train layer` 上下文
    if re.search(r"\btrain\s+$", before_word):
        col = Collector(prefix)
        col.add("layer", KIND_KEYWORD, "train layer x{1,4,6,1}")
        return _merge_pkg(col.result(), pkg_items)

    # 5) 装饰器 `>` / `@` 后给函数名
    if bw_stripped.endswith(">") or bw_stripped.endswith("@"):
        col = Collector(prefix)
        for fname, params in sorted(sym.functions.items()):
            col.add(fname, KIND_FUNCTION, "函数 %s(%s)" % (fname, _params_str(params)),
                    insert=fname + "()")
        return _merge_pkg(col.result(), pkg_items)

    # 6) 普通上下文：用户符号优先，再内置/关键字
    col = Collector(prefix)
    for fname, params in sorted(sym.functions.items()):
        col.add(fname, KIND_FUNCTION, "函数 %s(%s)" % (fname, _params_str(params)),
                insert=fname + "()")
    for vname, vkind in sorted(sym.vars.items()):
        col.add(vname, KIND_VARIABLE, "变量 %s" % vkind)
    for cname in sorted(sym.classes):
        col.add(cname, KIND_CLASS, "类/实例")
    for cname in sorted(sym.collections):
        col.add(cname, KIND_MODULE, "集合")
    for bname in BUILTINS:
        col.add(bname, KIND_FUNCTION, "内置函数")
    for kname in KEYWORDS:
        col.add(kname, KIND_KEYWORD, "关键字")
    return _merge_pkg(col.result(), pkg_items)


def uri_to_path(uri):
    try:
        p = urlparse(uri)
        if p.scheme != "file":
            return None
        path = unquote(p.path)
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", path):
            path = path[1:]
        return path
    except Exception:
        return None


class Server:
    def __init__(self):
        self.docs = {}
        self.root = None

    def _send(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        sys.stdout.buffer.write(b"Content-Length: " + str(len(data)).encode("ascii") + b"\r\n\r\n")
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

    def _respond(self, msg_id, result=None, error=None):
        msg = {"jsonrpc": "2.0", "id": msg_id}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self._send(msg)

    def _read_message(self):
        headers = {}
        while True:
            line = sys.stdin.buffer.readline()
            if not line:
                return None
            if line in (b"\r\n", b"\n"):
                break
            try:
                text = line.decode("ascii", "replace")
            except Exception:
                continue
            if ":" in text:
                k, v = text.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        length = headers.get("content-length")
        if not length:
            return None
        try:
            length = int(length)
        except ValueError:
            return None
        body = sys.stdin.buffer.read(length)
        if not body:
            return None
        try:
            return json.loads(body.decode("utf-8"))
        except Exception:
            return None

    def _add_root(self, params):
        root = None
        if isinstance(params, dict):
            ws = params.get("workspaceFolders") or []
            if ws and isinstance(ws, list) and isinstance(ws[0], dict):
                root = ws[0].get("uri")
            if not root:
                root = params.get("rootUri") or params.get("rootPath")
        if root and root.startswith("file:"):
            root = uri_to_path(root)
        if root and os.path.isdir(root):
            self.root = root
            if root not in sys.path:
                sys.path.insert(0, root)

    def _discover_root(self, path):
        """没打开文件夹时，从 .ail 文件所在目录向上找 AIL 工程根（含 ailc 与 ail_errors.py）。"""
        if self.root or not path:
            return
        d = os.path.dirname(os.path.abspath(path))
        for _ in range(8):
            if os.path.isdir(os.path.join(d, "ailc")) and os.path.isfile(os.path.join(d, "ail_errors.py")):
                self.root = d
                if d not in sys.path:
                    sys.path.insert(0, d)
                return
            parent = os.path.dirname(d)
            if parent == d:
                return
            d = parent

    def _text_for(self, uri):
        text = self.docs.get(uri)
        if text is not None:
            return text
        path = uri_to_path(uri)
        if path:
            self._discover_root(path)
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return f.read()
            except Exception:
                return None
        return None

    def handle(self, msg):
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}
        if method == "initialize":
            self._add_root(params)
            self._respond(msg_id, {
                "capabilities": {
                    "textDocumentSync": {"openClose": True, "change": 1},
                    "completionProvider": {
                        "triggerCharacters": [".", ":", "&", ">", "@"],
                        "resolveProvider": False,
                    },
                },
                "serverInfo": {"name": "ail-lsp", "version": "0.0.1"},
            })
            return True
        if method == "initialized":
            return True
        if method == "shutdown":
            self._respond(msg_id, None)
            return True
        if method == "exit":
            return False
        if method == "textDocument/didOpen":
            td = params.get("textDocument") or {}
            uri = td.get("uri")
            if uri is not None:
                self.docs[uri] = td.get("text", "")
                path = uri_to_path(uri)
                if path:
                    self._discover_root(path)
            return True
        if method == "textDocument/didChange":
            td = params.get("textDocument") or {}
            uri = td.get("uri")
            changes = params.get("contentChanges") or []
            if uri is not None and changes:
                self.docs[uri] = changes[-1].get("text", "")
            return True
        if method == "textDocument/didClose":
            td = params.get("textDocument") or {}
            uri = td.get("uri")
            self.docs.pop(uri, None)
            return True
        if method == "textDocument/completion":
            if msg_id is None:
                return True
            try:
                td = params.get("textDocument") or {}
                pos = params.get("position") or {}
                text = self._text_for(td.get("uri", ""))
                if text is None:
                    result = {"isIncomplete": False, "items": []}
                else:
                    path = uri_to_path(td.get("uri", ""))
                    if path:
                        self._discover_root(path)
                    result = build_completions(text, int(pos.get("line", 0)),
                                               int(pos.get("character", 0)), root=self.root)
                self._respond(msg_id, result)
            except Exception:
                traceback.print_exc(file=sys.stderr)
                self._respond(msg_id, {"isIncomplete": False, "items": []})
            return True
        if msg_id is not None:
            self._respond(msg_id, error={"code": -32601, "message": "method not found: %s" % method})
        return True

    def run(self):
        while True:
            msg = self._read_message()
            if msg is None:
                break
            try:
                if not self.handle(msg):
                    break
            except Exception:
                traceback.print_exc(file=sys.stderr)
                if msg.get("id") is not None:
                    try:
                        self._respond(msg.get("id"), error={"code": -32603, "message": "internal error"})
                    except Exception:
                        pass


def main():
    # 允许文件路径作为参数（方便调试）：python ail_lsp.py --stdio
    for arg in sys.argv[1:]:
        if arg.startswith("--root="):
            root = arg.split("=", 1)[1]
            if os.path.isdir(root) and root not in sys.path:
                sys.path.insert(0, root)
    Server().run()


if __name__ == "__main__":
    main()
