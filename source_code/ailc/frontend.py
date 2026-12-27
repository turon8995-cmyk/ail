import re

from base_syntax import tokenize, split_statements, merge_dotted, split_args, Tok
from tools import find_matching
from ail_errors import err, set_location, location_suffix

from . import ast as A


IDENT = re.compile(r'[A-Za-z_]\w*')
DOTTED = re.compile(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*')
NUMBER = re.compile(r'\d+\.?\d*')
STRING = re.compile(r'"[^"]*"')

HEADS = {"mode", "int", "float", "string", "list", "train", "&", "@", "{",
         "layer_auto", "def", "return", "print", "input", "len", "if",
         "while", "for", "break", "else", "import", "save", "bool", "signal",
         "case", ">"}
CALL_EXCLUDE = HEADS | {"while", "if", "def", "return", "len", "print", "input"}


class CompileError(Exception):
    def __init__(self, msg, tokens=None, pos=None):
        self.tokens = tokens
        self.line = self.col = None
        for t in (pos if pos is not None else (tokens or ())):
            ln = getattr(t, "line", 0)
            if ln:
                self.line = ln
                self.col = getattr(t, "col", 0)
                break
        text = msg + (f"  <- {tokens}" if tokens is not None else "")
        if self.line:
            text += location_suffix(self.line, self.col)
        super().__init__(text)

    def set_loc(self, line, col):
        if not self.line and line:
            self.line = line
            self.col = col or 0
            self.args = (f"{self.args[0]}{location_suffix(self.line, self.col)}",)


def _parse_stmt_merged(st, raw, allow_package_set=False, allow_block_assign=False):
    line = getattr(raw, "line", None) or getattr(st, "line", None)
    col = getattr(raw, "col", None) or getattr(st, "col", None)
    try:
        node = parse_stmt(st, allow_package_set=allow_package_set,
                          allow_block_assign=allow_block_assign)
    except CompileError as exc:
        exc.set_loc(line, col)
        raise
    if line:
        node.line = line
        node.col = col or 0
    return node


def _extract_package_header(text):
    """提取包文件头部的 `#package name` 与 `need a,b` 行，其余行保留（行号不变）。"""
    package = None
    needs = []
    lines = text.splitlines(keepends=True)
    out = []
    for line in lines:
        stripped = line.strip()
        body = stripped[:-1] if stripped.endswith("\r") else stripped
        if body.startswith("#package") and (len(body) == 8 or body[8].isspace()):
            package = body[8:].strip().split()[0] if body[8:].strip() else None
            out.append("\n" if line.endswith("\n") else "")
            continue
        if body == "need" or body.startswith("need ") or body.startswith("need\t"):
            rest = body[4:]
            for part in re.split(r"[,\s]+", rest.strip()):
                if part and part not in needs:
                    needs.append(part)
            out.append("\n" if line.endswith("\n") else "")
            continue
        out.append(line)
    return package, needs, "".join(out)


def compile_source(text):
    set_location(None, None)
    package, needs, clean = _extract_package_header(text)
    stmts = split_statements(tokenize(clean))
    out = []
    for raw in stmts:
        if not raw:
            continue
        out.append(_parse_stmt_merged(merge_dotted(raw), raw, allow_package_set=True))
    prog = A.Program(out, package=package, package_needs=needs)
    _attach_decorators(prog.stmts, {"pending": None, "tokens": None})
    return prog


def _deco_tuple(decorator):
    if decorator is None:
        return None
    kind = getattr(decorator, "kind", None)
    if kind:
        return (kind, decorator.name)
    return ("@@", decorator.name) if decorator.double else ("@", decorator.name)


def _attach_decorators(stmts, state):
    for stmt in stmts:
        if isinstance(stmt, A.Decorator):
            state["pending"] = stmt
            continue
        if isinstance(stmt, A.Def):
            stmt.decorator = _deco_tuple(state["pending"])
            state["pending"] = None
            continue
        if isinstance(stmt, A.CollectionFunc):
            stmt.func.decorator = _deco_tuple(state["pending"])
            state["pending"] = None
            continue
        if state["pending"] is not None:
            raise CompileError(err("E131"), getattr(stmt, "tokens", None))
        if isinstance(stmt, A.If):
            _attach_decorators(stmt.then, state)
            if stmt.otherwise:
                _attach_decorators(stmt.otherwise, state)
        elif isinstance(stmt, (A.While, A.For)):
            _attach_decorators(stmt.body, state)
        elif isinstance(stmt, A.AmpStmt) and stmt.block is not None:
            _attach_decorators(stmt.block, state)
        elif isinstance(stmt, A.Case):
            _attach_decorators(stmt.body, state)


def _split_top(tokens, sep):
    """按顶层（括号外）指定 token 切分。"""
    out, cur, depth = [], [], 0
    for t in tokens:
        if t in ("(", "[", "{"):
            depth += 1
        elif t in (")", "]", "}"):
            depth -= 1
        if t == sep and depth == 0:
            out.append(cur)
            cur = []
        else:
            cur.append(t)
    out.append(cur)
    return out


def _strip_parens(tokens):
    toks = list(tokens)
    while toks and toks[0] == "(":
        try:
            close = find_matching(toks, 0, "(", ")")
        except Exception:
            break
        if close != len(toks) - 1:
            break
        toks = toks[1:-1]
    return toks


def parse_condition(tokens):
    """if/while/bool 条件：and/or/not + `a = 9 or 8` 简写。"""
    toks = _strip_parens(tokens)
    if not toks:
        raise CompileError(err("E139"), pos=tokens)
    ands = _split_top(toks, "and")
    if len(ands) > 1:
        node = parse_condition(ands[0])
        for part in ands[1:]:
            node = A.Logical("and", node, parse_condition(part))
        return node
    if toks[0] == "not":
        return A.Unary("not", parse_condition(toks[1:]))
    # 简写 a+b = 9 or 8：顶层第一个单个 "="
    depth = 0
    eq = None
    for i, t in enumerate(toks):
        if t in ("(", "[", "{"):
            depth += 1
        elif t in (")", "]", "}"):
            depth -= 1
        elif t == "=" and depth == 0:
            eq = i
            break
    if eq is not None:
        left = toks[:eq]
        right = toks[eq + 1:]
        if not left or not right:
            raise CompileError(err("E141", expected="条件", actual="="), pos=toks)
        options = [o for o in _split_top(right, "or") if o]
        return A.Shorthand(parse_expr(left), [parse_expr(o) for o in options])
    ors = _split_top(toks, "or")
    if len(ors) > 1:
        node = parse_condition(ors[0])
        for part in ors[1:]:
            node = A.Logical("or", node, parse_condition(part))
        return node
    return parse_expr(toks)


# ---------------- 语句 ----------------
def parse_stmt(st, allow_package_set=False, allow_block_assign=False):
    if not st:
        raise CompileError(err("E107", stmt=st), st)
    head = st[0]

    # 装饰器：>a> / >a / a> / @a
    if head == ">":
        return parse_decorator(st)
    if len(st) == 2 and st[1] == ">" and IDENT.fullmatch(st[0]):
        return A.Decorator(st[0], False, kind="@>")
    if head == "@":
        return parse_decorator(st)

    if len(st) >= 4 and st[1] == ":" and st[2] == "def":
        return parse_collection_def(st)
    if len(st) >= 2 and st[1] == ":":
        return parse_collection_stmt(st)
    # X.&xx.new(...) / X.&xx.with(y).id(1)
    if len(st) >= 4 and IDENT.fullmatch(st[0]) and st[1] == "." and st[2] == "&":
        return parse_amp_stmt(["&"] + list(st[3:]), collection=st[0])
    if len(st) >= 5 and st[1] == "[" and "=" in st:
        return parse_index_assign(st)
    if ((len(st) >= 3 and st[1] == "=" and "." in st[0])
            or (len(st) >= 5 and st[1] == "." and st[3] == "=")):
        return parse_member_assign(st)
    # 普通赋值
    if len(st) >= 3 and st[1] == "=" and IDENT.fullmatch(st[0]):
        return A.Assign(st[0], parse_expr(st[2:]))
    # 调用语句
    if (len(st) >= 3 and st[1] == "(" and st[-1] == ")"
            and DOTTED.fullmatch(st[0]) and st[0] not in CALL_EXCLUDE):
        try:
            expr = parse_expr(st)
            return A.ExprStmt(expr)
        except CompileError:
            seq = parse_call_sequence(st)
            if seq is not None:
                return A.ExprSeq(seq)
            raise

    if head == "&":
        return parse_amp_stmt(st)
    if head == "-":
        if len(st) == 2 and IDENT.fullmatch(st[1]):
            return A.BoolToggle(st[1])
        raise CompileError(err("E008", stmt=st), st)
    if head == "bool":
        return parse_bool(st)
    if head == "signal":
        return parse_signal(st)
    if head == "case":
        return parse_case(st)
    if head == "mode":
        raise CompileError(err("E107", stmt=st), st)
    if head in ("int", "float", "string", "list"):
        return parse_decl(head, st)
    if head == "train":
        if len(st) >= 3 and st[1] == "layer":
            return parse_layer_def(st)
        if len(st) < 3:
            raise CompileError(err("E101"), st)
        return A.Decl("train", st[1], A.Str(st[2]))
    if head in ("{", "layer_auto"):
        raise CompileError(err("E107", stmt=st), st)
    if head == "def":
        return parse_def(st)
    if head == "return":
        return A.Return(parse_expr(st[1:]) if len(st) > 1 else None)
    if head == "print":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError(err("E102"), st)
        inner = st[2:-1]
        return A.Print(parse_expr(inner) if inner else None)
    if head == "input":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError(err("E103"), st)
        inner = st[2:-1]
        return A.Input(parse_expr(inner) if inner else None)
    if head == "len":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError(err("E104"), st)
        return A.LenStmt(parse_expr(st[2:-1]))
    if head == "if":
        return parse_if(st)
    if head == "while":
        return parse_while(st)
    if head == "for":
        return parse_for(st)
    if head == "break":
        return A.Break()
    if head == "else":
        raise CompileError(err("E105"), st)
    if head == "import":
        return parse_import_stmt(st)
    if head == "save":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError(err("E106"), st)
        return A.Save(parse_expr(st[2:-1]))

    # 包参数设置：`game screen 90x10` / `g color red`（值是原始字符串）
    if (allow_package_set and len(st) >= 3 and IDENT.fullmatch(head)
            and IDENT.fullmatch(st[1]) and head not in CALL_EXCLUDE):
        value = "".join(str(t) for t in st[2:])
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        return A.PackageSet(head, st[1], value)

    # 类/实例块内无类型成员覆写：`screen 90x80` / `background red`
    if (allow_block_assign and len(st) >= 2 and IDENT.fullmatch(head)
            and head not in CALL_EXCLUDE):
        value = "".join(str(t) for t in st[1:])
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        expr = None
        try:
            expr = parse_expr(list(st[1:]))
        except CompileError:
            expr = None
        return A.BlockAssign(head, value, expr)

    raise CompileError(err("E107", stmt=st))


def _expr_or_value(tokens):
    """表达式（支持 X:a 冒号引用）。"""
    toks = list(tokens)
    out = []
    for t in toks:
        out.append(t)
    i = 0
    while i + 2 < len(out):
        if out[i + 1] == ":" and IDENT.fullmatch(out[i]) and IDENT.fullmatch(out[i + 2]):
            out[i + 1] = Tok(".", getattr(out[i], "line", 0), getattr(out[i], "col", 0))
        i += 1
    return parse_expr(out)


def parse_decl(kind, st):
    if len(st) < 3:
        raise CompileError(err("E108", kind=kind), st)
    name = st[1]
    if not IDENT.fullmatch(name):
        raise CompileError(err("E109", name=name), st)
    # 所有类型的声明右侧都允许任意表达式，由代码生成按类型转换。
    return A.Decl(kind, name, parse_expr(st[2:]))


# ---------------- 集合 ----------------
def parse_collection_def(st):
    """X: def name(...) {...}"""
    coll = st[0]
    fst = ["def"] + list(st[3:])
    fn = parse_def(fst)
    fn.owner = coll
    fn.collection = coll
    fn.sema_key = f"{coll}.{fn.name}"
    return A.CollectionFunc(coll, fn)


def parse_collection_stmt(st):
    coll = st[0]
    rest = st[2:]
    if not rest:
        raise CompileError(err("E040"), st)
    # X:&name.new(...) 或 X.&name.new(...)
    if rest[0] == "&":
        return parse_amp_stmt(["&"] + list(rest[1:]), collection=coll)
    if len(rest) >= 2 and rest[0] == "." and rest[1] == "&":
        return parse_amp_stmt(["&"] + list(rest[2:]), collection=coll)
    if rest[0] == "def":
        raise CompileError(err("E118"), st)
    if rest[0] in ("int", "float", "string", "train") and len(rest) >= 3:
        typ, member = rest[0], rest[1]
        if not IDENT.fullmatch(member):
            raise CompileError(err("E113"), st)
        if typ == "train":
            return A.CollectionMember(coll, "train", member, A.Str(rest[2]))
        # 集合成员的类型声明右侧同样允许表达式。
        return A.CollectionMember(coll, typ, member, parse_expr(rest[2:]))
    # X:name(...){...} 集合函数 / X:name() 调用简写
    if len(rest) >= 2 and IDENT.fullmatch(rest[0]) and rest[1] == "(":
        try:
            pend = find_matching(rest, 1, "(", ")")
        except Exception:
            raise CompileError(err("E142"), st)
        after = rest[pend + 1:]
        if after and after[0] == "{":
            # 函数定义
            fst = ["def"] + list(rest)
            try:
                fn = parse_def(fst)
            except CompileError:
                raise CompileError(err("E118"), st)
            fn.owner = coll
            fn.collection = coll
            fn.sema_key = f"{coll}.{fn.name}"
            return A.CollectionFunc(coll, fn)
        if after:
            raise CompileError(err("E107", stmt=st), st)
        args = [parse_expr(a) for a in split_args(rest[2:pend])]
        return A.ExprStmt(A.Call(f"{coll}.{rest[0]}", args))
    # X: name value
    if len(rest) >= 2:
        member = rest[0]
        if not IDENT.fullmatch(member):
            raise CompileError(err("E113"), st)
        return A.CollectionMember(coll, "any", member, _expr_or_value(rest[1:]))
    raise CompileError(err("E040"), st)


# ---------------- 类 / 实例 / 内置 ----------------
def _parse_method_chain(toks, start=1):
    """从 toks[start:] 解析 base 后的圆括号/点链。
    返回 (base, call_args_raw, methods_raw)；methods_raw=[(name, raw_args|None)]。
    """
    if start >= len(toks):
        raise CompileError(err("E132"), toks)
    base_tok = toks[start]
    if not DOTTED.fullmatch(base_tok):
        raise CompileError(err("E132"), toks)
    parts = base_tok.split(".")
    base = parts[0]
    methods = [(m, None) for m in parts[1:]]
    call_args_raw = None
    i = start + 1
    while i < len(toks):
        t = toks[i]
        if t == "(":
            close = find_matching(toks, i, "(", ")")
            inner = toks[i + 1:close]
            raw = split_args(inner)
            if methods and methods[-1][1] is None:
                methods[-1] = (methods[-1][0], raw)
            elif call_args_raw is None:
                call_args_raw = raw
            else:
                if methods:
                    methods[-1] = (methods[-1][0], raw)
                else:
                    call_args_raw = raw
            i = close + 1
        elif t == ".":
            if i + 1 >= len(toks) or not IDENT.fullmatch(toks[i + 1]):
                raise CompileError(err("E132"), toks)
            methods.append((toks[i + 1], None))
            i += 2
        else:
            i += 1
    return base, call_args_raw, methods


def _parse_arg_list(raw_args, st):
    if raw_args is None:
        return None
    return [parse_expr(a) for a in raw_args]


def _parse_specs(raw_args, st):
    """&x.new(spec...) 的参数规格。"""
    specs = []
    for arg in (raw_args or []):
        tok = list(arg)
        if not tok:
            continue
        if tok[0] == "@":
            if len(tok) != 2 or not IDENT.fullmatch(tok[1]):
                raise CompileError(err("E133"), st)
            specs.append({"all": tok[1]})
            continue
        if len(tok) >= 3 and tok[1] in (":", ".") and IDENT.fullmatch(tok[0]):
            owner, member = tok[0], tok[2]
            if not IDENT.fullmatch(member):
                raise CompileError(err("E133"), st)
            if len(tok) >= 4 and tok[3] == "(":
                default = ("call", owner, member)
            else:
                default = ("member", owner, member)
            specs.append({"name": member, "default": default})
            continue
        if "=" in tok:
            eq = tok.index("=")
            name = tok[0]
            if not IDENT.fullmatch(name) or eq == 1:
                raise CompileError(err("E133"), st)
            specs.append({"name": name, "default": ("expr", parse_expr(tok[eq + 1:]))})
            continue
        name = tok[0]
        if not IDENT.fullmatch(name):
            raise CompileError(err("E133"), st)
        specs.append({"name": name, "default": None})
    return specs


def _parse_param_names(raw_args):
    names = []
    for arg in (raw_args or []):
        arg = [t for t in arg if t]
        if not arg:
            continue
        if len(arg) != 1 or not IDENT.fullmatch(arg[0]):
            raise CompileError(err("E121", name=" ".join(arg)), pos=arg)
        names.append(arg[0])
    return names


def parse_amp_stmt(st, collection=None):
    """解析 &... 开头的语句。
    st 形如 ["&", base_token, ...]; collection 为 X:&... 时的集合名。
    """
    toks = list(st)
    if not toks or toks[0] != "&":
        raise CompileError(err("E132"), st)
    body = toks[1:]
    # 提取可选的 {...} 块（最外层最后一个块）
    block = None
    # 找到顶层/末端的 { }
    brace = None
    depth = 0
    for i, t in enumerate(body):
        if t == "(":
            depth += 1  # 圆括号不算花括号块
    brace_at = None
    depth = 0
    for i, t in enumerate(body):
        if t == "{":
            if depth == 0:
                brace_at = i
                break
            depth += 1
        elif t == "}":
            depth -= 1
    head_toks = body
    if brace_at is not None:
        close = find_matching(body, brace_at, "{", "}")
        block = parse_block(body[brace_at + 1:close], block_assign=True)
        head_toks = body[:brace_at]
    base, call_args_raw, methods_raw = _parse_method_chain(["&"] + head_toks, 1)

    has_new = any(name == "new" for name, _ in methods_raw)
    specs = None
    params = None
    call_args = None
    methods = []
    if base == "main":
        # &main 无参；不解析参数
        pass
    elif base == "exit" and block is not None:
        params = _parse_param_names(call_args_raw)
    elif base == "try" and block is not None:
        params = _parse_param_names(call_args_raw)
    elif has_new:
        new_raw = None
        for name, raw in methods_raw:
            if name == "new":
                new_raw = raw
                break
        specs = _parse_specs(new_raw, st)
        for name, raw in methods_raw:
            if name == "new":
                continue
            methods.append((name, _parse_arg_list(raw, st)))
    else:
        call_args = _parse_arg_list(call_args_raw, st)
        for name, raw in methods_raw:
            methods.append((name, _parse_arg_list(raw, st)))

    return A.AmpStmt(base, call_args=call_args, methods=methods,
                     block=block, collection=collection, specs=specs,
                     params=params)


def parse_class_member(st):
    """旧 X: 类成员：保留用于报错（新语法已改为集合）。"""
    raise CompileError(err("E113"), st)


def parse_class_def(st):
    raise CompileError(err("E107", stmt=st), st)


def parse_def(st):
    if len(st) < 3:
        raise CompileError(err("E119"), st)
    name = st[1]
    if not IDENT.fullmatch(name):
        raise CompileError(err("E121", name=name), st)
    params = parse_params(st)
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError(err("E119"), st)
    close = find_matching(st, brace, "{", "}")
    body_tokens = st[brace + 1:close]
    return A.Def(name, params, parse_block(body_tokens))


def parse_params(tokens):
    paren = [i for i, t in enumerate(tokens) if t == "("]
    if not paren:
        raise CompileError(err("E120"), pos=tokens)
    open_i = paren[0]
    close_i = find_matching(tokens, open_i, "(", ")")
    inner = [t for t in tokens[open_i + 1:close_i] if t != ","]
    for p in inner:
        if not IDENT.fullmatch(p):
            raise CompileError(err("E121", name=p), pos=[p])
    return inner


def parse_bool(st):
    if len(st) < 3 or not IDENT.fullmatch(st[1]):
        raise CompileError(err("E008", stmt=st), st)
    name = st[1]
    rest = list(st[2:])
    if len(rest) >= 2 and rest[0] == "{" and rest[-1] == "}":
        expr_tokens = rest[1:-1]
    else:
        expr_tokens = rest
    return A.BoolDecl(name, parse_condition(expr_tokens))


def parse_signal(st):
    if len(st) < 4 or not IDENT.fullmatch(st[1]) or st[2] != "&":
        raise CompileError(err("E008", stmt=st), st)
    name = st[1]
    target = st[3]
    if not DOTTED.fullmatch(target):
        raise CompileError(err("E008", stmt=st), st)
    rest = list(st[4:])
    args = []
    if rest:
        if rest[0] != "(":
            raise CompileError(err("E008", stmt=st), st)
        end = find_matching(rest, 0, "(", ")")
        args = [parse_expr(a) for a in split_args(rest[1:end])]
    return A.SignalStmt(name, target, args)


def parse_case(st):
    # case e E004 { ... }  (可写多个编号：case e E004 E005 {...})
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError(err("E124"), st)
    close = find_matching(st, brace, "{", "}")
    names = [t for t in st[1:brace]]
    if not names:
        raise CompileError(err("E008", stmt=st), st)
    body = parse_block(st[brace + 1:close])
    return A.Case(names, body)


def parse_index_assign(st):
    end = find_matching(st, 1, "[", "]")
    if end + 1 >= len(st) or st[end + 1] != "=":
        raise CompileError(err("E122"), st)
    return A.IndexAssign(st[0], parse_expr(st[2:end]),
                         parse_expr(st[end + 2:]))


def parse_member_assign(st):
    if st[1] == ".":
        obj, member = st[0], st[2]
        value = parse_expr(st[4:])
    else:
        parts = st[0].split(".", 1)
        if len(parts) != 2:
            raise CompileError(err("E123"), st)
        obj, member = parts
        value = parse_expr(st[2:])
    return A.MemberAssign(obj, member, value)


def parse_if(st):
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError(err("E124"), st)
    close = find_matching(st, brace, "{", "}")
    cond = parse_condition(st[1:brace])
    then = parse_block(st[brace + 1:close])
    rest = st[close + 1:]
    otherwise = None
    if rest:
        if rest[0] != "else" or len(rest) < 3 or rest[1] != "{":
            raise CompileError(err("E125"), rest)
        otherwise = parse_block(rest[2:-1])
    return A.If(cond, then, otherwise)


def parse_while(st):
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError(err("E126"), st)
    if st[-1] != "}":
        raise CompileError(err("E127"), st)
    return A.While(parse_condition(st[1:brace]), parse_block(st[brace + 1:-1]))


def parse_for(st):
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError(err("E128"), st)
    header = st[1:brace]
    if len(header) < 3:
        raise CompileError(err("E129"), st)
    var = header[0]
    if not IDENT.fullmatch(var):
        raise CompileError(err("E130"), st)
    # for i a b {...}
    return A.For(var, parse_expr(header[1:-1]), parse_expr(header[-1:]),
                 parse_block(st[brace + 1:-1]))


def parse_decorator(st):
    if (len(st) == 3 and st[0] == ">" and st[2] == ">" and IDENT.fullmatch(st[1])):
        return A.Decorator(st[1], True, kind="@@")
    if len(st) == 2 and st[0] == ">" and IDENT.fullmatch(st[1]):
        return A.Decorator(st[1], False, kind="@")
    if len(st) == 2 and IDENT.fullmatch(st[0]) and st[1] == ">":
        return A.Decorator(st[0], False, kind="@>")
    if len(st) == 3 and st[0] == "@" and st[2] == "@" and IDENT.fullmatch(st[1]):
        return A.Decorator(st[1], True, kind="@@")
    if len(st) == 2 and st[0] == "@" and IDENT.fullmatch(st[1]):
        return A.Decorator(st[1], False, kind="@")
    raise CompileError(err("E131"), st)


def parse_layer_def(st):
    # train layer x{1,4,6,1} → 相邻两项成层
    if len(st) < 4 or st[1] != "layer" or not IDENT.fullmatch(st[2]):
        raise CompileError(err("E075", stmt=st), st)
    name = st[2]
    try:
        brace = st.index("{", 3)
        close = find_matching(st, brace, "{", "}")
    except Exception:
        raise CompileError(err("E076", stmt=st), st)
    body = [t for t in st[brace + 1:close] if t != ","]
    nums = []
    for t in body:
        try:
            nums.append(int(float(t)))
        except (TypeError, ValueError):
            raise CompileError(err("E077", stmt=st), st)
    if len(nums) < 2:
        raise CompileError(err("E077", stmt=st), st)
    rows = [(nums[i], nums[i + 1]) for i in range(len(nums) - 1)]
    return A.LayerDef(name, rows)


def parse_marker(st):
    raise CompileError(err("E107", stmt=st), st)


def parse_layer_block(st):
    raise CompileError(err("E107", stmt=st), st)


def parse_import_stmt(st):
    if len(st) < 2:
        raise CompileError(err("E135"), st)
    raw = st[1]
    if not STRING.fullmatch(raw):
        # 新包语法：import game / import game as g
        if not IDENT.fullmatch(raw):
            raise CompileError(err("E136"), st)
        if len(st) == 2:
            return A.Import(None, namespace=raw, package=raw)
        if len(st) == 4 and st[2] == "as" and IDENT.fullmatch(st[3]):
            return A.Import(None, namespace=st[3], package=raw)
        raise CompileError(err("E138"), st)
    rel = raw[1:-1]
    namespace = None
    attribute = False
    i = 2
    while i < len(st):
        if st[i] == "as":
            if i + 1 >= len(st):
                raise CompileError(err("E137"), st)
            namespace = st[i + 1]
            i += 2
        elif st[i] == "with" and i + 1 < len(st) and st[i + 1] == "attribute":
            attribute = True
            i += 2
        else:
            raise CompileError(err("E138"), st)
    return A.Import(rel, namespace, attribute)


def parse_block(tokens, block_assign=False):
    out = []
    for raw in split_statements(tokens):
        if not raw:
            continue
        out.append(_parse_stmt_merged(merge_dotted(raw), raw,
                                      allow_block_assign=block_assign))
    _attach_decorators(out, {"pending": None, "tokens": None})
    return out


# ---------------- 表达式 ----------------
def parse_call_sequence(tokens):
    """把合并在一起的多个调用语句拆开：`f() g()` -> [Call, Call]。"""
    p = _ExprParser(tokens)
    exprs = []
    try:
        while not p.at_end():
            node = p.parse_or()
            if not isinstance(node, A.Call):
                return None
            exprs.append(node)
    except CompileError:
        return None
    return exprs or None


def parse_expr(tokens):
    if not tokens:
        raise CompileError(err("E139"), pos=tokens)
    p = _ExprParser(merge_dotted(tokens))
    expr = p.parse_or()
    if not p.at_end():
        raise CompileError(err("E140", rest=p.rest()), pos=p.rest())
    return expr


class _ExprParser:
    def __init__(self, tokens):
        self.t = list(tokens)
        self.i = 0

    # -- 工具 --
    def at_end(self):
        return self.i >= len(self.t)

    def peek(self):
        return self.t[self.i] if not self.at_end() else None

    def take(self):
        tok = self.t[self.i]
        self.i += 1
        return tok

    def expect(self, tok):
        if self.peek() != tok:
            raise CompileError(err("E141", expected=repr(tok), actual=repr(self.peek())),
                               pos=(self.rest() or self.t[-1:]))
        return self.take()

    def rest(self):
        return self.t[self.i:]

    # -- 语法 --
    def parse_or(self):
        node = self.parse_and()
        while self.peek() == "or":
            self.take()
            node = A.Logical("or", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.peek() == "and":
            self.take()
            node = A.Logical("and", node, self.parse_not())
        return node

    def parse_not(self):
        if self.peek() == "not":
            self.take()
            return A.Unary("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        op = self.peek()
        if op in ("==", "!=", ">=", "<=", ">", "<"):
            self.take()
            right = self.parse_add()
            return A.BinOp(op, left, right)
        return left

    def parse_add(self):
        node = self.parse_mul()
        while self.peek() in ("+", "-"):
            op = self.take()
            node = A.BinOp(op, node, self.parse_mul())
        return node

    def parse_mul(self):
        node = self.parse_unary()
        while self.peek() in ("*", "/"):
            op = self.take()
            node = A.BinOp(op, node, self.parse_unary())
        return node

    def parse_unary(self):
        if self.peek() in ("-", "+"):
            op = self.take()
            return A.Unary(op, self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self):
        node = self.parse_primary()
        while True:
            tok = self.peek()
            if tok == "(" and isinstance(node, A.Name):
                node = A.Call(node.name, self.parse_args())
            elif tok == "[":
                self.take()
                idx = self.parse_or()
                self.expect("]")
                node = A.Index(node, idx)
            else:
                return node

    def parse_args(self):
        self.expect("(")
        args = []
        if self.peek() == ")":
            self.take()
            return args
        while True:
            args.append(self.parse_or())
            tok = self.peek()
            if tok == ",":
                self.take()
                continue
            if tok == ")":
                self.take()
                return args
            raise CompileError(err("E142", rest=self.rest()), pos=self.rest())

    def parse_amp_ref(self):
        # 当前 peek() 是 "&"
        amp_tok = self.take()
        if self.at_end():
            raise CompileError(err("E145", tok="&"), pos=[amp_tok])
        base_tok = self.take()
        if not DOTTED.fullmatch(base_tok):
            raise CompileError(err("E145", tok=repr(base_tok)), pos=[base_tok])
        parts = base_tok.split(".")
        base = parts[0]
        methods = [(m, None) for m in parts[1:]]
        call_args = None
        while True:
            tok = self.peek()
            if tok == "(":
                args = self.parse_args()
                if methods and methods[-1][1] is None:
                    methods[-1] = (methods[-1][0], args)
                elif call_args is None:
                    call_args = args
                else:
                    if methods:
                        methods[-1] = (methods[-1][0], args)
                    else:
                        call_args = args
            elif tok == ".":
                # 少见：merge_dotted 已处理大多数 X.y；保留容错
                self.take()
                if self.at_end():
                    raise CompileError(err("E145", tok="."), pos=[tok])
                name = self.take()
                if not IDENT.fullmatch(name):
                    raise CompileError(err("E145", tok=repr(name)), pos=[name])
                methods.append((name, None))
            else:
                break
        return A.AmpRef(base, call_args, methods)

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise CompileError(err("E143"), pos=self.t[-1:])
        if tok == "&":
            return self.parse_amp_ref()
        if STRING.fullmatch(tok):
            self.take()
            return A.Str(tok[1:-1])
        if NUMBER.fullmatch(tok):
            self.take()
            return A.Num(tok, float(tok))
        if tok in ("[", "{"):
            close = "]" if tok == "[" else "}"
            self.take()
            items = []
            if self.peek() == close:
                self.take()
                return A.ListLit(items)
            while True:
                items.append(self.parse_or())
                nxt = self.peek()
                if nxt == ",":
                    self.take()
                    continue
                if nxt == close:
                    self.take()
                    return A.ListLit(items)
                raise CompileError(err("E144", rest=self.rest()), pos=self.rest())
        if tok == "(":
            self.take()
            inner = self.parse_or()
            self.expect(")")
            return A.Paren(inner)
        if DOTTED.fullmatch(tok):
            self.take()
            return A.Name(tok)
        raise CompileError(err("E145", tok=repr(tok)), pos=[tok])
