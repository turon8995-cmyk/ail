from . import ast as A

BUILTIN_TYPES = {
    "len": "num", "int": "num", "float": "num", "abs": "num",
    "round": "num", "sum": "num", "min": "num", "max": "num",
    "ord": "num", "hash": "num", "bool": "bool",
    "str": "str", "chr": "str", "repr": "str", "hex": "str", "oct": "str",
    "sorted": "list", "list": "list", "tuple": "list",
    "dict": "any", "set": "any", "type": "any", "print": "none",
}

BUILTINS = set(BUILTIN_TYPES)

_DECL_TYPE = {"int": "num", "float": "num", "string": "str",
              "list": "list", "train": "str"}


def merge_type(a, b):
    if a is None:
        return b
    if b is None:
        return a
    if a == b:
        return a
    return "any"


class FuncInfo:
    __slots__ = ("key", "node", "params", "decorator", "owner",
                 "python_name", "return_type", "param_types")

    def __init__(self, key, node, python_name):
        self.key = key
        self.node = node
        self.params = node.params
        self.decorator = node.decorator
        self.owner = node.owner
        self.python_name = python_name
        self.return_type = "none"
        self.param_types = {p: None for p in node.params}


class ClassInfo:
    __slots__ = ("name", "members", "funcs")

    def __init__(self, name):
        self.name = name
        self.members = {}
        self.funcs = {}


class Info:
    def __init__(self):
        self.functions = {}
        self.classes = {}
        self.globals = {}
        self.typed_num = set()
        self.decl_kinds = {}      
        self.assigned = set()     
        self.imports = []
        self.needs_tracking = False
        self.mode_index = None
        self.layer_rows = {}
        self.all_stmts = []

    def func_of(self, name):
        return self.functions.get(name)

    def is_global(self, name):
        return name in self.globals

    # ---------- 类型 ----------
    def type_of(self, expr, params=None, owner=None):
        params = params or {}
        if isinstance(expr, A.Num):
            return "num"
        if isinstance(expr, A.Str):
            return "str"
        if isinstance(expr, A.ListLit):
            return "list"
        if isinstance(expr, A.Paren):
            return self.type_of(expr.expr, params, owner)
        if isinstance(expr, A.Unary):
            return "num" if self.type_of(expr.operand, params, owner) == "num" else "any"
        if isinstance(expr, A.BinOp):
            if expr.op == "+":
                lt = self.type_of(expr.left, params, owner)
                rt = self.type_of(expr.right, params, owner)
                if lt == "str" or rt == "str":
                    return "str"
                if lt == "num" and rt == "num":
                    return "num"
                return "any"
            if expr.op in ("-", "*", "/"):
                lt = self.type_of(expr.left, params, owner)
                rt = self.type_of(expr.right, params, owner)
                return "num" if lt == "num" and rt == "num" else "any"
            return "bool"
        if isinstance(expr, A.StrConcat):
            return "str"
        if isinstance(expr, A.Name):
            name = expr.name
            if "." in name:
                base, member = name.split(".", 1)
                cls = self.classes.get(base)
                if cls and member in cls.members:
                    return _DECL_TYPE.get(cls.members[member][0], "any")
                return "any"
            if name in params:
                return params[name] or "any"
            if name in self.globals:
                return self.globals[name]
            return "any"
        if isinstance(expr, A.Index):
            return "any"
        if isinstance(expr, A.Call):
            return self.call_type(expr)
        return "any"

    def call_type(self, expr):
        name = expr.name
        fn = self.functions.get(name)
        if fn is not None:
            return fn.return_type
        if name.endswith(".init"):
            return "inst"
        if name in BUILTIN_TYPES:
            return BUILTIN_TYPES[name]
        return "any"


