import re
import sys
from attributes import *
from base_syntax import merge_dotted, split_statements,split_args
from tools import *
from runtime import register, execute, run_stmt
from py_import import call_python
from nn.nn_state import *
from ail_errors import err
import ail_core as core
import attributes as pa

_STRING_FULL = re.compile(r'"[^"]*"')
_NUMBER_FULL = re.compile(r'\d+\.?\d*')
_DOTTED_FULL = re.compile(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*')
_IDENT_FULL = re.compile(r'[A-Za-z_]\w*')

#算
def num(nums):
    token = nums[:]

    def two(t):
        i = 0
        while i < len(t):
            if t[i] in ("+", "-") and 0 < i < len(t) - 1:
                a = float(t[i-1]); b = float(t[i+1])
                r = a + b if t[i] == "+" else a - b
                t[i-1:i+2] = [str(r)]
                i = max(i - 1, 0)
            else:
                i += 1
        return t

    def one(t):
        i = 0
        while i < len(t):
            if t[i] in ("*", "/") and 0 < i < len(t) - 1:
                a = float(t[i-1]); b = float(t[i+1])
                if t[i] == "/" and b == 0:
                    raise ZeroDivisionError(err("E020"))
                r = a * b if t[i] == "*" else a / b
                t[i-1:i+2] = [str(r)]
                i = max(i - 1, 0)
            else:
                i += 1
        return two(t)

    stack, i = [], 0
    while i < len(token):
        if token[i] == "(":
            stack.append(i); i += 1
        elif token[i] == ")":
            if not stack:
                raise SyntaxError(err("E021"))
            left = stack.pop()
            inner = token[left+1:i]
            token[left:i+1] = one(inner)
            i = left + 1
        else:
            i += 1
    if stack:
        raise SyntaxError(err("E022"))
    return one(token)
#是字符串
def is_string_token(t):
    return _STRING_FULL.fullmatch(t) is not None
#字符串操作
def eval_string(tokens):
    parts = []
    for t in tokens:
        if t == "+":
            continue
        if is_string_token(t):
            parts.append(t[1:-1])
        elif _NUMBER_FULL.fullmatch(t):
            parts.append(t)
        else:
            v = get_value(TYPE_dictionary, t)
            if v is None:
                raise NameError(err("E023", name=t))
            parts.append(str(v))
    return "".join(parts)

def literal(tokens):
    open_ch, close_ch = ("[", "]") if tokens[0] == "[" else ("{", "}")
    if tokens[-1] != close_ch:
        raise SyntaxError(err("E024", tokens=tokens))
    inner = tokens[1:-1]
    if not inner:
        return []
    return [eval_expr(part) for part in split_args(inner)]

def _eval_index(tokens):
    from tools import find_matching
    i = 0
    while i < len(tokens):
        if tokens[i] == "[":
            if i == 0 or _DOTTED_FULL.fullmatch(tokens[i-1]) is None:
                if i > 0 and tokens[i-1].startswith("@inst"):
                    i += 1
                    continue
                raise TypeError(err("E026", name=tokens[i-1] if i else "[", tokens=tokens))
            end = find_matching(tokens, i, "[", "]")
            name = tokens[i-1]
            index = eval_expr(tokens[i+1:end])
            value = get_value(TYPE_dictionary, name)
            if isinstance(value, str) and value.startswith("@inst") and value[5:].isdigit():
                value = pa.INSTANCE_STORE.get(int(value[5:]))
            if not isinstance(value, (list, str, dict)):
                raise TypeError(err("E026", name=name, tokens=tokens))
            try:
                if isinstance(value, dict):
                    item = value[index] if index in value else value[str(index)]
                else:
                    item = value[int(float(index))]
            except (IndexError, KeyError):
                raise IndexError(err("E027", name=name, index=index))
            tokens = tokens[:i-1] + _value_token(item) + tokens[end+1:]
            i = 0
            continue
        i += 1
    return tokens


def _value_token(value):
    if isinstance(value, str):
        return ['"' + value + '"']
    if isinstance(value, list):
        return ["["] + _list_tokens(value)[1:-1] + ["]"]
    return [str(value)]


def _list_tokens(items):
    out = []
    for i, x in enumerate(items):
        if i:
            out.append(",")
        out.extend(_value_token(x))
    return out


def _tk_loaded():
    return any(getattr(p, "name", None) == "tk" for p in core.PACKAGES.values())


def _result_tokens(result):
    if isinstance(result, str):
        return ['"' + result + '"']
    if isinstance(result, list) and all(
            isinstance(x, (int, float, str)) for x in result):
        return _list_tokens(result)
    if isinstance(result, (int, float, bool, type(None))):
        return [str(result)]
    pa.INSTANCE_STORE[id(result)] = result
    return [f"@inst{id(result)}"]


def _py_member(obj, member):
    if isinstance(obj, (core.AilInstance, core.AilClass)):
        return core.get_attr(obj, member)
    if isinstance(obj, dict) and member in obj:
        entry = obj[member]
        if isinstance(entry, dict) and "value" in entry:
            return entry["value"]
        return entry
    try:
        return getattr(obj, member)
    except AttributeError:
        raise NameError(err("E045", value=member))


def _call_py_member(obj, member, args):
    if isinstance(obj, (core.AilInstance, core.AilClass)):
        fn = core.find_func(obj, member)
        if fn is None:
            raise NameError(err("E048", name=member))
        return _call_entry(fn, args, member, instance_ctx=obj)
    if isinstance(obj, dict) and member in obj and callable(obj[member]):
        return obj[member](*args)
    try:
        attr = getattr(obj, member)
    except AttributeError:
        raise NameError(err("E048", name=member))
    if not callable(attr):
        return attr
    return attr(*args)


def _eval_postfix(tokens):
    from tools import find_matching
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if (isinstance(tok, str) and tok.startswith("@inst")
                and tok[5:].isdigit()):
            obj = pa.INSTANCE_STORE.get(int(tok[5:]))
            if (i + 3 < len(tokens) and tokens[i+1] == "."
                    and _IDENT_FULL.fullmatch(tokens[i+2] or "")
                    and tokens[i+3] == "("):
                end = find_matching(tokens, i+3, "(", ")")
                args = [_call_arg(a) for a in split_args(list(tokens[i+4:end]))]
                result = _call_py_member(obj, tokens[i+2], args)
                tokens = tokens[:i] + _result_tokens(result) + tokens[end+1:]
                i = 0
                continue
            if (i + 2 < len(tokens) and tokens[i+1] == "."
                    and _IDENT_FULL.fullmatch(tokens[i+2] or "")):
                result = _py_member(obj, tokens[i+2])
                tokens = tokens[:i] + _result_tokens(result) + tokens[i+3:]
                i = 0
                continue
            if i + 1 < len(tokens) and tokens[i+1] == "[":
                end = find_matching(tokens, i+1, "[", "]")
                index = eval_expr(list(tokens[i+2:end]))
                try:
                    if isinstance(obj, dict):
                        item = obj[index] if index in obj else obj[str(index)]
                    else:
                        item = obj[int(float(index))]
                except (IndexError, KeyError):
                    raise IndexError(err("E027", name=tok, index=index))
                tokens = tokens[:i] + _result_tokens(item) + tokens[end+1:]
                i = 0
                continue
        i += 1
    return tokens


def _is_callable_name(name):
    if name in FUNCTION_dictionary or name in BUILTIN_FUNCTIONS:
        return True
    if name in ("get", "set") and _tk_loaded():
        return True
    if name == "callback":
        return True
    if name.endswith(".init") or callable_method(name):
        return True
    if name in core.CLASSES or name in core.COLLECTIONS:
        return True
    if "." in name:
        head, method = name.rsplit(".", 1)
        if method in ("run", "get", "id", "with", "new"):
            return True
        if head in core.CLASSES or head in core.COLLECTIONS:
            return True
        if core.collection_func(head, method) is not None or core.find_func(
                core.get_class(head), method) is not None:
            return True
        obj = core.get_instance(head)
        if obj is not None and core.find_func(obj, method) is not None:
            return True
    cur = core.current_instance()
    if cur is not None and core.find_func(cur, name) is not None:
        return True
    pkg = core.current_package()
    if pkg is not None and name in pkg.funcs:
        return True
    if "." in name:
        head, _method = name.rsplit(".", 1)
        if head in core.PACKAGES:
            return True
        if pkg is not None and head in pkg.funcs and _method in pkg.funcs:
            return True
        if cur is not None and core.find_func(cur, head) is not None:
            return True
        coll = core.current_collection()
        if coll and core.collection_func(coll, head) is not None:
            return True
    return False


def _eval_amp_expr(tokens):
    """表达式里的 &：&类 / &实例 / &类.run() / &实例.get(...) 等。"""
    import ail_scene
    toks = list(tokens)
    if not toks:
        raise SyntaxError(err("E007", stmt="&"))
    first = toks[0]
    parts = first.split(".")
    base = parts[0]
    rest = toks[1:]
    methods = [(m, None) for m in parts[1:]]
    i = 0
    while i < len(rest):
        t = rest[i]
        if t == "(":
            end = find_matching(rest, i, "(", ")")
            args = split_args(rest[i + 1:end])
            vals = [_call_arg(a) for a in args]
            if methods and methods[-1][1] is None:
                methods[-1] = (methods[-1][0], vals)
            else:
                methods.append(("__call__", vals))
            i = end + 1
        elif t == ".":
            if i + 1 < len(rest):
                methods.append((rest[i + 1], None))
                i += 2
            else:
                i += 1
        else:
            i += 1
    obj = None
    if base in core.CLASSES:
        cls = core.CLASSES[base]
        obj = cls.instances.get(cls.latest_id) if cls.latest_id is not None else cls
    if obj is None:
        obj = get_value(TYPE_dictionary, base)
    if obj is None:
        if base == "exit":
            return ail_scene.run_exit_statement([], terminate=False)
        raise NameError(err("E006", name=base))
    for m, vals in methods:
        if m is None:
            continue
        if m == "run":
            inst = obj
            if isinstance(inst, core.AilClass):
                inst = inst.instances.get(inst.latest_id)
            return ail_scene._run_instance(inst, None)
        if m == "get":
            return vals[0] if vals else obj
        if m == "with":
            if vals and isinstance(obj, (core.AilClass, core.AilInstance)):
                obj.parent = vals[0]
            continue
        if m == "id":
            continue
        if m == "new":
            if isinstance(obj, core.AilClass):
                obj = core.ensure_instance(obj, vals[0] if vals and isinstance(vals[0], (int, float)) else 0)
                continue
        if m == "__call__":
            if isinstance(obj, core.AilClass):
                if vals and isinstance(vals[0], (int, float)):
                    obj = core.ensure_instance(obj, int(vals[0]))
                else:
                    obj = core.ensure_instance(obj, obj.latest_id if obj.latest_id is not None else 0)
            continue
        if isinstance(obj, (core.AilInstance, core.AilClass)):
            f = core.find_func(obj, m)
            if f is not None:
                obj = call_function(f"{base}.{m}", vals or [])
                continue
            e = core.find_member(obj, m)
            if e is not None:
                obj = e.get("value")
                continue
        if m in ("i", "add"):
            obj = call_function(f"{base}.{m}", vals or [])
            continue
    return obj


def eval_expr(tokens):
    tokens = merge_dotted(tokens)
    if not tokens:
        raise SyntaxError(err("E028"))

    if tokens[0] == "&":
        return _eval_amp_expr(tokens[1:])

    if len(tokens) == 2 and tokens[0] == "-":
        return -eval_expr(tokens[1:])
    if len(tokens) == 2 and tokens[0] == "+":
        return eval_expr(tokens[1:])

    tokens = _eval_index(tokens)

    while True:
        found = False
        i = 0
        changed = False
        while i < len(tokens):
            if (i + 1 < len(tokens) and tokens[i+1] == "("
                    and _DOTTED_FULL.fullmatch(tokens[i]) is not None
                    and _is_callable_name(tokens[i])):
                # 找配对 )
                depth = 0
                j = i + 1
                while j < len(tokens):
                    if tokens[j] == "(":
                        depth += 1
                    elif tokens[j] == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                if depth != 0:
                    raise SyntaxError(err("E029", tokens=tokens))

                arg_tokens = tokens[i+2:j]
                args = split_args(arg_tokens)
                arg_values = [_call_arg(a) for a in args]
                if (tokens[i] in BUILTIN_FUNCTIONS and tokens[i] not in FUNCTION_dictionary
                        and not (tokens[i] in ("get", "set") and _tk_loaded())):
                    result = BUILTIN_FUNCTIONS[tokens[i]](*arg_values)
                else:
                    result = call_function(tokens[i], arg_values)

                before = tokens[:]
                if isinstance(result, str):
                    tokens = tokens[:i] + ['"' + result + '"'] + tokens[j+1:]
                elif isinstance(result, list) and all(
                        isinstance(x, (int, float, str)) for x in result):
                    tokens = tokens[:i] + _list_tokens(result) + tokens[j+1:]
                elif isinstance(result, (list, dict)) or not isinstance(
                        result, (int, float, bool, type(None))):
                    pa.INSTANCE_STORE[id(result)] = result
                    tokens = tokens[:i] + [f"@inst{id(result)}"] + tokens[j+1:]
                else:
                    tokens = tokens[:i] + [str(result)] + tokens[j+1:]
                if tokens == before:
                    raise SyntaxError(err("E030", tokens=tokens))
                found = True
                break
            else:
                i += 1
        if not found:
            break

    tokens = _eval_postfix(tokens)
    tokens = resolve_expr(tokens)

    if len(tokens) == 1 and tokens[0].startswith("@inst"):
        return pa.INSTANCE_STORE.get(int(tokens[0][5:]))
    if len(tokens) == 1 and tokens[0] == "None":
        return None
    if len(tokens) == 1 and tokens[0] == "True":
        return True
    if len(tokens) == 1 and tokens[0] == "False":
        return False

    if tokens and (tokens[0] == "[" or tokens[0] == "{"):
        return literal(tokens)

    if any(is_string_token(t) for t in tokens):
        return eval_string(tokens)

    # 单个未解析的标识符就是未定义变量（与编译版 ailrt 的 E023 对齐）
    if len(tokens) == 1 and _DOTTED_FULL.fullmatch(tokens[0]):
        raise NameError(err("E023", name=tokens[0]))

    result = num(tokens)
    if not result:
        raise SyntaxError(err("E030", tokens=tokens))
    try:
        return float(result[0])
    except ValueError:
        raise SyntaxError(err("E030", tokens=tokens))
def _cmp_value(tokens):
    tokens = [t for t in tokens if t]
    if not tokens:
        raise SyntaxError(err("E031"))
    return eval_expr(tokens)


def _split_condition_word(tokens, word):
    out, cur, depth = [], [], 0
    for t in tokens:
        if t in ("(", "[", "{"):
            depth += 1
        elif t in (")", "]", "}"):
            depth -= 1
        if t == word and depth == 0:
            out.append(cur)
            cur = []
        else:
            cur.append(t)
    out.append(cur)
    return out


def _cmp_equal(left, right):
    if isinstance(left, str) or isinstance(right, str):
        return left == right
    if isinstance(left, (list, tuple, dict)) or isinstance(right, (list, tuple, dict)):
        return left == right
    if left is None or right is None:
        return left is right
    return float(left) == float(right)


def eval_condition(tokens):
    tokens = merge_dotted(tokens)
    while tokens and tokens[0] == "(" and _matching_outer_paren(tokens):
        tokens = tokens[1:-1]
    # 简写 left = 9 or 8 必须先在 or 拆分前处理
    if "=" in tokens and not any(op in tokens for op in ("==", "!=", ">=", "<=")):
        i = tokens.index("=")
        left = tokens[:i]
        right = tokens[i + 1:]
        lv = _cmp_value(left)
        opts = _split_condition_word(right, "or")
        for opt in opts:
            if not opt:
                continue
            rv = _cmp_value(opt)
            if _cmp_equal(lv, rv):
                return True
        return False
    # or / and / not
    parts = _split_condition_word(tokens, "or")
    if len(parts) > 1:
        return any(eval_condition(p) for p in parts)
    parts = _split_condition_word(tokens, "and")
    if len(parts) > 1:
        return all(eval_condition(p) for p in parts)
    if tokens and tokens[0] == "not":
        return not eval_condition(tokens[1:])

    for op in ("==", "!=", ">=", "<=", ">", "<"):
        if op in tokens:
            i = tokens.index(op)
            left = _cmp_value(tokens[:i])
            right = _cmp_value(tokens[i+1:])
            if op in (">", "<", ">=", "<="):
                if isinstance(left, str) or isinstance(right, str):
                    if not (isinstance(left, str) and isinstance(right, str)):
                        raise SyntaxError(err("E032", tokens=tokens))
                else:
                    left, right = float(left), float(right)
            if op == ">":
                return left > right
            if op == "<":
                return left < right
            if op == ">=":
                return left >= right
            if op == "<=":
                return left <= right
            if op == "==":
                return left == right
            return left != right

    value = _cmp_value(tokens)
    if isinstance(value, str):
        return bool(value)
    return bool(value)


def _matching_outer_paren(tokens):
    if not tokens or tokens[0] != "(" or tokens[-1] != ")":
        return False
    depth = 0
    for i, t in enumerate(tokens):
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
            if depth == 0 and i != len(tokens) - 1:
                return False
    return depth == 0
#语法
@register("len")
def handle_len(stmt):
    if len(stmt) < 3 or stmt[1] != "(" or stmt[-1] != ")":
        raise SyntaxError(err("E033", stmt=stmt))
    inner = stmt[2:-1]
    if any(is_string_token(t) for t in inner):
        s = eval_string(inner)
    else:
        s = str(num(resolve_expr(inner))[0])
    return None
def _handle_decl(stmt):
    if len(stmt) < 3:
        raise SyntaxError(err("E033", stmt=stmt))
    head = stmt[0]
    name = stmt[1]
    rhs = merge_dotted(stmt[2:])
    if head == "int":
        TYPE_dictionary['int'][name] = int(float(eval_expr(rhs)))
    elif head == "float":
        TYPE_dictionary['float'][name] = float(eval_expr(rhs))
    elif head == "string":
        if len(rhs) == 1 and is_string_token(rhs[0]):
            value = rhs[0].strip('"')
        else:
            v = eval_expr(rhs)
            value = v if isinstance(v, str) else str(v)
        TYPE_dictionary['string'][name] = value
    elif head == "list":
        if rhs and rhs[0] in ("[", "{"):
            value = literal(rhs)
        else:
            value = eval_expr(rhs)
        _bind_name(name, value)
    elif head == "dict":
        if rhs and rhs[0] == "option":
            rhs = rhs[1:]
        value = eval_expr(rhs)
        if isinstance(value, str) and value.startswith("@inst") and value[5:].isdigit():
            value = pa.INSTANCE_STORE.get(int(value[5:]))
        if not isinstance(value, dict) and hasattr(value, "option_dict"):
            value = value.option_dict()
        elif not isinstance(value, dict) and hasattr(value, "value"):
            value = value.value
        _bind_name(name, value)
    return None


def _bind_name(name, value):
    for _typ, table in TYPE_dictionary.items():
        if name in table:
            table[name] = value
            return
    TYPE_dictionary['dict'][name] = value
for _t in ("int", "float", "string","list", "dict"):
    register(_t)(_handle_decl)
@register("else")
def handle_else(stmt):
    raise SyntaxError(err("E034", stmt=stmt))
@register("if")
def handle_if(stmt):
    brace = stmt.index("{")
    cond_tokens = stmt[1:brace]
    close = find_matching(stmt, brace, "{", "}")
    body_tokens = stmt[brace+1:close]
    rest = stmt[close+1:]

    if eval_condition(cond_tokens):
        return _run_block(body_tokens)
    return _run_else(rest)


def _run_else(rest):
    if not rest:
        return None
    if rest[0] != "else":
        raise SyntaxError(err("E035", rest=rest))
    if len(rest) < 3 or rest[1] != "{":
        raise SyntaxError(err("E036", rest=rest))
    return _run_block(rest[2:-1])


_BLOCK_CACHE = {}


def _prepare_block(tokens):
    key = tuple(tokens)
    hit = _BLOCK_CACHE.get(key)
    if hit is None:
        hit = split_statements(tokens)
        _BLOCK_CACHE[key] = hit
    return hit


def _run_prepared(stmts):
    from runtime import run_stmt
    for sub in stmts:
        r = run_stmt(sub)
        if r is not None:
            return r
    return None


def _run_block(tokens):
    return _run_prepared(_prepare_block(tokens))
@register("for")
def handle_for(stmt):
    brace = stmt.index("{")
    header = stmt[1:brace]
    if len(header) < 3:
        raise SyntaxError(err("E037", stmt=stmt))
    var = header[0]
    start = eval_expr(header[1:-1])
    end = eval_expr(header[-1:])
    body = stmt[brace+1:-1]
    body_stmts = _prepare_block(body)

    i = int(float(start))
    while i < int(float(end)):
        _bind_number(var, float(i))
        r = _run_prepared(body_stmts)
        if r is BREAK_SIGNAL:
            break
        if r is not None:
            return r
        i += 1
    return None


class _Break:
    def __repr__(self):
        return "<break>"


BREAK_SIGNAL = _Break()


def _bind_number(name, value):
    for table in TYPE_dictionary.values():
        if name in table:
            table[name] = value
            return
    TYPE_dictionary['int'][name] = value
@register("break")
def handle_break(stmt):
    return BREAK_SIGNAL
@register("while")
def handle_while(stmt):
    brace = stmt.index("{")
    cond_tokens = stmt[1:brace]
    body_tokens = stmt[brace+1:-1]

    body_stmts = _prepare_block(body_tokens)   

    while eval_condition(cond_tokens):
        r = _run_prepared(body_stmts)         
        if r is BREAK_SIGNAL:
            break
        if r is not None:
            return r
    return None
@register("print")
def handle_print(stmt):
    if len(stmt) < 3 or stmt[1] != "(" or stmt[-1] != ")":
        raise SyntaxError(err("E038", stmt=stmt))
    expr = stmt[2:-1]
    if not expr:
        sys.stdout.write("\n")
        return None
    value = eval_expr(expr)
    sys.stdout.write(_show(value) + "\n")
    return None


def _show(value):
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_show(x) for x in value) + "]"
    if hasattr(value, "__dict__") and not isinstance(value, type):
        return "<" + type(value).__name__ + ">"
    return str(value)
