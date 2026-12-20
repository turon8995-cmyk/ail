import re

from base_syntax import tokenize, split_statements, merge_dotted, split_args
from tools import find_matching

from . import ast as A


IDENT = re.compile(r'[A-Za-z_]\w*')
DOTTED = re.compile(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*')
NUMBER = re.compile(r'\d+\.?\d*')
STRING = re.compile(r'"[^"]*"')

HEADS = {"mode", "int", "float", "string", "list", "train", "&", "@", "{",
         "layer_auto", "def", "return", "print", "input", "len", "if",
         "while", "for", "break", "else", "import", "save"}
CALL_EXCLUDE = HEADS | {"while", "if", "def", "return", "len", "print", "input"}


class CompileError(Exception):
    def __init__(self, msg, tokens=None):
        self.tokens = tokens
        super().__init__(msg + (f"  <- {tokens}" if tokens is not None else ""))


def compile_source(text):
    stmts = split_statements(tokenize(text))
    out = []
    for raw in stmts:
        if not raw:
            continue
        st = merge_dotted(raw)
        out.append(parse_stmt(st))
    prog = A.Program(out)
    _attach_decorators(prog.stmts, {"pending": None})
    return prog


def _deco_tuple(decorator):
    if decorator is None:
        return None
    return ("@@", decorator.name) if decorator.double else ("@", decorator.name)


def _attach_decorators(stmts, state):
    for stmt in stmts:
        if isinstance(stmt, A.Decorator):
            state["pending"] = stmt
        elif isinstance(stmt, A.Def):
            stmt.decorator = _deco_tuple(state["pending"])
            state["pending"] = None
        elif isinstance(stmt, A.ClassDef):
            stmt.func.decorator = _deco_tuple(state["pending"])
            state["pending"] = None
        elif isinstance(stmt, A.If):
            _attach_decorators(stmt.then, state)
            if stmt.otherwise:
                _attach_decorators(stmt.otherwise, state)
        elif isinstance(stmt, (A.While, A.For)):
            _attach_decorators(stmt.body, state)


# ---------------- 语句 ----------------
def parse_stmt(st):
    head = st[0]

    if len(st) >= 4 and st[1] == ":" and st[2] == "def":
        return parse_class_def(st)
    if len(st) >= 2 and st[1] == ":":
        return parse_class_member(st)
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

    if head == "mode":
        if len(st) != 2:
            raise CompileError("mode 格式错误", st)
        return A.Mode(st[1])
    if head in ("int", "float", "string", "list"):
        return parse_decl(head, st)
    if head == "train":
        if len(st) < 3:
            raise CompileError("train 声明格式错误", st)
        return A.Decl("train", st[1], A.Str(st[2]))
    if head == "@":
        return parse_decorator(st)
    if head == "&":
        return parse_marker(st)
    if head in ("{", "layer_auto"):
        return parse_layer_block(st)
    if head == "def":
        return parse_def(st)
    if head == "return":
        return A.Return(parse_expr(st[1:]) if len(st) > 1 else None)
    if head == "print":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError("print 格式错误", st)
        inner = st[2:-1]
        return A.Print(parse_expr(inner) if inner else None)
    if head == "input":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError("input 格式错误", st)
        inner = st[2:-1]
        return A.Input(parse_expr(inner) if inner else None)
    if head == "len":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError("len 格式错误", st)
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
        raise CompileError("else 不能单独使用", st)
    if head == "import":
        return parse_import_stmt(st)
    if head == "save":
        if len(st) < 3 or st[1] != "(" or st[-1] != ")":
            raise CompileError("save 格式错误", st)
        return A.Save(parse_expr(st[2:-1]))

    raise CompileError(f"无法识别的语句: {st}")


def parse_decl(kind, st):
    if len(st) < 3:
        raise CompileError(f"{kind} 声明格式错误", st)
    name, raw = st[1], st[2]
    if not IDENT.fullmatch(name):
        raise CompileError(f"非法变量名: {name}", st)
    if kind == "string":
        if not STRING.fullmatch(raw):
            raise CompileError("string 声明的值必须是字符串", st)
        return A.Decl(kind, name, A.Str(raw[1:-1]))
    if kind == "list":
        return A.Decl(kind, name, parse_expr(st[2:]))
    if kind == "int":
        try:
            value = int(float(raw))
        except ValueError:
            raise CompileError("int 声明的值不是数字", st)
        return A.Decl(kind, name, A.Num(raw, float(value)))
    try:
        value = float(raw)
    except ValueError:
        raise CompileError("float 声明的值不是数字", st)
    return A.Decl(kind, name, A.Num(raw, value))


def parse_class_member(st):
    if len(st) < 5:
        raise CompileError("类成员声明太短", st)
    cls, kind, member, raw = st[0], st[2], st[3], st[4]
    if kind == "train":
        return A.ClassMember(cls, "train", member, A.Str(raw))
    if kind == "int":
        try:
            return A.ClassMember(cls, "int", member, A.Num(raw, float(int(float(raw)))))
        except ValueError:
            raise CompileError("类 int 成员的值不是数字", st)
    if kind == "float":
        try:
            return A.ClassMember(cls, "float", member, A.Num(raw, float(raw)))
        except ValueError:
            raise CompileError("类 float 成员的值不是数字", st)
    if kind == "string":
        if not STRING.fullmatch(raw):
            raise CompileError("类 string 成员的值必须是字符串", st)
        return A.ClassMember(cls, "string", member, A.Str(raw[1:-1]))
    raise CompileError(f"未知的类成员类型: {kind}", st)


def parse_class_def(st):
    if len(st) < 4:
        raise CompileError("类函数定义不完整", st)
    cls, name = st[0], st[3]
    func_body = st[2:]                      
    params = parse_params(func_body)
    brace = func_body.index("{")
    body_tokens = func_body[brace + 1:-1]
    fn = A.Def(name, params, parse_block(body_tokens), owner=cls)
    return A.ClassDef(cls, fn)


def parse_def(st):
    if len(st) < 3:
        raise CompileError("def 定义不完整", st)
    name = st[1]
    params = parse_params(st)
    brace = st.index("{")
    body_tokens = st[brace + 1:-1]
    return A.Def(name, params, parse_block(body_tokens))


def parse_params(tokens):
    paren = [i for i, t in enumerate(tokens) if t == "("]
    if not paren:
        raise CompileError("缺少参数列表")
    open_i = paren[0]
    close_i = find_matching(tokens, open_i, "(", ")")
    inner = [t for t in tokens[open_i + 1:close_i] if t != ","]
    for p in inner:
        if not IDENT.fullmatch(p):
            raise CompileError(f"非法参数名: {p}")
    return inner


def parse_index_assign(st):
    end = find_matching(st, 1, "[", "]")
    if end + 1 >= len(st) or st[end + 1] != "=":
        raise CompileError("下标赋值格式错误", st)
    return A.IndexAssign(st[0], parse_expr(st[2:end]),
                         parse_expr(st[end + 2:]))


def parse_member_assign(st):
    if st[1] == ".":
        obj, member = st[0], st[2]
        value = parse_expr(st[4:])
    else:
        parts = st[0].split(".", 1)
        if len(parts) != 2:
            raise CompileError("成员赋值格式错误", st)
        obj, member = parts
        value = parse_expr(st[2:])
    return A.MemberAssign(obj, member, value)


def parse_if(st):
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError("if 缺少 {", st)
    close = find_matching(st, brace, "{", "}")
    cond = parse_expr(st[1:brace])
    then = parse_block(st[brace + 1:close])
    rest = st[close + 1:]
    otherwise = None
    if rest:
        if rest[0] != "else" or len(rest) < 3 or rest[1] != "{":
            raise CompileError("if 之后只能是 else", rest)
        otherwise = parse_block(rest[2:-1])
    return A.If(cond, then, otherwise)


def parse_while(st):
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError("while 缺少 {", st)
    if st[-1] != "}":
        raise CompileError("while 缺少 }", st)
    return A.While(parse_expr(st[1:brace]), parse_block(st[brace + 1:-1]))


def parse_for(st):
    try:
        brace = st.index("{")
    except ValueError:
        raise CompileError("for 缺少 {", st)
    header = st[1:brace]
    if len(header) < 3:
        raise CompileError("for 头部格式错误", st)
    var = header[0]
    if not IDENT.fullmatch(var):
        raise CompileError("for 变量名非法", st)
    return A.For(var, parse_expr(header[1:-1]), parse_expr(header[-1:]),
                 parse_block(st[brace + 1:-1]))


def parse_decorator(st):
    if len(st) == 2:
        return A.Decorator(st[1], False)
    if len(st) == 3 and st[2] == "@":
        return A.Decorator(st[1], True)
    raise CompileError("未知的 @ 修饰", st)


def parse_marker(st):
    if len(st) < 2:
        raise CompileError("& 标记缺少名字", st)
    kind = st[1]
    if kind == "layer_auto":
        name = st[2] if len(st) > 2 else None
        return A.Marker("layer_auto", name)
    # 与解释器一致：&train_main / &train_finish 后面的 token 被忽略
    return A.Marker(kind)


def parse_layer_block(st):
    body = st[1:-1] if st[0] == "{" else st[2:-1]
    rows = []
    if not body:
        raise CompileError("layer 块为空", st)
    i = 0
    while i < len(body):
        a = body[i]
        if i + 2 < len(body) and body[i + 1] == ",":
            b = body[i + 2]
            try:
                rows.append((int(float(a)), int(float(b))))
            except ValueError:
                raise CompileError("layer 行必须是两个整数", st)
            i += 3
        else:
            i += 1
    return A.LayerBlock(rows)


def parse_import_stmt(st):
    if len(st) < 2:
        raise CompileError("import 格式错误", st)
    raw = st[1]
    if not STRING.fullmatch(raw):
        raise CompileError("import 路径必须是字符串", st)
    rel = raw[1:-1]
    namespace = None
    attribute = False
    i = 2
    while i < len(st):
        if st[i] == "as":
            if i + 1 >= len(st):
                raise CompileError("import as 缺少名字", st)
            namespace = st[i + 1]
            i += 2
        elif st[i] == "with" and i + 1 < len(st) and st[i + 1] == "attribute":
            attribute = True
            i += 2
        else:
            raise CompileError("import 未知修饰", st)
    return A.Import(rel, namespace, attribute)


def parse_block(tokens):
    out = []
    for raw in split_statements(tokens):
        if not raw:
            continue
        out.append(parse_stmt(merge_dotted(raw)))
    return out


# ---------------- 表达式 ----------------
def parse_call_sequence(tokens):
    """把合并在一起的多个调用语句拆开：`f() g()` -> [Call, Call]。"""
    p = _ExprParser(tokens)
    exprs = []
    try:
        while not p.at_end():
            node = p.parse_cmp()
            if not isinstance(node, A.Call):
                return None
            exprs.append(node)
    except CompileError:
        return None
    return exprs or None


def parse_expr(tokens):
    if not tokens:
        raise CompileError("空表达式")
    p = _ExprParser(merge_dotted(tokens))
    expr = p.parse_cmp()
    if not p.at_end():
        raise CompileError(f"表达式有多余 token: {p.rest()}")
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
            raise CompileError(f"期望 {tok!r}，实际 {self.peek()!r}")
        return self.take()

    def rest(self):
        return self.t[self.i:]

    # -- 语法 --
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
                idx = self.parse_cmp()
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
            args.append(self.parse_cmp())
            tok = self.peek()
            if tok == ",":
                self.take()
                continue
            if tok == ")":
                self.take()
                return args
            raise CompileError(f"函数参数格式错误: {self.rest()}")

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise CompileError("表达式意外结束")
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
                items.append(self.parse_cmp())
                nxt = self.peek()
                if nxt == ",":
                    self.take()
                    continue
                if nxt == close:
                    self.take()
                    return A.ListLit(items)
                raise CompileError(f"列表/数组格式错误: {self.rest()}")
        if tok == "(":
            self.take()
            inner = self.parse_cmp()
            self.expect(")")
            return A.Paren(inner)
        if DOTTED.fullmatch(tok):
            self.take()
            return A.Name(tok)
        raise CompileError(f"无法解析的 token: {tok!r}")
