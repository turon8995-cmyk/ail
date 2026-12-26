"""语义分析：收集函数/全局/导入/层定义，供代码生成使用。

新语法里类/实例/集合块中的声明与 def 属于对应对象，不再算全局变量；
普通语句里的声明、赋值仍按解释器语义落到全局表。
"""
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
                 "python_name", "return_type", "param_types", "collection")

    def __init__(self, key, node, python_name, owner=None, collection=None):
        self.key = key
        self.node = node
        self.params = node.params
        self.decorator = getattr(node, "decorator", None)
        self.owner = owner if owner is not None else getattr(node, "owner", None)
        self.collection = collection if collection is not None else getattr(node, "collection", None)
        self.python_name = python_name
        self.return_type = "any"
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
        self.needs_tracking = True
        self.mode_index = None
        self.layer_rows = {}
        self.layer_defs = {}
        self.all_stmts = []
        self.has_try = False
        self.has_main = False
        self.hoisted = set()
        self.func_counter = 0

    def func_of(self, name):
        return self.functions.get(name)

    def is_global(self, name):
        return name in self.globals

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
            if expr.op == "not":
                return "bool"
            return "num" if self.type_of(expr.operand, params, owner) == "num" else "any"
        if isinstance(expr, A.BinOp):
            if expr.op in ("==", "!=", ">=", "<=", ">", "<"):
                return "bool"
            if expr.op == "+":
                lt = self.type_of(expr.left, params, owner)
                rt = self.type_of(expr.right, params, owner)
                if lt == "str" or rt == "str":
                    return "str"
                if lt == "num" and rt == "num":
                    return "num"
                return "any"
            lt = self.type_of(expr.left, params, owner)
            rt = self.type_of(expr.right, params, owner)
            return "num" if lt == "num" and rt == "num" else "any"
        if isinstance(expr, A.StrConcat):
            return "str"
        if isinstance(expr, (A.Shorthand, A.Logical)):
            return "bool"
        if isinstance(expr, A.Name):
            name = expr.name
            if "." in name:
                return "any"
            if name in params:
                return params[name] or "any"
            return self.globals.get(name) or "any"
        if isinstance(expr, A.Index):
            return "any"
        if isinstance(expr, A.Call):
            fn = self.functions.get(expr.name)
            if fn is not None:
                return fn.return_type
            if expr.name in BUILTIN_TYPES:
                return BUILTIN_TYPES[expr.name]
            return "any"
        if isinstance(expr, A.AmpRef):
            return "any"
        return "any"


# ---------------- 分析入口 ----------------
def analyze(program):
    info = Info()
    info.all_stmts = list(_walk(program.stmts))

    for idx, stmt in enumerate(program.stmts):
        if isinstance(stmt, A.Mode) and info.mode_index is None:
            info.mode_index = idx
        if isinstance(stmt, A.AmpStmt) and stmt.block is not None:
            if stmt.base == "main":
                info.has_main = True
                info.hoisted.add(id(stmt))
            elif stmt.base in ("exit", "try"):
                if stmt.base == "try":
                    info.has_try = True
                info.hoisted.add(id(stmt))

    for stmt in program.stmts:
        _visit(stmt, info, top=True)

    # 返回值/参数类型（尽量保持旧 Info 的可用性）
    for key, fn in info.functions.items():
        fn.python_name = "fn_" + key.replace(".", "_").replace("#", "_")
        fn.node.python_name = fn.python_name
        fn.return_type = _infer_return_type(fn.node, info)

    # typed_num 先保守关闭，避免 Cython cdef 与运行时 getname 冲突
    info.typed_num = set()

    for stmt in info.all_stmts:
        for expr in _exprs_of(stmt):
            _mark_untypable(expr, info)
    return info


def _new_key(info, base):
    if base not in info.functions:
        return base
    info.func_counter += 1
    return f"{base}#{info.func_counter}"


def _add_func(info, node, owner=None, collection=None, key=None):
    if key is None:
        if owner:
            key = f"{owner}.{node.name}"
        else:
            key = node.name
    key = _new_key(info, key)
    fi = FuncInfo(key, node, "fn_" + key.replace(".", "_").replace("#", "_"),
                  owner=owner, collection=collection)
    fi.decorator = getattr(node, "decorator", None)
    info.functions[key] = fi
    if owner:
        info.classes.setdefault(owner, {})
    return fi


