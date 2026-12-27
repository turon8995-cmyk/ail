import re
from attributes import pattern, STMT_STARTERS, KEY_SYMBOL

_IDENT = re.compile(r'[A-Za-z_]\w*')
_DOTTED = re.compile(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*')
_STRING = re.compile(r'"[^"]*"')
_NUMBER = re.compile(r'\d+\.?\d*')


def is_ident(t):
    return _IDENT.fullmatch(t) is not None


def is_dotted(t):
    return _DOTTED.fullmatch(t) is not None


def is_string_token(t):
    return _STRING.fullmatch(t) is not None


def is_number_token(t):
    return _NUMBER.fullmatch(t) is not None
_COMMENT = re.compile(r'//[^\n]*')
_TOKEN = re.compile(pattern)
_SCAN = re.compile(r'//[^\n]*|(?:' + pattern + r')')
_PAIRS = {"=": "==", "!": "!=", ">": ">=", "<": "<="}


class Tok(str):
    """带行列号的 token（1 基），str 子类，其余代码无需改动。"""
    def __new__(cls, value, line=0, col=0):
        obj = super().__new__(cls, value)
        obj.line = line
        obj.col = col
        return obj


class Stmt(list):
    """带行列号的语句 token 列表。"""
    def __init__(self, tokens=(), line=None, col=None):
        super().__init__(tokens)
        t0 = self[0] if self else None
        self.line = line if line is not None else getattr(t0, "line", None)
        self.col = col if col is not None else getattr(t0, "col", None)


#切词元
def tokenize(text):
    #去掉 // 注释，同时记录每个 token 在原文本中的行列
    raw = []
    line, line_start, last_pos = 1, 0, 0
    for m in _SCAN.finditer(text):
        tok = m.group(0)
        s, e = m.start(), m.end()
        nl = text.count("\n", last_pos, s)
        if nl:
            line += nl
            line_start = text.rfind("\n", last_pos, s) + 1
        last_pos = e
        if tok.startswith("//"):
            continue
        raw.append(Tok(tok, line, s - line_start + 1))
    out, i, n = [], 0, len(raw)
    while i < n:
        t = raw[i]
        if i + 1 < n and raw[i+1] == "=" and t in _PAIRS:
            out.append(Tok(_PAIRS[t], t.line, t.col))
            i += 2
            continue
        out.append(t)
        i += 1
    return out
#把类token和并
def merge_dotted(tokens):
    if "." not in tokens:
        return tokens
    out, i = [], 0
    n = len(tokens)
    while i < n:
        t = tokens[i]
        if (i + 2 < n and tokens[i+1] == "." and _IDENT.fullmatch(t)
                and _IDENT.fullmatch(tokens[i+2])):
            name = t + "." + tokens[i+2]
            i += 3
            while (i + 1 < n and tokens[i] == "."
                   and _IDENT.fullmatch(tokens[i+1])):
                name += "." + tokens[i+1]
                i += 2
            out.append(Tok(name, getattr(t, "line", 0), getattr(t, "col", 0)))
        else:
            out.append(tokens[i])
            i += 1
    if isinstance(tokens, Stmt):
        return Stmt(out, tokens.line, tokens.col)
    return out
#后面有:
def has_symbol_after_head(stmt,symbol):
    return len(stmt) >= 2 and stmt[1] == symbol
#返回:的下标
def symbol_index(stmt):
    try:
        return stmt.index(":")
    except ValueError:
        return -1
#以token为基础，再加一层[]
def _is_decorator_stmt(cur):
    """判断 cur 是否已经是一条完整的装饰器语句：>a> / >a / a>。"""
    if not cur:
        return False
    if len(cur) == 3 and cur[0] == ">" and cur[2] == ">" and is_ident(cur[1]):
        return True
    if len(cur) == 2 and cur[0] == ">" and is_ident(cur[1]):
        return True
    if len(cur) == 2 and is_ident(cur[0]) and cur[1] == ">":
        return True
    return False


def split_statements(tokens):
    stmts, cur = [], []
    depth = 0
    paren = 0
    i = 0
    while i < len(tokens):
        t = tokens[i]

        prev_is_colon = i > 0 and tokens[i-1] == ":"
        is_at_end = (t == "@" and len(cur) >= 2
                     and cur[-1] not in ("@", "&")
                     and is_ident(cur[-1]))
        prev_is_close_brace = i > 0 and tokens[i-1] == "}"
        prev_is_close_paren = i > 0 and tokens[i-1] == ")"
        prev_is_amp   = i > 0 and tokens[i-1] == "&"
        prev_is_def   = i > 0 and tokens[i-1] == "def"
        prev_is_mode  = i > 0 and tokens[i-1] == "mode"
        prev_is_as    = i > 0 and tokens[i-1] == "as"
        prev_is_eq    = i > 0 and tokens[i-1] == "="
        prev_is_lead  = (prev_is_mode or prev_is_as or prev_is_eq
                         or prev_is_amp or prev_is_def)
        in_marker = (cur and cur[0] in KEY_SYMBOL and len(cur) == 2
                     and cur[1] == "layer_auto" and t != "{")
        marker_done = (cur and cur[0] in KEY_SYMBOL and len(cur) >= 2
                       and t == "{" and cur[1] == "layer_auto")
        layer_block = (cur and cur[0] == "layer_auto" and t == "{")
        marker_full = (cur and cur[0] in KEY_SYMBOL and len(cur) >= 3
                       and cur[1] == "layer_auto" and t == "layer_auto")

        prev_line = getattr(tokens[i-1], "line", 0) if i > 0 else 0
        cur_line = getattr(cur[-1], "line", 0) if cur else 0
        cur_is_deco = bool(cur) and _is_decorator_stmt(cur)
        adjacent_close = (len(cur) == 2 and cur[0] == ">" and t == ">"
                          and getattr(t, "line", 0) == cur_line
                          and getattr(t, "col", 0) == getattr(cur[-1], "col", 0) + len(cur[-1]))
        new_line_decorator = (
            cur_is_deco and not adjacent_close
            and ((t == ">" and (len(cur) == 3 or cur[-1] == ">"))
                 or (getattr(t, "line", 0) > cur_line and cur_line)))
        if (len(cur) == 2 and cur[0] == ">" and t == ">"
                and getattr(t, "line", 0) == cur_line and not adjacent_close):
            new_line_decorator = True
        amp_allowed_cur = (
            cur and cur[-1] not in (":", ".")
            and not (cur[0] == "signal")
            and not (cur[0] in KEY_SYMBOL and len(cur) >= 2
                     and cur[1] in ("layer_auto", "train_main", "train_finish"))
        )
        # 换行开始新语句：上一条语句已经写完、当前 token 不是续行符号。
        # 之前这里只认得关键字开头，导致 `x = 1` 换行后的裸调用 `callback()`
        # 会被粘进上一条语句（try 的 case 体里必然踩到）。
        prev_tok = tokens[i - 1] if i > 0 else None
        cont_end = {"=", "+", "-", "*", "/", "%", ".", ":", ",", "(", "[",
                    "and", "or", "not", "==", "!=", ">=", "<=", ">", "<",
                    "as", "mode", "&", "def", "with", "new", "run", "id",
                    "get"}
        cont_start = {"and", "or", "not", "+", "-", "*", "/", "%", ".", ":",
                      ",", ")", "]", "}", "==", "!=", ">=", "<=", ">", "<",
                      "{", "else", "elif", "as", "with", "new", "run", "id",
                      "get"}
        new_line_stmt = (
            bool(cur) and not cur_is_deco and not in_marker
            and prev_tok is not None
            and getattr(t, "line", 0) > getattr(prev_tok, "line", 0)
            and prev_tok not in cont_end and t not in cont_start
        )
        is_starter = False
        if depth == 0 and paren == 0:
            if marker_done or marker_full or new_line_decorator:
                is_starter = True
            elif new_line_stmt:
                is_starter = True
            elif (t == "-" and cur and getattr(t, "line", 0) > cur_line
                  and i + 1 < len(tokens) and is_ident(tokens[i + 1])):
                is_starter = True
            elif not prev_is_lead and not in_marker:
                next_is_brace = (i + 1 < len(tokens) and tokens[i+1] == "{")
                if not (t == "layer_auto" and next_is_brace):
                    if (t == ">"
                            and ((prev_is_close_brace or prev_is_close_paren)
                                 and cur and not _is_decorator_stmt(cur))
                            and getattr(t, "line", 0) > getattr(tokens[i-1], "line", 0)):
                        is_starter = True
                    else:
                        is_starter = (
                        (t in STMT_STARTERS and cur and not prev_is_colon) or
                        (t in KEY_SYMBOL and amp_allowed_cur and not is_at_end) or
                        (i + 1 < len(tokens) and tokens[i+1] == ":" and cur) or
                        (i + 1 < len(tokens) and tokens[i+1] == "=" and cur and
                         is_ident(t) and
                         not (i > 0 and tokens[i-1] == ".") and
                         (i == 0 or tokens[i-1] not in
                          ("+", "-", "*", "/", "(", ",", "<", ">", "!", "=", "or", "and", "not",
                           "if", "while", "bool")) and
                         cur[0] not in ("if", "while", "bool")) or
                        (prev_is_close_paren and is_ident(t) and cur
                         and t not in ("and", "or", "not")
                         and not (i + 1 < len(tokens) and tokens[i+1] == "(")) or
                        (i > 0 and tokens[i-1] == "]" and cur and is_ident(t)
                         and t not in ("and", "or", "not")) or
                        (prev_is_close_brace and is_ident(t) and cur
                         and t not in ("else", "elif", "and", "or", "not"))
                        )
        if is_starter:
            stmts.append(Stmt(cur)); cur = []

        if t == "{":
            depth += 1
        elif t == "}":
            depth = max(depth - 1, 0)

        if t == "(":
            paren += 1
        elif t == ")":
            paren = max(paren - 1, 0)

        cur.append(t)
        i += 1
    if cur:
        stmts.append(Stmt(cur))
    return stmts
def split_args(tokens):
    args, cur = [], []
    depth = 0
    for t in tokens:
        if t in ("(", "{", "["):
            depth += 1
        elif t in (")", "}", "]"):
            depth -= 1
        if t == "," and depth == 0:
            args.append(cur); cur = []
        else:
            cur.append(t)
    if cur:
        args.append(cur)
    return args