@register("input")
def handle_input(stmt):
    if len(stmt) < 3 or stmt[1] != "(" or stmt[-1] != ")":
        raise SyntaxError(err("E039", stmt=stmt))
    expr = stmt[2:-1]
    value = BUILTIN_FUNCTIONS["input"]() if not expr else eval_expr(expr)
    return value
@register("__class_member__")
def handle_class_member(stmt):
    if len(stmt) < 5:
        raise SyntaxError(err("E040", stmt=stmt))
    class_name, typ, member, raw = stmt[0], stmt[2], stmt[3], stmt[4]
    if typ == "int":
        value = int(float(raw))
    elif typ == "train":
        TRAIN_class.setdefault(class_name, {})[member] = {
            "value": raw,
        }
        return None
    elif typ == "float":
        value = float(raw)
    elif typ == "string":
        value = raw.strip('"')
    else:
        raise SyntaxError(err("E041", typ=typ))
    CLASS_dictionary.setdefault(class_name, {})[member] = {
        "type": typ, "value": value,
    }
    return None
@register("__class_def__")
def handle_class_def(stmt):
    class_name = stmt[0]
    body = stmt[2:]
    paren = extract_groups(body, "(", ")")
    if not paren:
        raise SyntaxError(err("E042", stmt=stmt))
    _, _, params_tokens = paren[0]
    params = [p for p in params_tokens if p != ","]

    braces = extract_groups(body, "{", "}")
    if not braces:
        raise SyntaxError(err("E043", stmt=stmt))
    _, _, func_body = braces[-1]

    name = stmt[3]
    FUNCTION_dictionary[class_name + "." + name] = {
        "params": params,
        "body": func_body,
        "decorator": None,
        "owner": class_name,
    }
    CLASS_dictionary.setdefault(class_name, {})[name] = {
        "type": "def", "value": FUNCTION_dictionary[class_name + "." + name],
    }
    return None


