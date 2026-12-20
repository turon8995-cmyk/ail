from . import ast as A
from .sema import BUILTINS

PY_LITERALS = {"True": "True", "False": "False", "None": "None"}


class CodegenError(Exception):
    pass


class Emitter:
    def __init__(self, info, *, cython=False, apply_mode=True,
                 import_map=None, top_name="entry"):
        self.info = info
        self.cython = cython
        self.apply_mode = apply_mode
        self.import_map = import_map or {}
        self.top_name = top_name
        self.out = []
        self.level = 0
        self.for_seq = 0
        self.emitted_funcs = []    
        self.emitted_vars = set()
        self.emitted_class_funcs = set()

    # ---------------- 基础 ----------------
    def line(self, text=""):
        self.out.append("    " * self.level + text)

    def generate(self, program):
        if self.cython:
            self.line("# cython: language_level=3, boundscheck=False, wraparound=False")
        self.line("# -*- coding: utf-8 -*-")
        self.line("# 由 ailc 自动生成，请勿手改")
        self.line("import ailrt as _rt")
        stmts = program.stmts
        if self.apply_mode and self.info.mode_index is not None:
            stmts = stmts[self.info.mode_index + 1:]
        if self.cython and self.info.typed_num:
            self.line("")
            for name in sorted(self.info.typed_num):
                self.line(f"cdef double v_{name}")
        self.line("")
        ctx = {"params": set(), "param_types": {}, "owner": None, "in_func": False}
        for stmt in stmts:
            self.emit_stmt(stmt, ctx)
        self.emit_api()
        return "\n".join(self.out) + "\n"

    def emit_api(self):
        self.line("")
        self.line("AI_API = {")
        self.level += 1
        items = []
        for key, py_name, nparams, deco in self.emitted_funcs:
            items.append(f"{key!r}: (globals().get({py_name!r}), {nparams}, {deco!r})")
        self.line('"functions": {' + ", ".join(items) + "},")
        var_items = []
        for name in sorted(self.info.globals):
            if self.cython and name in self.info.typed_num:
                if (self.info.decl_kinds.get(name) == "int"
                        and name not in self.info.assigned):
                    var_items.append(f"{name!r}: int(v_{name})")
                else:
                    var_items.append(f"{name!r}: v_{name}")
            else:
                var_items.append(f"{name!r}: globals().get({('v_' + name)!r})")
        self.line('"vars": {' + ", ".join(var_items) + "},")
        self.line('"classes": {},')
        self.level -= 1
        self.line("}")

    # ---------------- 语句 ----------------
    def emit_stmt(self, stmt, ctx):
        if isinstance(stmt, A.Mode):
            return
        if isinstance(stmt, A.Decl):
            self.line(f"v_{stmt.name} = {self.gen_decl_value(stmt, ctx)}")
            self.emitted_vars.add(stmt.name)
            return
        if isinstance(stmt, A.Assign):
            self.line(f"v_{stmt.name} = "
                      f"{self.gen_expr(stmt.value, ctx, root=True, allow_list=True)}")
            self.emitted_vars.add(stmt.name)
            return
        if isinstance(stmt, A.MemberAssign):
            value = self.gen_expr(stmt.value, ctx, root=True)
            if stmt.obj in ctx["params"]:
                self.line(f"_rt.set_member(_p_{stmt.obj}, "
                          f"{stmt.member!r}, {value})")
            else:
                path = f"{stmt.obj}.{stmt.member}"
                self.line(f"_rt.set_dotted({path!r}, {value}, globals())")
            return
        if isinstance(stmt, A.IndexAssign):
            idx = self.gen_expr(stmt.index, ctx, root=True)
            value = self.gen_expr(stmt.value, ctx, root=True)
            if stmt.path in ctx["params"]:
                self.line(f"_rt.index_set_value(_p_{stmt.path}, {idx}, {value})")
            elif "." in stmt.path:
                head, rest = stmt.path.split(".", 1)
                if head in ctx["params"] and "." not in rest:
                    self.line(f"_rt.index_set_value("
                              f"_rt.get_member(_p_{head}, {rest!r}), "
                              f"{idx}, {value})")
                else:
                    self.line(f"_rt.index_set({stmt.path!r}, {idx}, {value}, "
                              f"globals())")
            else:
                self.line(f"_rt.index_set({stmt.path!r}, {idx}, {value}, "
                          f"globals())")
            return
        if isinstance(stmt, A.ClassMember):
            if stmt.kind == "train":
                self.line(f"_rt.train_set({stmt.cls!r}, {stmt.member!r}, "
                          f"{stmt.value.value!r})")
            else:
                self.line(f"_rt.class_set({stmt.cls!r}, {stmt.member!r}, "
                          f"{stmt.kind!r}, {self.gen_decl_value(stmt, ctx)})")
            return
        if isinstance(stmt, A.ClassDef):
            key = stmt.cls + "." + stmt.func.name
            self.emit_def(stmt.func, ctx, key,
                          top=not ctx["in_func"])
            fn = stmt.func
            self.line(f"_rt.class_set_func({stmt.cls!r}, {fn.name!r}, "
                      f"{fn.python_name}, {len(fn.params)}, {fn.decorator!r})")
            return
        if isinstance(stmt, A.Def):
            self.emit_def(stmt, ctx, stmt.name,
                          top=not ctx["in_func"])
            return
        if isinstance(stmt, A.Decorator):
            return
        if isinstance(stmt, A.Marker):
            if stmt.kind == "layer_auto":
                if stmt.name is None:
                    raise CodegenError("&layer_auto 缺少名字")
                self.line(f"_rt.set_layer({stmt.name!r}, "
                          f"{self.layer_rows(stmt.name)})")
            elif stmt.kind == "train_main":
                self.line("_rt.pending_main = True")
            elif stmt.kind == "train_finish":
                self.line("_rt.pending_finish = True")
            else:
                raise CodegenError(f"未知 & 标记: {stmt.kind}")
            return
        if isinstance(stmt, A.LayerBlock):
            return
        if isinstance(stmt, A.If):
            self.line(f"if {self.gen_expr(stmt.cond, ctx, root=True)}:")
            self.emit_block(stmt.then, ctx)
            if stmt.otherwise is not None:
                self.line("else:")
                self.emit_block(stmt.otherwise, ctx)
            return
        if isinstance(stmt, A.While):
            self.line(f"while {self.gen_expr(stmt.cond, ctx, root=True)}:")
            self.emit_block(stmt.body, ctx)
            return
        if isinstance(stmt, A.For):
            seq = self.for_seq
            self.for_seq += 1
            self.line(f"_for{seq} = int({self.gen_expr(stmt.start, ctx, root=True)})")
            self.line(f"while _for{seq} < int({self.gen_expr(stmt.end, ctx, root=True)}):")
            self.level += 1
            self.line(f"v_{stmt.var} = float(_for{seq})")
            for sub in stmt.body:
                self.emit_stmt(sub, ctx)
            self.line(f"_for{seq} += 1")
            self.level -= 1
            return
        if isinstance(stmt, A.Break):
            self.line("break")
            return
        if isinstance(stmt, A.Return):
            if stmt.value is None:
                self.line("return None")
            else:
                self.line(f"return {self.gen_expr(stmt.value, ctx, root=True)}")
            return
        if isinstance(stmt, A.Print):
            if stmt.value is None:
                self.line("print()")
            else:
                self.line(f"print(_rt.show("
                          f"{self.gen_expr(stmt.value, ctx, root=True)}))")
            return
        if isinstance(stmt, A.Input):
            if stmt.value is None:
                src = "_rt.invalid_input()"
            else:
                src = self.gen_expr(stmt.value, ctx, root=True)
            if ctx["in_func"]:
                self.line(f"return {src}")
            else:
                self.line(src)
            return
        if isinstance(stmt, A.LenStmt):
            self.line(self.gen_expr(stmt.value, ctx, root=True))
            return
        if isinstance(stmt, A.ExprStmt):
            if not isinstance(stmt.expr, A.Call):
                raise CodegenError("调用语句解析失败")
            self.line(self.gen_call(stmt.expr, ctx, statement=True))
            return
        if isinstance(stmt, A.ExprSeq):
            for expr in stmt.exprs:
                self.line(self.gen_call(expr, ctx, statement=True))
            return
        if isinstance(stmt, A.Import):
            self.emit_import(stmt)
            return
        if isinstance(stmt, A.Save):
            self.line(f"_rt.save(_rt.path_str({self.gen_expr(stmt.value, ctx)}))")
            return
        raise CodegenError(f"未处理的语句: {type(stmt).__name__}")

    def emit_block(self, stmts, ctx):
        self.level += 1
        if not stmts:
            self.line("pass")
        for sub in stmts:
            self.emit_stmt(sub, ctx)
        self.level -= 1

    def emit_import(self, stmt):
        entry = self.import_map.get(id(stmt))
        if entry is None:
            raise CodegenError(f"import 未解析: {stmt.rel}")
        if entry["kind"] == "ail":
            self.line(f"_rt.import_ail({entry['module']!r}, "
                      f"{stmt.namespace!r}, {stmt.attribute!r})")
        else:
            self.line(f"_rt.import_python({stmt.rel!r}, {stmt.namespace!r})")

    def layer_rows(self, name):
        rows = getattr(self.info, "layer_rows", {}).get(name, [])
        return f"{[(int(a), int(b)) for a, b in rows]!r}"

    # ---------------- 函数 ----------------
    def emit_def(self, fn, ctx, key, top=False):
        bound_vars, bound_funcs = bound_names(fn.body)
        params = ["_p_" + p for p in fn.params]
        self.line(f"def {fn.python_name}({', '.join(params)}):")
        self.level += 1
        decls = [f"v_{n}" for n in sorted(bound_vars)]
        fdecls = ["fn_" + n for n in sorted(bound_funcs)]
        if decls or fdecls:
            self.line("global " + ", ".join(decls + fdecls))
        fi = self.info.functions.get(key)
        ctx = {"params": set(fn.params),
               "param_types": dict(fi.param_types) if fi else {},
               "owner": key,
               "in_func": True}
        if not fn.body:
            self.line("pass")
        for sub in fn.body:
            self.emit_stmt(sub, ctx)
        self.level -= 1
        if top:
            self.emitted_funcs.append(
                (key, fn.python_name, len(fn.params), fn.decorator))

    # ---------------- 表达式 ----------------
    def gen_decl_value(self, stmt, ctx):
        value = stmt.value
        if isinstance(stmt, A.Decl):
            kind = stmt.kind
        else:
            kind = stmt.kind
        if kind == "int":
            return str(int(value.value))
        if kind == "float":
            return repr(float(value.value))
        if kind == "string":
            return repr(value.value)
        if kind == "list":
            return self.gen_expr(value, ctx, root=True, allow_list=True)
        if kind == "train":
            return repr(value.value)
        raise CodegenError(f"未知声明类型: {kind}")

    def gen_expr(self, node, ctx, root=False, allow_list=False):
        if isinstance(node, A.Num):
            return repr(node.value)
        if isinstance(node, A.Str):
            return repr(node.value)
        if isinstance(node, A.Name):
            src = self.gen_name(node.name, ctx)
            if root:
                return f"_rt.numify({src})"
            return src
        if isinstance(node, A.ListLit):
            if not allow_list:
                return "_rt.invalid_list_literal()"
            return "[" + ", ".join(
                self.gen_expr(x, ctx, root=True) for x in node.items) + "]"
        if isinstance(node, A.Paren):
            return "(" + self.gen_expr(node.expr, ctx) + ")"
        if isinstance(node, A.Unary):
            if not root or not isinstance(node.operand, (A.Num, A.Str, A.Name)):
                return "_rt.invalid_unary_minus()"
            operand = self.gen_expr(node.operand, ctx)
            expr = f"(-{operand})" if node.op == "-" else f"(+{operand})"
            if isinstance(node.operand, A.Name) \
                    and self.may_be_int(node.operand, ctx):
                return f"_rt.numify({expr})"
            return expr
        if isinstance(node, A.BinOp):
            return self.gen_binop(node, ctx)
        if isinstance(node, A.StrConcat):
            return self.gen_concat_parts(node.parts, ctx)
        if isinstance(node, A.Call):
            return f"_rt.value({self.gen_call(node, ctx)})"
        if isinstance(node, A.Index):
            return f"_rt.index({self.gen_expr(node.obj, ctx)}, " \
                   f"{self.gen_expr(node.index, ctx, root=True)})"
        raise CodegenError(f"未处理的表达式: {type(node).__name__}")

    def gen_binop(self, node, ctx):
        op = node.op
        t = self.info.type_of(node, ctx["param_types"], ctx["owner"])
        left = self.gen_expr(node.left, ctx)
        right = self.gen_expr(node.right, ctx)
        if op == "+":
            if t == "str":
                return self.gen_concat_parts(flatten_add(node), ctx)
            if t != "num":
                return f"_rt.add({left}, {right})"
        expr = f"({left} {op} {right})"
        if op in ("+", "-", "*") \
                and self.may_be_int(node.left, ctx) \
                and self.may_be_int(node.right, ctx):
            return f"_rt.numify({expr})"
        return expr

    def may_be_int(self, node, ctx):
        if isinstance(node, A.Num):
            return False          
        if isinstance(node, A.Call):
            return False         
        if isinstance(node, A.Paren):
            return self.may_be_int(node.expr, ctx)
        if isinstance(node, A.Unary):
            return self.may_be_int(node.operand, ctx)
        if isinstance(node, A.BinOp):
            return False          
        if isinstance(node, A.Name):
            if "." in node.name:
                return True       
            if self.cython and node.name in self.info.typed_num:
                return False     
            return True
        return True

    def gen_concat_parts(self, parts, ctx):
        out = []
        for part in parts:
            if isinstance(part, A.Str):
                out.append(repr(part.value))
            elif isinstance(part, A.Num):
                out.append(repr(part.raw))
            elif isinstance(part, A.Name):
                out.append(f"str({self.gen_name(part.name, ctx)})")
            elif isinstance(part, A.Call):
                out.append(f"str({self.gen_call(part, ctx)})")
            elif isinstance(part, A.Index):
                out.append(f"str({self.gen_expr(part, ctx)})")
            else:
                raise CodegenError("字符串拼接里出现了不支持的子表达式")
        return "(" + " + ".join(out) + ")"

    def gen_name(self, name, ctx):
        if "." in name:
            head, rest = name.split(".", 1)
            if head in ctx["params"] and "." not in rest:
                return f"_rt.get_member(_p_{head}, {rest!r})"
            return f"_rt.get_dotted({name!r}, globals())"
        if name in ctx["params"]:
            return "_p_" + name
        if name in self.info.globals:
            return "v_" + name
        if name in PY_LITERALS:
            return PY_LITERALS[name]
        return f"_rt.getvar({name!r}, globals())"

    def gen_arg(self, arg, ctx):
        if isinstance(arg, A.Name) and "." not in arg.name:
            if arg.name in ctx["params"]:
                return "_p_" + arg.name
            if arg.name in self.info.globals:
                return "v_" + arg.name
            return repr(arg.name)
        return self.gen_expr(arg, ctx, root=True)

    def gen_call(self, node, ctx, statement=False):
        name = node.name
        args = node.args
        if name.endswith(".init"):
            cls = name[:-5]
            if args:
                inner = ", ".join(self.gen_arg(a, ctx) for a in args)
                call = f"_rt.instantiate({cls!r}, [{inner}])"
            else:
                call = f"_rt.instance_of({cls!r})"
            if self.info.needs_tracking:
                call = f"_rt.res({name!r}, {call})"
            return call
        fn = self.info.functions.get(name)
        if fn is not None:
            if not args and len(fn.params) == 1:
                args_src = [f"_rt.lr_get({name!r}, {fn.decorator!r})"]
            else:
                args_src = [self.gen_arg(a, ctx) for a in args]
            call = f"{fn.python_name}({', '.join(args_src)})"
            if self.info.needs_tracking:
                call = f"_rt.res({name!r}, {call}, {fn.decorator!r})"
            return call
        args_src = [self.gen_arg(a, ctx) for a in args]
        if "." in name:
            return f"_rt.call_dynamic({name!r}, [{', '.join(args_src)}], globals())"
        if name in BUILTINS:
            return f"{name}({', '.join(args_src)})"
        return f"_rt.call_dynamic({name!r}, [{', '.join(args_src)}], globals())"


# ---------------- 工具 ----------------
def flatten_add(node):
    parts = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, A.BinOp) and cur.op == "+":
            stack.append(cur.right)
            stack.append(cur.left)
        else:
            parts.append(cur)
    return parts


def bound_names(stmts):
    vars_, funcs = set(), set()

    def walk(items):
        for s in items:
            if isinstance(s, A.Assign):
                vars_.add(s.name)
            elif isinstance(s, A.Decl):
                vars_.add(s.name)
            elif isinstance(s, A.For):
                vars_.add(s.var)
                walk(s.body)
            elif isinstance(s, A.If):
                walk(s.then)
                if s.otherwise:
                    walk(s.otherwise)
            elif isinstance(s, A.While):
                walk(s.body)
            elif isinstance(s, A.Def):
                funcs.add(s.name)

    walk(stmts)
    return vars_, funcs