def _visit(stmt, info, top=False):
    if stmt is None:
        return
    if isinstance(stmt, A.Decl):
        info.globals[stmt.name] = merge_type(info.globals.get(stmt.name),
                                             _DECL_TYPE.get(stmt.kind, "any"))
        info.decl_kinds.setdefault(stmt.name, stmt.kind)
        return
    if isinstance(stmt, A.Assign):
        info.globals.setdefault(stmt.name, None)
        info.assigned.add(stmt.name)
        return
    if isinstance(stmt, A.For):
        info.globals[stmt.var] = merge_type(info.globals.get(stmt.var), "num")
        for sub in stmt.body:
            _visit(sub, info)
        return
    if isinstance(stmt, A.Def):
        _add_func(info, stmt)
        for sub in stmt.body:
            _visit(sub, info)
        return
    if isinstance(stmt, A.ClassDef):
        _add_func(info, stmt.func, owner=stmt.cls, key=stmt.cls + "." + stmt.func.name)
        for sub in stmt.func.body:
            _visit(sub, info)
        return
    if isinstance(stmt, A.CollectionFunc):
        _add_func(info, stmt.func, owner=stmt.collection,
                  collection=stmt.collection, key=f"{stmt.collection}.{stmt.func.name}")
        for sub in stmt.func.body:
            _visit(sub, info)
        return
    if isinstance(stmt, A.AmpStmt):
        if stmt.block is not None:
            for sub in stmt.block:
                if isinstance(sub, A.Decorator):
                    continue
                if isinstance(sub, A.Decl):
                    # 块成员：属于类/实例/集合，不是全局
                    continue
                if isinstance(sub, A.Def):
                    _add_func(info, sub, owner=stmt.base,
                              collection=stmt.collection,
                              key=f"{stmt.base}.{sub.name}")
                    for x in sub.body:
                        _visit(x, info)
                    continue
                if isinstance(sub, A.Case):
                    for x in sub.body:
                        _visit(x, info)
                    continue
                _visit(sub, info)
        return
    if isinstance(stmt, A.If):
        for sub in stmt.then:
            _visit(sub, info)
        for sub in (stmt.otherwise or []):
            _visit(sub, info)
        return
    if isinstance(stmt, (A.While,)):
        for sub in stmt.body:
            _visit(sub, info)
        return
    if isinstance(stmt, A.Import):
        info.imports.append(stmt)
        return
    if isinstance(stmt, A.LayerDef):
        info.layer_rows[stmt.name] = stmt.rows
        info.layer_defs[stmt.name] = stmt.rows
        return
    if isinstance(stmt, A.Case):
        for sub in stmt.body:
            _visit(sub, info)
        return


def _infer_return_type(node, info):
    ret = None
    for stmt in _walk([node]):
        if isinstance(stmt, A.Return):
            t = "none" if stmt.value is None else info.type_of(stmt.value)
            ret = merge_type(ret, t)
    return ret or "any"


def _mark_untypable(expr, info):
    pass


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
        elif isinstance(stmt, A.CollectionFunc):
            yield from _walk(stmt.func.body)
        elif isinstance(stmt, A.AmpStmt) and stmt.block:
            for sub in stmt.block:
                if isinstance(sub, A.Def):
                    yield sub
                    yield from _walk(sub.body)
                elif isinstance(sub, A.Case):
                    yield sub
                    yield from _walk(sub.body)
                elif not isinstance(sub, (A.Decl, A.Decorator)):
                    yield from _walk([sub])
        elif isinstance(stmt, A.Case):
            yield from _walk(stmt.body)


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
    elif isinstance(expr, A.Logical):
        yield from _walk_expr(expr.left)
        yield from _walk_expr(expr.right)
    elif isinstance(expr, A.Shorthand):
        yield from _walk_expr(expr.left)
        for opt in expr.options:
            yield from _walk_expr(opt)
    elif isinstance(expr, A.AmpRef):
        for a in (expr.call_args or []):
            yield from _walk_expr(a)
        for _, args in (expr.methods or []):
            for a in (args or []):
                yield from _walk_expr(a)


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
    elif isinstance(stmt, (A.If, A.While)):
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
    elif isinstance(stmt, A.BoolDecl):
        yield stmt.expr
    elif isinstance(stmt, A.CollectionMember):
        yield stmt.value
    elif isinstance(stmt, A.SignalStmt):
        yield from stmt.args
    elif isinstance(stmt, A.AmpStmt):
        for a in (stmt.call_args or []):
            yield a
        for _, args in (stmt.methods or []):
            for a in (args or []):
                yield a
        if stmt.block:
            for sub in stmt.block:
                yield from _exprs_of(sub)
        if stmt.specs:
            for spec in stmt.specs:
                d = spec.get("default")
                if isinstance(d, tuple) and d and d[0] == "expr":
                    yield d[1]


def iter_calls(program):
    for stmt in _walk(program.stmts):
        for node in _exprs_of(stmt):
            if isinstance(node, A.Call):
                yield node