def instance_of(class_name):
    if class_name not in CLASS_dictionary:
        raise NameError(err("E044", name=class_name))
    out = {}
    for member, entry in CLASS_dictionary[class_name].items():
        if entry.get("type") == "def":
            continue
        value = entry.get("value")
        out[member] = {"type": entry.get("type"), "value": value}
    return out
@register("__assign__")
def handle_assign(stmt):
    name = stmt[0]
    expr = merge_dotted(stmt[2:])
    if expr and all(is_string_token(t) or t == "+" for t in expr):
        value = eval_string(expr)
    elif expr and expr[0] in ("[", "{"):
        value = literal(expr)
    elif (len(expr) >= 3 and expr[-1] == ")" and expr[-2] == "("
          and expr[0].endswith(".init")):
        value = instance_of(expr[0][:-5])
    else:
        value = eval_expr(expr)
    if isinstance(value, dict) and any(
            isinstance(v, dict) and "value" in v for v in value.values()):
        pa.INSTANCE_STORE[id(value)] = value
        value = f"@inst{id(value)}"
    if name in core.BOOLS:
        core.set_bool(name, bool(value))
        return None
    pkg = core.current_package()
    if pkg is not None and name in pkg.values:
        pkg.values[name] = value
        return None
    for typ, table in TYPE_dictionary.items():
        if name in table:
            table[name] = value
            return None
    TYPE_dictionary['int'][name] = value
    return None
