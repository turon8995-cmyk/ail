import re

from . import ast as A
from .frontend import CompileError
from ail_errors import err
from .sema import BUILTINS

PY_LITERALS = {"True": "True", "False": "False", "None": "None"}
CODE_RE = re.compile(r"[A-Z]+\d+")


CodegenError = CompileError


class Emitter:
    def __init__(self, info, *, cython=False, apply_mode=True,
                 import_map=None, top_name="entry",
                 package=None, package_needs=None, package_defaults=None):
        self.info = info
        self.cython = cython
        self.apply_mode = apply_mode
        self.import_map = import_map or {}
        self.top_name = top_name
        self.package = package
        self.package_needs = list(package_needs or [])
        self.package_defaults = dict(package_defaults or {})
        self.out = []
        self.level = 0
        self.for_seq = 0
        self.helper_seq = 0
        self.emitted_funcs = []
        self.emitted_vars = set()
        self.hoisted_ids = set()

    # ---------------- 基础 ----------------
    def line(self, text=""):
        self.out.append("    " * self.level + text)

    def generate(self, program):
        self.hoisted_ids = set(getattr(self.info, "hoisted", set()) or set())
        if self.package:
            return self._generate_package(program)
        if self.cython:
            self.line("# cython: language_level=3, boundscheck=False, wraparound=False")
        self.line("# -*- coding: utf-8 -*-")
        self.line("# 由 ailc 自动生成，请勿手改")
        self.line("import ailrt as _rt")
        stmts = list(program.stmts)
        if self.apply_mode and self.info.mode_index is not None:
            stmts = stmts[self.info.mode_index + 1:]
        if self.cython and self.info.typed_num:
            self.line("")
            for name in sorted(self.info.typed_num):
                self.line(f"cdef double v_{name}")
        self.line("")
        top_ctx = {"params": set(), "param_types": {}, "owner": None,
                   "in_func": False, "body_runner": False}
        # 1) 所有 Python 函数定义先发射（语句处只做注册）。高优先级：同模块内互调。
        for key, fi in self.info.functions.items():
            self.emit_fn(fi, key)
        # 顶层 def（含紧邻装饰器，frontend 已挂到 Def 上）先注册，保证定义前可调用。
        top_defs = [s for s in stmts if isinstance(s, A.Def)]
        for stmt in top_defs:
            self.emit_stmt(stmt, top_ctx)
        top_def_ids = {id(s) for s in top_defs}
        # 2) 顶层 &main / &exit / &try 先注册（main.py 语义）。
        top_builtins = [s for s in stmts
                        if isinstance(s, A.AmpStmt) and s.block is not None
                        and s.base in ("main", "exit", "try")]
        for stmt in top_builtins:
            self.emit_builtin_registration(stmt, top_ctx, already_helper=True)
        # 3) 执行顶层语句。
        has_try = any(s.base == "try" for s in top_builtins) \
            or getattr(self.info, "has_try", False)
        if self.info.has_main or any(s.base == "main" for s in top_builtins):
            self.line("_rt.run_main()")
        else:
            for stmt in stmts:
                if isinstance(stmt, A.Mode):
                    continue
                if id(stmt) in self.hoisted_ids or id(stmt) in top_def_ids:
                    continue
                if isinstance(stmt, (A.Decorator,)):
                    continue
                if has_try and self._guardable(stmt):
                    self.emit_guarded_stmt(stmt, top_ctx)
                else:
                    self.emit_stmt(stmt, top_ctx)
        self.emit_api()
        return "\n".join(self.out) + "\n"

    def _generate_package(self, program):
        """包模块：导出函数/片段/顶层函数元数据，顶层语句推迟到 __ail_pkg_top。"""
        if self.cython:
            self.line("# cython: language_level=3, boundscheck=False, wraparound=False")
        self.line("# -*- coding: utf-8 -*-")
        self.line("# 由 ailc 自动生成，请勿手改")
        self.line("import ailrt as _rt")
        self.line("")
        top_ctx = {"params": set(), "param_types": {}, "owner": None,
                   "in_func": False, "body_runner": False, "package": True}
        for key, fi in self.info.functions.items():
            self.emit_fn(fi, key)
        pieces = []
        piece_ids = set()
        for stmt in program.stmts:
            if (isinstance(stmt, A.AmpStmt) and stmt.block is not None
                    and not stmt.methods and stmt.call_args is None
                    and stmt.specs is None
                    and stmt.base not in ("main", "exit", "try")):
                pieces.append(stmt)
                piece_ids.add(id(stmt))
        piece_names = {}
        for stmt in pieces:
            piece_names[stmt.base] = self.emit_block_helper(
                stmt.block, top_ctx, "piece_" + stmt.base)
        funcs_meta = []
        for stmt in program.stmts:
            if isinstance(stmt, A.Def):
                funcs_meta.append((
                    stmt.name, stmt.python_name or stmt.name,
                    list(stmt.params), getattr(stmt, "decorator", None)))
        top_body = []
        for stmt in program.stmts:
            if isinstance(stmt, (A.Def, A.Decorator, A.Mode, A.Marker)):
                continue
            if id(stmt) in piece_ids:
                continue
            top_body.append(stmt)
        self.line("def __ail_pkg_top():")
        self.level += 1
        if not top_body:
            self.line("pass")
        for stmt in top_body:
            self.emit_stmt(stmt, top_ctx)
        self.level -= 1
        self.line("")
        self.line("AIL_PACKAGE = {")
        self.level += 1
        self.line(f"'name': {(self.package or self.top_name)!r},")
        self.line(f"'needs': {self.package_needs!r},")
        self.line(f"'defaults': {self.package_defaults!r},")
        f_items = ", ".join(
            f"{n!r}: (globals().get({p!r}), {ps!r}, {d!r})"
            for n, p, ps, d in funcs_meta)
        self.line(f"'functions': {{{f_items}}},")
        p_items = ", ".join(f"{n!r}: {h}" for n, h in piece_names.items())
        self.line(f"'pieces': {{{p_items}}},")
        self.line("'top': __ail_pkg_top,")
        self.level -= 1
        self.line("}")
        return "\n".join(self.out) + "\n"

    def _guardable(self, stmt):
        return not isinstance(stmt, (A.Def, A.CollectionFunc, A.Mode,
                                     A.Decorator, A.Marker, A.LayerBlock))

    def emit_guarded_stmt(self, stmt, ctx):
        name = self.next_helper("stmt")
        bound_vars, _ = bound_names([stmt])
        self.line(f"def {name}():")
        self.level += 1
        if bound_vars:
            self.line("global " + ", ".join("v_" + n for n in sorted(bound_vars)))
        self.emit_stmt(stmt, ctx)
        if not bound_vars and self.level == 1 and False:
            pass
        self.level -= 1
        self.line(f"_rt.run_guarded({name})")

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
    def emit_loc(self, stmt):
        line = getattr(stmt, "line", None)
        if line:
            self.line(f"_rt.loc({line}, {getattr(stmt, 'col', None) or 0})")

    def next_helper(self, prefix):
        name = f"_{prefix}_{self.helper_seq}"
        self.helper_seq += 1
        return name

    def emit_block_helper(self, stmts, ctx, prefix="body"):
        name = self.next_helper(prefix)
        bound_vars, _ = bound_names(stmts or [])
        self.line(f"def {name}():")
        self.level += 1
        if bound_vars:
            self.line("global " + ", ".join("v_" + n for n in sorted(bound_vars)))
        hctx = dict(ctx)
        hctx["body_runner"] = True
        hctx["in_func"] = True
        if not stmts:
            self.line("pass")
        for sub in stmts or []:
            self.emit_stmt(sub, hctx)
        self.level -= 1
        return name

    def emit_stmt(self, stmt, ctx):
        if isinstance(stmt, A.Mode):
            return
        if isinstance(stmt, A.Decorator):
            return
        self.emit_loc(stmt)
        if isinstance(stmt, A.Decl):
            if ctx.get("package"):
                self.line(f"_rt.set_package_value({stmt.name!r}, "
                          f"{self.gen_decl_value(stmt, ctx)})")
                return
            self.line(f"v_{stmt.name} = {self.gen_decl_value(stmt, ctx)}")
            self.emitted_vars.add(stmt.name)
            return
        if isinstance(stmt, A.PackageSet):
            self.line(f"_rt.set_package_param({stmt.alias!r}, {stmt.param!r}, "
                      f"{stmt.value!r}, globals())")
            return
        if isinstance(stmt, A.BlockAssign):
            expr_src = None
            if stmt.expr is not None:
                try:
                    expr_src = self.gen_expr(stmt.expr, ctx, root=True)
                except CompileError:
                    expr_src = None
            if expr_src is None:
                self.line(f"_rt.set_member_override({stmt.name!r}, None, "
                          f"{stmt.value!r})")
            else:
                self.line(f"_rt.set_member_override({stmt.name!r}, "
                          f"lambda: {expr_src}, {stmt.value!r})")
            return
        if isinstance(stmt, A.Assign):
            value = self.gen_expr(stmt.value, ctx, root=True, allow_list=True)
            self.line(f"_rt.assign_global({stmt.name!r}, {value}, globals())")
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
        if isinstance(stmt, A.CollectionFunc):
            fn = stmt.func
            self.line(f"_rt.register_collection_func({stmt.collection!r}, "
                      f"{fn.name!r}, {fn.python_name}, {fn.params!r}, "
                      f"{getattr(fn, 'decorator', None)!r})")
            return
        if isinstance(stmt, A.CollectionMember):
            kind = stmt.kind
            v = stmt.value
            if kind == "int":
                value = f"int(float({self.gen_expr(v, ctx, root=True)}))"
            elif kind == "float":
                value = f"float({self.gen_expr(v, ctx, root=True)})"
            elif kind == "string":
                value = (repr(v.value) if isinstance(v, A.Str)
                         else f"str({self.gen_expr(v, ctx, root=True)})")
            elif kind == "train":
                value = repr(v.value)
            else:
                if isinstance(v, A.Name) and "." not in v.name:
                    value = f"_rt.collection_ref({v.name!r}, globals())"
                else:
                    value = (f"_rt.eval_safe(lambda: "
                             f"{self.gen_expr(v, ctx, root=True)}, 0)")
            self.line(f"_rt.add_collection_member({stmt.collection!r}, "
                      f"{stmt.member!r}, {kind!r}, {value})")
            if kind == "train":
                self.line(f"_rt.train_set({stmt.collection!r}, "
                          f"{stmt.member!r}, {value})")
            return
        if isinstance(stmt, A.LayerDef):
            rows = [(int(a), int(b)) for a, b in stmt.rows]
            self.line(f"_rt.set_layer({stmt.name!r}, {rows!r})")
            return
        if isinstance(stmt, A.BoolDecl):
            self.line(f"_rt.define_bool({stmt.name!r}, "
                      f"lambda: {self.gen_condition(stmt.expr, ctx)})")
            return
        if isinstance(stmt, A.BoolToggle):
            self.line(f"_rt.toggle_bool({stmt.name!r})")
            return
        if isinstance(stmt, A.SignalStmt):
            args = ", ".join(
                f"lambda: {self.gen_expr(a, ctx, root=True)}"
                for a in (stmt.args or []))
            self.line(f"_rt.add_signal({stmt.name!r}, {stmt.target!r}, "
                      f"[{args}])")
            return
        if isinstance(stmt, A.AmpStmt):
            self.emit_amp_stmt(stmt, ctx)
            return
        if isinstance(stmt, A.Def):
            py_name = stmt.python_name or stmt.name
            self.line(f"_rt.register_func({stmt.name!r}, {py_name}, "
                      f"{stmt.params!r}, {getattr(stmt, 'decorator', None)!r})")
            return
        if isinstance(stmt, A.ClassMember):
            raise CodegenError(err("E155", name="ClassMember"))
        if isinstance(stmt, A.ClassDef):
            raise CodegenError(err("E155", name="ClassDef"))
        if isinstance(stmt, A.Marker):
            raise CodegenError(err("E153", kind=stmt.kind))
        if isinstance(stmt, A.LayerBlock):
            return
        if isinstance(stmt, A.If):
            self.line(f"if {self.gen_condition(stmt.cond, ctx)}:")
            self.emit_block(stmt.then, ctx)
            if stmt.otherwise is not None:
                self.line("else:")
                self.emit_block(stmt.otherwise, ctx)
            return
        if isinstance(stmt, A.While):
            self.line("while True:")
            self.level += 1
            self.emit_loc(stmt)
            self.line(f"if not ({self.gen_condition(stmt.cond, ctx)}):")
            self.level += 1
            self.line("break")
            self.level -= 1
            for sub in stmt.body:
                self.emit_stmt(sub, ctx)
            self.level -= 1
            return
        if isinstance(stmt, A.For):
            seq = self.for_seq
            self.for_seq += 1
            self.line(f"_for{seq} = int({self.gen_expr(stmt.start, ctx, root=True)})")
            self.line("while True:")
            self.level += 1
            self.emit_loc(stmt)
            self.line(f"if not (_for{seq} < int({self.gen_expr(stmt.end, ctx, root=True)})):")
            self.level += 1
            self.line("break")
            self.level -= 1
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
            if ctx.get("in_func"):
                self.line(f"return {src}")
            else:
                self.line(src)
            return
        if isinstance(stmt, A.LenStmt):
            self.line(self.gen_expr(stmt.value, ctx, root=True))
            return
        if isinstance(stmt, A.ExprStmt):
            if not isinstance(stmt.expr, A.Call):
                raise CodegenError(err("E154"))
            self.emit_call_stmt(stmt.expr, ctx)
            return
        if isinstance(stmt, A.ExprSeq):
            for expr in stmt.exprs:
                if not isinstance(expr, A.Call):
                    raise CodegenError(err("E154"))
                self.emit_call_stmt(expr, ctx)
            return
        if isinstance(stmt, A.Import):
            self.emit_import(stmt)
            return
        if isinstance(stmt, A.Save):
            self.line(f"_rt.save(_rt.path_str({self.gen_expr(stmt.value, ctx)}))")
            return
        raise CodegenError(err("E155", name=type(stmt).__name__))

    def emit_call_stmt(self, node, ctx):
        call = self.gen_call(node, ctx, statement=True)
        if ctx.get("body_runner"):
            self.line(f"_r = {call}")
            self.line("if _r is not None:")
            self.level += 1
            self.line("return _r")
            self.level -= 1
        else:
            self.line(call)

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
            raise CodegenError(err("E156", rel=stmt.rel))
        if entry["kind"] == "ail":
            self.line(f"_rt.import_ail({entry['module']!r}, "
                      f"{stmt.namespace!r}, {stmt.attribute!r})")
        elif entry["kind"] == "package":
            alias = stmt.namespace or stmt.package
            self.line(f"_rt.import_package_module({entry['module']!r}, "
                      f"{alias!r}, globals())")
        elif entry["kind"] == "py":
            self.line(f"_rt.import_python({stmt.rel!r}, "
                      f"{stmt.namespace!r}, {stmt.attribute!r})")
        else:
            self.line(f"_rt.import_ail_missing({stmt.rel!r}, "
                      f"{stmt.namespace!r}, {stmt.attribute!r})")

    def layer_rows(self, name):
        rows = getattr(self.info, "layer_rows", {}).get(name, [])
        return f"{[(int(a), int(b)) for a, b in rows]!r}"

    # ---------------- & 语句 ----------------
    def emit_amp_stmt(self, stmt, ctx):
        base = stmt.base
        if base in ("main", "exit", "try"):
            if base == "main":
                if stmt.block is None:
                    return
                self.emit_builtin_registration(stmt, ctx)
                return
            if base == "try" and stmt.block is None:
                raise CodegenError(err("E007", stmt="&try"))
            if base == "exit" and stmt.block is None:
                run_args = None
                has_run = False
                for m, a in (stmt.methods or []):
                    if m == "run":
                        has_run = True
                        run_args = a
                        break
                if has_run:
                    args = run_args or []
                elif stmt.call_args is not None:
                    args = stmt.call_args
                else:
                    args = None
                if args is not None:
                    src = ", ".join(self.gen_expr(a, ctx, root=True) for a in args)
                    self.line(f"_rt.run_exit_statement([{src}])")
                return
            if base == "exit":
                self.emit_builtin_registration(stmt, ctx)
                return
            if base == "try":
                self.emit_builtin_registration(stmt, ctx)
                return
        if stmt.specs is not None:
            # class definition: &cls.new(spec...)[.with(parent)] { ... }
            specs_src = self.gen_specs(stmt.specs, ctx)
            parent_src = "None"
            for m, a in (stmt.methods or []):
                if m == "with" and a:
                    parent_src = self.gen_expr(a[0], ctx, root=True)
                    break
            desc_src = self.build_desc(stmt.block, ctx) if stmt.block is not None else "None"
            self.line(f"_rt.define_class_chain({stmt.base!r}, {stmt.collection!r}, "
                      f"{specs_src}, {parent_src}, {desc_src}, globals())")
            return
        call_args_src = self.gen_args_list(stmt.call_args, ctx)
        methods_src = self.gen_methods(stmt.methods, ctx)
        desc_src = self.build_desc(stmt.block, ctx) if stmt.block is not None else "None"
        self.line(f"_rt.amp_instance({stmt.base!r}, {stmt.collection!r}, "
                  f"{call_args_src}, {methods_src}, {desc_src}, globals())")

    def emit_builtin_registration(self, stmt, ctx, already_helper=False):
        base = stmt.base
        if base == "main":
            name = self.emit_block_helper(stmt.block, ctx, "main")
            self.line(f"_rt.register_main({name})")
            return
        if base == "exit":
            name = self.emit_block_helper(stmt.block, ctx, "exit")
            params = list(stmt.params or [])
            self.line(f"_rt.register_exit({params!r}, {name})")
            return
        if base == "try":
            param = (stmt.params[0] if stmt.params else "e")
            cases = []
            for case in (stmt.block or []):
                if isinstance(case, A.Decorator):
                    continue
                if not isinstance(case, A.Case):
                    raise CodegenError(err("E124"))
                codes = [str(c) for c in (case.codes or [])
                         if CODE_RE.fullmatch(str(c))]
                h = self.emit_block_helper(case.body, ctx, "trycase")
                cases.append(f"({codes!r}, {h})")
            self.line(f"_rt.register_try({param!r}, [{', '.join(cases)}])")
            return

    def gen_specs(self, specs, ctx):
        parts = []
        for spec in specs or []:
            if spec.get("all"):
                parts.append(f"{{'all': {spec['all']!r}}}")
                continue
            default = spec.get("default")
            if default is None:
                d = "None"
            elif isinstance(default, tuple):
                if default and default[0] == "expr":
                    d = f"('expr', lambda: {self.gen_expr(default[1], ctx, root=True)})"
                else:
                    d = repr(default)
            else:
                d = repr(default)
            parts.append(f"{{'name': {spec.get('name')!r}, 'default': {d}}}")
        return "[" + ", ".join(parts) + "]"

    def gen_args_list(self, args, ctx):
        if args is None:
            return "None"
        return "[" + ", ".join(
            self.gen_expr(a, ctx, root=True) for a in args) + "]"

    def gen_methods(self, methods, ctx):
        parts = []
        for name, args in (methods or []):
            parts.append(f"({name!r}, {self.gen_args_list(args, ctx)})")
        return "[" + ", ".join(parts) + "]"

    def build_desc(self, block, ctx):
        members = []
        funcs = []
        body = []
        for stmt in (block or []):
            if isinstance(stmt, A.Decorator):
                continue
            if isinstance(stmt, A.Decl):
                members.append((
                    stmt.kind, stmt.name,
                    f"('__thunk__', lambda: {self.gen_decl_value(stmt, ctx)})"))
            elif isinstance(stmt, A.Def):
                funcs.append((stmt.name, stmt.python_name or stmt.name,
                              list(stmt.params), getattr(stmt, "decorator", None)))
            else:
                body.append(stmt)
        body_src = "None"
        if body:
            body_src = self.emit_block_helper(body, ctx, "body")
        m_src = "[" + ", ".join(
            f"({k!r}, {n!r}, {v})" for k, n, v in members) + "]"
        f_src = "[" + ", ".join(
            f"({n!r}, {p}, {ps!r}, {d!r})" for n, p, ps, d in funcs) + "]"
        return (f"{{'members': {m_src}, 'funcs': {f_src}, "
                f"'body': {body_src}}}")

    # ---------------- 函数 ----------------
    def emit_fn(self, fi, key):
        fn = fi.node
        bound_vars, _ = bound_names(fn.body)
        params = ["_p_" + p for p in fn.params]
        self.line(f"def {fn.python_name}({', '.join(params)}):")
        self.level += 1
        decls = [f"v_{n}" for n in sorted(bound_vars)]
        if decls:
            self.line("global " + ", ".join(decls))
        ctx = {"params": set(fn.params),
               "param_types": dict(fi.param_types) if fi else {},
               "owner": key,
               "in_func": True,
               "body_runner": False}
        if not fn.body:
            self.line("pass")
        for sub in fn.body:
            self.emit_stmt(sub, ctx)
        self.level -= 1
        deco = getattr(fn, "decorator", None) or fi.decorator
        self.emitted_funcs.append((key, fn.python_name, len(fn.params), deco))

    # ---------------- 表达式 ----------------
    def gen_decl_value(self, stmt, ctx):
        value = stmt.value
        kind = stmt.kind
        if kind == "int":
            return f"int(float({self.gen_expr(value, ctx, root=True)}))"
        if kind == "float":
            return f"float({self.gen_expr(value, ctx, root=True)})"
        if kind == "string":
            if isinstance(value, A.Str):
                return repr(value.value)
            return f"str({self.gen_expr(value, ctx, root=True)})"
        if kind == "list":
            # 列表声明不能走表达式里的 _rt.value（会把数字列表折叠成首元素）
            if isinstance(value, A.Call):
                return self.gen_call(value, ctx)
            if isinstance(value, A.Index):
                return f"_rt.index({self.gen_expr(value.obj, ctx)}, " \
                       f"{self.gen_expr(value.index, ctx, root=True)})"
            return self.gen_expr(value, ctx, root=True, allow_list=True)
        if kind == "train":
            return repr(value.value)
        raise CodegenError(err("E157", kind=kind))

    def gen_condition(self, node, ctx):
        if isinstance(node, A.Logical):
            left = self.gen_condition(node.left, ctx)
            right = self.gen_condition(node.right, ctx)
            op = "and" if node.op == "and" else "or"
            return f"({left} {op} {right})"
        if isinstance(node, A.Unary) and node.op == "not":
            return f"(not {self.gen_condition(node.operand, ctx)})"
        if isinstance(node, A.Shorthand):
            left = self.gen_expr(node.left, ctx, root=False)
            opts = ", ".join(self.gen_expr(o, ctx, root=False) for o in node.options)
            return f"_rt.shorthand({left}, [{opts}])"
        return f"_rt.truth({self.gen_expr(node, ctx, root=True)})"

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
            if node.op == "not":
                return f"(not {self.gen_condition(node.operand, ctx)})"
            if not root or not isinstance(node.operand, (A.Num, A.Str, A.Name)):
                return "_rt.invalid_unary_minus()"
            operand = self.gen_expr(node.operand, ctx)
            expr = f"(-{operand})" if node.op == "-" else f"(+{operand})"
            if isinstance(node.operand, A.Name) \
                    and self.may_be_int(node.operand, ctx):
                return f"_rt.numify({expr})"
            return expr
        if isinstance(node, A.Shorthand):
            left = self.gen_expr(node.left, ctx, root=False)
            opts = ", ".join(self.gen_expr(o, ctx, root=False) for o in node.options)
            return f"_rt.shorthand({left}, [{opts}])"
        if isinstance(node, A.Logical):
            return self.gen_condition(node, ctx)
        if isinstance(node, A.BinOp):
            return self.gen_binop(node, ctx)
        if isinstance(node, A.StrConcat):
            return self.gen_concat_parts(node.parts, ctx)
        if isinstance(node, A.Call):
            return f"_rt.value({self.gen_call(node, ctx)})"
        if isinstance(node, A.Index):
            return f"_rt.index({self.gen_expr(node.obj, ctx)}, " \
                   f"{self.gen_expr(node.index, ctx, root=True)})"
        if isinstance(node, A.AmpRef):
            call_args_src = self.gen_args_list(node.call_args, ctx)
            methods_src = self.gen_methods(node.methods, ctx)
            return (f"_rt.amp_expr({node.base!r}, {call_args_src}, "
                    f"{methods_src}, globals())")
        raise CodegenError(err("E158", name=type(node).__name__))

    def gen_binop(self, node, ctx):
        op = node.op
        if op in ("==", "!=", ">=", "<=", ">", "<"):
            left = self.gen_expr(node.left, ctx)
            right = self.gen_expr(node.right, ctx)
            return f"_rt.compare({op!r}, {left}, {right})"
        t = self.info.type_of(node, ctx["param_types"], ctx["owner"])
        left = self.gen_expr(node.left, ctx)
        right = self.gen_expr(node.right, ctx)
        if op == "/":
            return f"_rt.div({left}, {right})"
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
                raise CodegenError(err("E159"))
        return "(" + " + ".join(out) + ")"

    def gen_name(self, name, ctx):
        if "." in name:
            head, rest = name.split(".", 1)
            if head in ctx["params"] and "." not in rest:
                return f"_rt.get_member(_p_{head}, {rest!r})"
            return f"_rt.get_dotted({name!r}, globals())"
        if name in ctx["params"]:
            return "_p_" + name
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
        args_src = [self.gen_arg(a, ctx) for a in node.args]
        args_src_text = ", ".join(args_src)
        if name in BUILTINS and name not in self.info.functions:
            return f"{name}({args_src_text})"
        return f"_rt.call_dynamic({name!r}, [{args_src_text}], globals())"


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
                pass

    walk(stmts)
    return vars_, funcs
