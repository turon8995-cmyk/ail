"""包（package）运行时支持：config/packages.acfg 索引、#package/need 头、
包实例状态、need 参数、片段与调用上下文。"""
import os
import re

from ail_errors import err, install_dir
import ail_core as core

_PKG_COUNTER = [0]


def reset():
    _PKG_COUNTER[0] = 0
    core.PACKAGES.clear()


def _candidates_root():
    roots = []
    try:
        import attributes as pa
        root = pa.IMPORT_STATE.get("root")
        if root and root not in roots:
            roots.append(root)
        cur = pa.IMPORT_STATE.get("current")
        if cur:
            d = os.path.abspath(cur)
            for _ in range(4):
                if d not in roots:
                    roots.append(d)
                nd = os.path.dirname(d)
                if nd == d:
                    break
                d = nd
    except Exception:
        pass
    for d in (os.getcwd(), install_dir()):
        d = os.path.abspath(d)
        if d not in roots:
            roots.append(d)
    return roots


def _strip_comment(s):
    for mark in ("//", "#"):
        i = s.find(mark)
        if i >= 0:
            s = s[:i]
    return s.strip()


def _unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
        return v[1:-1]
    return v


def _split_kv(s):
    if ":" not in s:
        return None
    k, v = s.split(":", 1)
    return k.strip(), _unquote(v.strip())


def load_packages_index():
    """读取 config/packages.acfg，返回 {'type','names':{path:alias},'paths':[dir]}。"""
    path = None
    for root in _candidates_root():
        cand = os.path.join(root, "config", "packages.acfg")
        if os.path.isfile(cand):
            path = cand
            break
    if path is None:
        return {"type": None, "names": {}, "paths": [], "path": None}
    names = {}
    paths = []
    typ = None
    section = None
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.readlines()
    except OSError as exc:
        raise OSError(err("E177", path=path, exc=exc))
    for raw in lines:
        s = _strip_comment(raw)
        if not s:
            continue
        if s.startswith("type") and ":" in s:
            k, v = _split_kv(s)
            if k == "type":
                typ = v
                continue
        if s.endswith(":") and ":" not in s[:-1]:
            section = s[:-1].strip()
            continue
        if section == "name":
            kv = _split_kv(s)
            if kv:
                p, alias = kv
                p = _unquote(p)
                if alias:
                    names[p] = alias
        elif section == "path":
            p = _unquote(s)
            if p:
                paths.append(p)
    return {"type": typ, "names": names, "paths": paths, "path": path}


def _resolve_relative(rel):
    for root in _candidates_root():
        cand = os.path.join(root, rel)
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    if os.path.isabs(rel) and os.path.isfile(rel):
        return os.path.abspath(rel)
    return None


def find_package_path(name):
    root = _candidates_root()
    index = load_packages_index()
    # name 段：路径 : 代号（别名）
    for rel, alias in (index.get("names") or {}).items():
        if alias == name:
            cand = _resolve_relative(rel)
            if cand:
                return cand
            # 兼容路径相对 config 的写法
            if index.get("path"):
                base = os.path.dirname(os.path.dirname(index["path"]))
                cand = os.path.join(base, rel)
                if os.path.isfile(cand):
                    return os.path.abspath(cand)
    # path 段查找根：<root>/<name>/<name>.ail
    search = list(index.get("paths") or [])
    if not search:
        search = ["package/", "packages/"]
    for base in search:
        for r in root:
            cand = os.path.join(r, base, name, name + ".ail")
            if os.path.isfile(cand):
                return os.path.abspath(cand)
    if "/" in name or "\\" in name or name.endswith(".ail"):
        cand = _resolve_relative(name)
        if cand:
            return cand
    raise FileNotFoundError(err("E172", name=name))


def parse_package_header(text, path):
    lines = text.splitlines()
    pkg_name = None
    needs = []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s or s.startswith("//"):
            i += 1
            continue
        if s.startswith("#package"):
            rest = s[len("#package"):].strip()
            m = re.match(r"[A-Za-z_]\w*", rest)
            if not m:
                raise SyntaxError(err("E175", path=path))
            pkg_name = m.group(0)
            i += 1
            continue
        if re.match(r"^need\b", s):
            rest = s[4:].strip()
            for part in re.split(r"[,\s]+", rest):
                part = part.strip()
                if part and part not in needs:
                    needs.append(part)
            i += 1
            continue
        break
    if pkg_name is None:
        raise SyntaxError(err("E175", path=path))
    body = "\n".join(lines[i:])
    return pkg_name, needs, body