@register("__member_assign__")
def handle_member_assign(stmt):
    if stmt[1] == ".":
        obj, member = stmt[0], stmt[2]
        value = eval_expr(stmt[4:])
    else:
        obj, member = stmt[0].split(".", 1)
        value = eval_expr(stmt[2:])
    inst = get_value(TYPE_dictionary, obj)
    if isinstance(inst, str) and inst.startswith("@inst") and inst[5:].isdigit():
        inst = pa.INSTANCE_STORE.get(int(inst[5:]))
    if isinstance(inst, (core.AilInstance, core.AilClass)):
        core.set_attr(inst, member, value)
        return None
    if obj in core.CLASSES and core.CLASSES[obj] is not None:
        core.set_attr(core.CLASSES[obj], member, value)
        return None
    if obj in core.COLLECTIONS:
        core.set_attr(obj, member, value)
        return None
    if isinstance(inst, dict) and member in inst:
        if isinstance(inst[member], dict) and "value" in inst[member]:
            inst[member]["value"] = value
            return None
    if isinstance(inst, dict):
        inst[member] = {"type": "any", "value": value}
        return None
    if obj in CLASS_dictionary and member in CLASS_dictionary[obj]:
        CLASS_dictionary[obj][member]["value"] = value
        return None
    raise NameError(err("E045", value=stmt))