# ---------------- 分析入口 ----------------
def analyze(program):
    info = Info()
    info.all_stmts = list(_walk(program.stmts))

    for idx, stmt in enumerate(program.stmts):
        if isinstance(stmt, A.Mode) and info.mode_index is None:
            info.mode_index = idx

    pending_layer = None
    for stmt in program.stmts:
        if isinstance(stmt, A.Marker) and stmt.kind == "layer_auto":
            pending_layer = stmt.name
        elif isinstance(stmt, A.LayerBlock):
            if pending_layer:
                info.layer_rows[pending_layer] = stmt.rows
            pending_layer = None

    for stmt in info.all_stmts:
        _collect(stmt, info)

    for key, fn in info.functions.items():
        fn.python_name = "fn_" + key.replace(".", "_")
        fn.node.python_name = fn.python_name

    for _ in range(5):
        for stmt, owner, params in _walk_ctx(program.stmts, info):
            _infer_stmt(stmt, info, owner, params)
        _infer_returns(info)
        _infer_params(program, info)
    for stmt in info.all_stmts:
        if isinstance(stmt, A.Decl) and stmt.kind in ("int", "float"):
            if info.globals.get(stmt.name) == "num":
                info.typed_num.add(stmt.name)
    for stmt, owner, params in _walk_ctx(program.stmts, info):
        if isinstance(stmt, A.Assign) and stmt.name in info.typed_num:
            if info.type_of(stmt.value, params, owner) != "num":
                info.typed_num.discard(stmt.name)
    for stmt, owner, params in _walk_ctx(program.stmts, info):
        if isinstance(stmt, A.For):
            pass

    for stmt in info.all_stmts:
        for node in _exprs_of(stmt):
            if isinstance(node, A.Call) and not node.args:
                info.needs_tracking = True

    for stmt in info.all_stmts:
        for expr in _exprs_of(stmt):
            _mark_untypable(expr, info)
    return info


def _mark_untypable(expr, info):
    if isinstance(expr, A.BinOp) and expr.op == "+" \
            and info.type_of(expr) == "str":
        for sub in _walk_expr(expr):
            if isinstance(sub, A.Name) and "." not in sub.name:
                info.typed_num.discard(sub.name)
        return
    if isinstance(expr, A.Call) and expr.name in ("str", "type", "repr"):
        for arg in expr.args:
            if isinstance(arg, A.Name) and "." not in arg.name:
                info.typed_num.discard(arg.name)
    for sub in _walk_expr(expr):
        if sub is not expr and isinstance(sub, A.BinOp) and sub.op == "+" \
                and info.type_of(sub) == "str":
            for leaf in _walk_expr(sub):
                if isinstance(leaf, A.Name) and "." not in leaf.name:
                    info.typed_num.discard(leaf.name)


def _walk_expr(expr):
    yield expr
    if isinstance(expr, A.Paren):
        yield from _walk_expr(expr.expr)
    elif isinstance(expr, A.Unary):
        yield from _walk_expr(expr.operand)
    elif isinstance(expr, A.BinOp):
        yield from _walk_expr(expr.left)
        yield from _walk_expr(expr.right)
    elif isinstance(expr, A.StrConcat):
        for part in expr.parts:
            yield from _walk_expr(part)
    elif isinstance(expr, A.Call):
        for arg in expr.args:
            yield from _walk_expr(arg)
    elif isinstance(expr, A.Index):
        yield from _walk_expr(expr.obj)
        yield from _walk_expr(expr.index)
    elif isinstance(expr, A.ListLit):
        for item in expr.items:
            yield from _walk_expr(item)


def _collect(stmt, info):
    if isinstance(stmt, A.Decl):
        info.globals[stmt.name] = merge_type(info.globals.get(stmt.name),
                                             _DECL_TYPE.get(stmt.kind, "any"))
        info.decl_kinds.setdefault(stmt.name, stmt.kind)
    elif isinstance(stmt, A.Assign):
        info.globals.setdefault(stmt.name, None)
        info.assigned.add(stmt.name)
    elif isinstance(stmt, A.For):
        info.globals[stmt.var] = merge_type(info.globals.get(stmt.var), "num")
    elif isinstance(stmt, A.Def):
        key = (stmt.owner + "." + stmt.name) if stmt.owner else stmt.name
        info.functions[key] = FuncInfo(
            key, stmt, "fn_" + key.replace(".", "_"))
        if stmt.owner:
            info.classes.setdefault(stmt.owner, ClassInfo(stmt.owner))
            info.classes[stmt.owner].funcs[stmt.name] = info.functions[key]
    elif isinstance(stmt, A.ClassDef):
        info.classes.setdefault(stmt.cls, ClassInfo(stmt.cls))
        key = stmt.cls + "." + stmt.func.name
        info.functions[key] = FuncInfo(
            key, stmt.func, "fn_" + key.replace(".", "_"))
        info.classes[stmt.cls].funcs[stmt.func.name] = info.functions[key]
    elif isinstance(stmt, A.ClassMember):
        cls = info.classes.setdefault(stmt.cls, ClassInfo(stmt.cls))
        cls.members[stmt.member] = (stmt.kind, stmt.value)
    elif isinstance(stmt, A.Import):
        info.imports.append(stmt)