def load_package_defaults(directory, pkg_name):
    defaults = {}
    cand = os.path.join(directory, "package.acfg")
    if not os.path.isfile(cand):
        return defaults
    section = None
    try:
        with open(cand, encoding="utf-8-sig") as f:
            lines = f.readlines()
    except OSError as exc:
        raise OSError(err("E177", path=cand, exc=exc))
    for raw in lines:
        s = _strip_comment(raw)
        if not s:
            continue
        if s.endswith(":") and ":" not in s[:-1]:
            section = s[:-1].strip()
            continue
        if section == "need_default":
            kv = _split_kv(s)
            if kv:
                k, v = kv
                defaults[k] = v
    return defaults


class PackageInstance:
    def __init__(self, alias, name, path, needs, defaults):
        _PKG_COUNTER[0] += 1
        self.alias = alias
        self.name = name
        self.path = path
        self.root = os.path.dirname(path)
        self.needs = list(needs)
        self.defaults = dict(defaults)
        self.values = {p: self.defaults[p] for p in self.needs if p in self.defaults}
        self.funcs = {}
        self.pieces = {}
        self.classes = {}  # 包内类名 -> 内部唯一类名
        self.pending_stmts = []
        self.executed = False
        self.executing = False
        self.prefix = f"__ailpkg_{_PKG_COUNTER[0]}_{name}__"

    def missing_needs(self):
        return [p for p in self.needs if p not in self.values]

    def ready(self):
        return not self.missing_needs()


class _PackageContext:
    def __init__(self, pkg):
        self.pkg = pkg
        self.old_current = None

    def __enter__(self):
        import attributes as pa
        self.old_current = pa.IMPORT_STATE.get("current")
        pa.IMPORT_STATE["current"] = self.pkg.root
        core.push_context(None, None, self.pkg)
        return self.pkg

    def __exit__(self, exc_type, exc, tb):
        import attributes as pa
        core.pop_context()
        pa.IMPORT_STATE["current"] = self.old_current
        return False


def package_context(pkg):
    return _PackageContext(pkg)


def _is_decorator_stmt(stmt):
    if not stmt:
        return False
    if len(stmt) == 2 and (stmt[0] == "@" or stmt[0] == ">" or stmt[1] == "@" or stmt[1] == ">"):
        return True
    if len(stmt) == 3 and stmt[0] in ("@", ">") and stmt[2] in ("@", ">"):
        return True
    return False


def _load_package(pkg, body):
    import ail_scene
    from base_syntax import tokenize, split_statements

    stmts = split_statements(tokenize(body))
    # 1) 顶层 def（连同紧挨着的装饰器）先注册到 pkg.funcs
    hoisted = set()
    with package_context(pkg):
        for i, stmt in enumerate(stmts):
            if not stmt or stmt[0] != "def":
                continue
            j = i - 1
            decos = []
            while j >= 0 and _is_decorator_stmt(stmts[j]):
                decos.append(j)
                j -= 1
            for k in reversed(decos):
                if k not in hoisted:
                    _run_pkg_stmt(stmts[k])
                    hoisted.add(k)
            if i not in hoisted:
                _run_pkg_stmt(stmt)
                hoisted.add(i)
    # 2) 提取片段定义 &ga { ... }，其余语句留到 need 齐后执行
    remaining = []
    for idx, stmt in enumerate(stmts):
        if idx in hoisted:
            continue
        if stmt and stmt[0] == "&":
            try:
                info = ail_scene._parse_amp(stmt)
            except Exception:
                info = None
            if (info and info.get("block") is not None and not info.get("methods")
                    and info.get("call_args") is None
                    and info.get("base") not in ("main", "exit", "try")):
                pkg.pieces[info["base"]] = split_statements(info["block"])
                continue
        remaining.append(stmt)
    pkg.pending_stmts = remaining


def _run_pkg_stmt(stmt):
    from runtime import run_stmt
    return run_stmt(stmt)


def import_package(name, alias=None):
    alias = alias or name
    if alias in core.PACKAGES:
        return core.PACKAGES[alias]
    path = find_package_path(name)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        raise OSError(err("E150", path=path, exc=exc))
    pkg_name, needs, body = parse_package_header(text, path)
    defaults = load_package_defaults(os.path.dirname(path), pkg_name)
    pkg = PackageInstance(alias, pkg_name, path, needs, defaults)
    core.PACKAGES[alias] = pkg
    _load_package(pkg, body)
    if pkg.ready():
        execute_package(pkg)
    return pkg