@register("__index_assign__")
def handle_index_assign(stmt):
    from tools import find_matching
    name = stmt[0]
    end = find_matching(stmt, 1, "[", "]")
    index = int(float(eval_expr(stmt[2:end])))
    value = eval_expr(stmt[end+2:])
    target = get_value(TYPE_dictionary, name)
    if isinstance(target, str) and target.startswith("@inst") and target[5:].isdigit():
        target = pa.INSTANCE_STORE.get(int(target[5:]))
    if not isinstance(target, list):
        raise TypeError(err("E046", name=name))
    try:
        target[index] = value
    except IndexError:
        raise IndexError(err("E027", name=name, index=index))
    return None

import attributes as pa

def nearest_return(name):
    fn = FUNCTION_dictionary.get(name)
    if fn is None:
        return None
    if fn.get("source") is not None:
        value = pa.last_return.get(fn["source"])
    else:
        value = pa.last_return.get(name)
    if value is not None:
        return value
    return pa.last_value


def _call_arg(tokens):
    tokens = [t for t in tokens if t]
    if not tokens:
        return None
    if len(tokens) == 1 and _IDENT_FULL.fullmatch(tokens[0]) is not None:
        value = get_value(TYPE_dictionary, tokens[0])
        if value is None:
            return tokens[0]
        return value
    return eval_expr(tokens)