def _infer_stmt(stmt, info, owner, params):
    if isinstance(stmt, A.Decl):
        info.globals[stmt.name] = merge_type(info.globals.get(stmt.name),
                                             _DECL_TYPE.get(stmt.kind, "any"))
    elif isinstance(stmt, A.Assign):
        t = info.type_of(stmt.value, params, owner)
        info.globals[stmt.name] = merge_type(info.globals.get(stmt.name), t)
    elif isinstance(stmt, A.For):
        info.globals[stmt.var] = merge_type(info.globals.get(stmt.var), "num")


def _infer_returns(info):
    for key, fn in info.functions.items():
        ret = None
        for stmt, owner, params in _walk_ctx(fn.node.body, info,
                                             owner=key,
                                             params=fn.param_types):
            if isinstance(stmt, A.Return):
                t = "none" if stmt.value is None else info.type_of(
                    stmt.value, params, owner)
                ret = merge_type(ret, t)
        fn.return_type = ret or "none"


def _infer_params(program, info):
    for stmt, owner, params in _walk_ctx(program.stmts, info):
        for node in _exprs_of(stmt):
            if not isinstance(node, A.Call):
                continue
            fn = info.functions.get(node.name)
            if fn is None or not fn.params:
                continue
            for i, p in enumerate(fn.params):
                if i >= len(node.args):
                    continue
                arg = node.args[i]
                if (isinstance(arg, A.Name) and "." not in arg.name
                        and arg.name not in params
                        and arg.name not in info.globals):
                    t = "str"
                else:
                    t = info.type_of(arg, params, owner)
                fn.param_types[p] = merge_type(fn.param_types[p], t)


# ---------------- 遍历 ----------------
def _walk(stmts):
    for stmt in stmts:
        yield stmt
        if isinstance(stmt, A.If):
            yield from _walk(stmt.then)
            if stmt.otherwise:
                yield from _walk(stmt.otherwise)
        elif isinstance(stmt, A.While):
            yield from _walk(stmt.body)
        elif isinstance(stmt, A.For):
            yield from _walk(stmt.body)
        elif isinstance(stmt, A.Def):
            yield from _walk(stmt.body)
        elif isinstance(stmt, A.ClassDef):
            yield from _walk(stmt.func.body)


def _walk_ctx(stmts, info, owner=None, params=None):
    params = params or {}
    for stmt in stmts:
        yield stmt, owner, params
        if isinstance(stmt, A.If):
            yield from _walk_ctx(stmt.then, info, owner, params)
            if stmt.otherwise:
                yield from _walk_ctx(stmt.otherwise, info, owner, params)
        elif isinstance(stmt, (A.While, A.For)):
            yield from _walk_ctx(stmt.body, info, owner, params)
        elif isinstance(stmt, A.Def):
            key = (owner + "." + stmt.name) if owner else stmt.name
            fi = info.functions.get(key)
            yield from _walk_ctx(stmt.body, info, key,
                                 fi.param_types if fi else {})
        elif isinstance(stmt, A.ClassDef):
            key = stmt.cls + "." + stmt.func.name
            fi = info.functions.get(key)
            yield from _walk_ctx(stmt.func.body, info, key,
                                 fi.param_types if fi else {})


def _exprs_of(stmt):
    if isinstance(stmt, A.Decl):
        yield stmt.value
    elif isinstance(stmt, A.Assign):
        yield stmt.value
    elif isinstance(stmt, A.MemberAssign):
        yield stmt.value
    elif isinstance(stmt, A.IndexAssign):
        yield stmt.index
        yield stmt.value
    elif isinstance(stmt, A.ClassMember):
        yield stmt.value
    elif isinstance(stmt, A.If):
        yield stmt.cond
    elif isinstance(stmt, A.While):
        yield stmt.cond
    elif isinstance(stmt, A.For):
        yield stmt.start
        yield stmt.end
    elif isinstance(stmt, A.Return) and stmt.value is not None:
        yield stmt.value
    elif isinstance(stmt, A.Print) and stmt.value is not None:
        yield stmt.value
    elif isinstance(stmt, A.Input) and stmt.value is not None:
        yield stmt.value
    elif isinstance(stmt, A.LenStmt):
        yield stmt.value
    elif isinstance(stmt, A.ExprStmt):
        yield stmt.expr
    elif isinstance(stmt, A.ExprSeq):
        yield from stmt.exprs
    elif isinstance(stmt, A.Save):
        yield stmt.value


def iter_calls(program):
    for stmt in _walk(program.stmts):
        for node in _exprs_of(stmt):
            if isinstance(node, A.Call):
                yield node