def execute_package(pkg):
    if pkg.executed or pkg.executing:
        return
    missing = pkg.missing_needs()
    if missing:
        raise NameError(err("E173", name=pkg.alias, params=",".join(missing)))
    pkg.executing = True
    try:
        with package_context(pkg):
            for stmt in pkg.pending_stmts:
                _run_pkg_stmt(stmt)
        pkg.executed = True
    finally:
        pkg.executing = False


def ensure_executed(pkg):
    if pkg.executed:
        return pkg
    if not pkg.ready():
        raise NameError(err("E173", name=pkg.alias, params=",".join(pkg.missing_needs())))
    execute_package(pkg)
    return pkg


def _raw_text(tokens):
    text = "".join(str(t) for t in tokens)
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        return text[1:-1]
    return text


def handle_package_set(stmt):
    pkg = core.PACKAGES.get(stmt[0])
    if pkg is None:
        return None
    param = stmt[1]
    if param not in pkg.needs:
        raise NameError(err("E174", name=pkg.alias, param=param))
    value = _raw_text(stmt[2:])
    pkg.values[param] = value
    if pkg.alias in core.PACKAGES and pkg.ready() and not pkg.executed:
        execute_package(pkg)
    return None


def run_piece(pkg, name, args=None):
    piece = pkg.pieces.get(name)
    if piece is None:
        raise NameError(err("E176", name=name))
    ensure_executed(pkg)
    with package_context(pkg):
        result = None
        for sub in piece:
            r = _run_pkg_stmt(sub)
            if r is not None:
                result = r
                break
        return result


def call_package_func(pkg, name, args, fullname=None):
    if getattr(pkg, "name", None) == "tk":
        import ail_tk
        return ail_tk.call_func(pkg, name, args)
    if name in pkg.pieces:
        return run_piece(pkg, name, args)
    ensure_executed(pkg)
    fn = pkg.funcs.get(name)
    if fn is None:
        raise NameError(err("E048", name=fullname or name))
    import advanced_syntax as adv
    with package_context(pkg):
        return adv._call_entry(fn, args, fullname or name)


def get_package_param(name):
    pkg = core.current_package()
    if pkg is None:
        return None, False
    if name in pkg.values:
        return pkg.values[name], True
    return None, False


def try_handle_amp_stmt(info):
    """处理包相关的 & 语句。返回 (handled, result)。"""
    import ail_scene
    base = info.get("base")
    methods = info.get("methods") or []
    call_args = info.get("call_args")
    block = info.get("block")
    if base in ("main", "exit", "try"):
        return False, None
    curpkg = core.current_package()

    # 1) 不分片的 &ga() 调用：当前包里有该片段，或全局只有一个包定义该片段
    if not methods and block is None and call_args is not None:
        if curpkg is not None and base in curpkg.pieces:
            return True, run_piece(curpkg, base, call_args)
        matches = [p for p in core.PACKAGES.values() if base in p.pieces]
        if len(matches) == 1:
            return True, run_piece(matches[0], base, call_args)
        if len(matches) > 1:
            raise NameError(err("E179", name=base))

    # 2) &包别名.片段(...) 或 &包别名.类...
    pkg = core.PACKAGES.get(base)
    if pkg is not None:
        if getattr(pkg, "name", None) == "tk":
            import ail_tk
            return True, ail_tk.handle_tk_block(pkg, info)
        if not methods:
            return True, None
        first, fargs = methods[0]
        if first in pkg.pieces and block is None:
            return True, run_piece(pkg, first, fargs if fargs is not None else (call_args or []))
        if first in pkg.classes:
            ensure_executed(pkg)
            internal = pkg.classes[first]
            with package_context(pkg):
                inst = ail_scene._run_or_define_instance(
                    internal, call_args, methods[1:], block, None)
                if block is not None and inst is not None:
                    ail_scene._run_instance(inst, None)
            return True, inst
        # 包内函数用 & 调用不常见；交给普通逻辑失败
        return False, None
    return False, None


def package_class_name(base):
    """在当前包上下文里把包内类名解析成内部唯一类名。"""
    pkg = core.current_package()
    if pkg is None:
        return base
    return pkg.classes.get(base, base)


def resolve_pkg_parent(parent):
    pkg = core.current_package()
    if pkg is not None and isinstance(parent, str):
        if parent in pkg.classes:
            parent = pkg.classes[parent]
    return parent