_LIST_METHODS = {"forward", "append", "pop", "remove", "insert", "clear", "extend", "copy"}


def callable_method(name):
    if "." not in name:
        return False
    head, method = name.rsplit(".", 1)
    target = get_value(TYPE_dictionary, head)
    if isinstance(target, str) and target.startswith("@inst") and target[5:].isdigit():
        target = pa.INSTANCE_STORE.get(int(target[5:]))
    return isinstance(target, list) and method in _LIST_METHODS


def _call_list_method(target, method, args, name, head):
    """列表方法：append/pop/remove（remove 按索引删，AIL 约定）/insert/clear/extend/copy/forward。"""
    global last_value
    try:
        if method == "forward":
            result = forward_network(target, args[0] if args else None)
        elif method == "append":
            if len(args) != 1:
                raise TypeError(err("E050", name=name, count=1, given=len(args)))
            target.append(args[0])
            result = None
        elif method == "extend":
            if len(args) != 1:
                raise TypeError(err("E050", name=name, count=1, given=len(args)))
            target.extend(args[0])
            result = None
        elif method == "insert":
            if len(args) != 2:
                raise TypeError(err("E050", name=name, count=2, given=len(args)))
            target.insert(int(float(args[0])), args[1])
            result = None
        elif method == "clear":
            target.clear()
            result = None
        elif method == "copy":
            result = list(target)
        elif method == "pop":
            if not args:
                result = target.pop()
            else:
                idx = int(float(args[0]))
                try:
                    result = target.pop(idx)
                except IndexError:
                    raise IndexError(err("E027", name=head, index=idx))
        elif method == "remove":
            if len(args) != 1:
                raise TypeError(err("E050", name=name, count=1, given=len(args)))
            idx = int(float(args[0]))
            try:
                del target[idx]
            except IndexError:
                raise IndexError(err("E027", name=head, index=idx))
            result = None
        else:
            raise AttributeError(method)
    except TypeError as exc:
        if str(exc).startswith("[E0"):
            raise
        raise TypeError(err("E046", name=name))
    pa.last_value = result
    pa.last_return[name] = result
    return result


def forward_network(net, x=None):
    if not net:
        return None
    if x is None or isinstance(x, str) or not isinstance(x, (list, int, float)):
        try:
            import numpy as _np
            size = net[0].w.shape[0]
            x = _np.random.randn(1, size)
        except Exception:
            return net
    else:
        import numpy as _np
        if not isinstance(x, list):
            x = [x]
        if x and isinstance(x[0], (int, float)):
            x = [x]
        x = _np.array(x, dtype=float)
    for i, layer in enumerate(net):
        activate = i != len(net) - 1
        if not hasattr(layer, "forward"):
            raise TypeError(err("E047", i=i))
        x = layer.forward(x, activate)
    return x.tolist()


def _instantiate(class_path, args):
    from py_import import import_python_class

    parts = class_path.split(".")
    if len(parts) == 2:
        namespace, class_name = parts
        cls = import_python_class(namespace, class_name)
        if cls is not None:
            if args and len(args) == 1 and isinstance(args[0], str):
                shape = _shape_rows(args[0])
                if shape is not None:
                    return [cls(i, o) for i, o in shape]
            try:
                return cls(*args)
            except TypeError:
                return cls
        if class_name in CLASS_dictionary:
            return instance_of(class_name)
    elif class_path in CLASS_dictionary:
        return instance_of(class_path)

    raise NameError(err("E044", name=class_path))


def _shape_rows(name):
    import nn.nn_state as ns
    if hasattr(ns, "LAYER_dictionary") and name in ns.LAYER_dictionary:
        return ns.LAYER_dictionary[name]
    from attributes import LAYER_dictionary as ld
    return ld.get(name)


def _decorator_target(decorator):
    if not decorator:
        return None
    if isinstance(decorator, (tuple, list)) and len(decorator) >= 2:
        return decorator[1]
    return None


def _call_entry(fn, args, name, instance_ctx=None):
    global last_value
    if fn.get("python") is not None:
        result = call_python(fn["python"], args)
        pa.last_value = result
        pa.last_return[name] = result
        return result

    decorator = fn.get("decorator")
    dec_target = _decorator_target(decorator)

    if not args and len(fn.get("params") or []) == 1:
        value = None
        if dec_target:
            value = pa.last_return.get(dec_target)
        if value is None:
            value = nearest_return(name)
        if value is None:
            raise TypeError(err("E049", name=name))
        args = [value]

    params = fn.get("params") or []
    body = fn.get("body")
    if len(params) != len(args):
        raise TypeError(err("E050", name=name, count=len(params), given=len(args)))

    local = dict(zip(params, args))
    pa.CALL_STACK.append(local)

    ctx = instance_ctx or fn.get("instance")
    if ctx is None and fn.get("owner"):
        owner = fn["owner"]
        if owner in core.CLASSES:
            ctx = core.CLASSES[owner]
        elif isinstance(fn.get("collection"), str) and fn.get("collection"):
            ctx = None
    pushed = False
    if ctx is not None or fn.get("collection"):
        core.push_context(ctx, fn.get("collection") or getattr(ctx, "collection", None) or fn.get("owner"))
        pushed = True

    result = None
    try:
        for sub in fn.get("stmts") or split_statements(body):
            r = run_stmt(sub)
            if r is not None:
                result = r
                break
    finally:
        if pushed:
            core.pop_context()
        pa.CALL_STACK.pop()

    pa.last_value = result
    if decorator and isinstance(decorator, (tuple, list)) and decorator[0] == "@@":
        pa.last_return[dec_target] = result
    pa.last_return[name] = result
    return result


def _entry_from_stack(name):
    if pa.CALL_STACK:
        v = pa.CALL_STACK[-1].get(name)
        if isinstance(v, dict) and "params" in v and "body" in v:
            return v
    return None


def call_function(name, args):
    global last_value
    if name == "callback":
        import ail_scene
        return ail_scene.run_callback()
    if name.endswith(".init"):
        result = _instantiate(name[:-5], args)
        pa.last_value = result
        pa.last_return[name] = result
        return result

    # 局部变量里存的函数值（如默认参数 X:i()）
    local_fn = _entry_from_stack(name)
    if local_fn is not None:
        return _call_entry(local_fn, args, name)

    if (name in ("get", "set") and _tk_loaded()
            and name not in FUNCTION_dictionary):
        import ail_tk
        return ail_tk.global_get(*args) if name == "get" else ail_tk.global_set(*args)

    if "." in name:
        head, method = name.rsplit(".", 1)
        if head in core.PACKAGES:
            import ail_package
            return ail_package.call_package_func(core.PACKAGES[head], method, args, name)
        target = get_value(TYPE_dictionary, head)
        if isinstance(target, str) and target.startswith("@inst") and target[5:].isdigit():
            target = pa.INSTANCE_STORE.get(int(target[5:]))
        if target is None and head in core.CLASSES:
            cls = core.CLASSES[head]
            target = cls.instances.get(cls.latest_id) if cls.latest_id is not None else cls
        if target is None and head in core.COLLECTIONS:
            target = core.COLLECTIONS[head]
        if isinstance(target, list) and method in _LIST_METHODS:
            return _call_list_method(target, method, args, name, head)
        if (target is not None
                and not isinstance(target, (core.AilInstance, core.AilClass, dict))):
            attr = _py_member(target, method)
            if callable(attr):
                return attr(*args)
            return attr

        # 包/实例块里的 `create.square()`：两个名字都是当前实例的方法时
        #（head 是方法而不是成员变量），在同一个实例上下文里调用 method。
        if target is None:
            cur = core.current_instance()
            if cur is not None:
                hf = core.find_func(cur, head)
                mf = core.find_func(cur, method)
                if hf is not None and mf is not None:
                    return _call_entry(mf, args, name, cur)
            cur_cls = core.current_class() if hasattr(core, "current_class") else None
            if cur_cls is not None:
                hf = core.find_func(cur_cls, head)
                mf = core.find_func(cur_cls, method)
                if hf is not None and mf is not None:
                    return _call_entry(mf, args, name, cur_cls)

        import ail_scene
        # l.get(&x)：l 还没定义时也能赋值，把它变成目标实例
        if method == "get" and target is None:
            val = args[0] if args else None
            ail_scene.set_var(head, val)
            pa.last_value = val
            pa.last_return[name] = val
            return val
        # 实例/类方法：run/get/id/with/new
        if isinstance(target, (core.AilInstance, core.AilClass)):
            if method == "run":
                inst = target
                if isinstance(inst, core.AilClass):
                    inst = inst.instances.get(inst.latest_id)
                result = ail_scene._run_instance(inst, None)
                pa.last_return[name] = result
                return result
            if method == "get":
                val = args[0] if args else target
                # l.get(&test_2)：把变量 l 覆盖为目标实例
                ail_scene.set_var(head, val)
                pa.last_value = val
                pa.last_return[name] = val
                return val
            if method == "id":
                result = target.id if isinstance(target, core.AilInstance) else target
                pa.last_value = result
                pa.last_return[name] = result
                return result
            if method == "with":
                if args:
                    target.parent = args[0]
                return target
            if method == "new":
                if isinstance(target, core.AilClass):
                    inst_id = args[0] if args and isinstance(args[0], (int, float)) else 0
                    inst = core.ensure_instance(target, int(inst_id))
                    pa.last_value = inst
                    pa.last_return[name] = inst
                    return inst
            f = core.find_func(target, method)
            if f is not None:
                return _call_entry(f, args, name, target if isinstance(target, core.AilInstance) else target)
        # 集合方法
        if isinstance(target, dict) and "funcs" in target:
            f = target["funcs"].get(method)
            if f is not None:
                return _call_entry(f, args, name)
        # 类名（尚未实例化）
        if head in core.CLASSES:
            f = core.find_func(core.CLASSES[head], method)
            if f is not None:
                return _call_entry(f, args, name, core.CLASSES[head])
        # 类名/集合名 + 方法名（如 X.i 被 merge 成 X.i）
        if head in core.CLASSES or head in core.COLLECTIONS:
            fn = pa.FUNCTION_dictionary.get(name)
            if fn is not None:
                return _call_entry(fn, args, name, core.CLASSES.get(head))
        # 实例引用 &x.method 也可能传进来
        if head in core.CLASSES:
            pass

    pkg = core.current_package()
    if pkg is not None and name in pkg.funcs:
        import ail_package
        return ail_package.call_package_func(pkg, name, args, name)
    if pkg is not None and "." in name:
        head, method = name.rsplit(".", 1)
        if head in pkg.funcs and method in pkg.funcs:
            import ail_package
            return ail_package.call_package_func(pkg, method, args, name)
    fn = pa.FUNCTION_dictionary.get(name)
    instance_ctx = None
    if fn is None:
        cur = core.current_instance()
        if cur is not None:
            fn = core.find_func(cur, name)
            instance_ctx = cur
        if fn is None:
            coll = core.current_collection()
            if coll:
                fn = core.collection_func(coll, name)
        if fn is None and name in core.CLASSES:
            cls = core.CLASSES[name]
            if args:
                inst_id = int(args[0]) if isinstance(args[0], (int, float)) else 0
            else:
                inst_id = cls.latest_id if cls.latest_id is not None else 0
            inst = core.ensure_instance(cls, inst_id)
            pa.last_value = inst
            pa.last_return[name] = inst
            return inst
    if fn is None:
        raise NameError(err("E048", name=name))
    return _call_entry(fn, args, name, instance_ctx)
@register("def")
def handle_def(stmt):
    global pending_decorator
    name = stmt[1]

    paren_groups = extract_groups(stmt, "(", ")")
    if not paren_groups:
        raise SyntaxError(err("E051", stmt=stmt))
    _, _, params_tokens = paren_groups[0]
    params = [p for p in params_tokens if p != ","]

    brace_groups = extract_groups(stmt, "{", "}")
    if not brace_groups:
        raise SyntaxError(err("E052", stmt=stmt))
    _, _, body = brace_groups[-1]

    body_stmts = split_statements(body)

    entry = {
        "params": params,
        "body": body,
        "stmts": body_stmts,
        "decorator": pa.DECORATOR_STATE["pending"],
    }
    pkg = core.current_package()
    if pkg is not None:
        pkg.funcs[name] = entry
    else:
        FUNCTION_dictionary[name] = entry
    pa.DECORATOR_STATE["pending"] = None

    if TRAIN_STATE["pending_main"]:
        TRAIN_STATE["main"] = name
        TRAIN_STATE["pending_main"] = False

    return None
@register("return")
def handle_return(stmt):
    if len(stmt) <= 1:
        return None
    expr = merge_dotted(stmt[1:])
    if all(is_string_token(t) or t == "+" for t in expr):
        return eval_string(expr)
    return eval_expr(stmt[1:])
@register("@")
def handle_decorator(stmt):
    if len(stmt) == 2:
        pa.DECORATOR_STATE["pending"] = ("@", stmt[1])
    elif len(stmt) == 3 and stmt[2] == "@":
        pa.DECORATOR_STATE["pending"] = ("@@", stmt[1])
    else:
        raise SyntaxError(err("E053", stmt=stmt))
    return None
def call_list(stmt):
    pass