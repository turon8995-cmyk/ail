"""解释器侧的新语法实现：集合/类/实例、bool/signal、&main/&exit/&try、新装饰器。"""
import re
import sys

import attributes as pa
import ail_core as core
from attributes import *
from base_syntax import merge_dotted, split_statements, split_args
from tools import find_matching, extract_groups, extract_body, get_value, value_token
from runtime import register, execute
from ail_errors import err
from nn.nn_state import TRAIN_class, TRAIN_STATE

_IDENT = re.compile(r"[A-Za-z_]\w*")


def _adv():
    import advanced_syntax as adv
    return adv


def _is_ident(t):
    return bool(_IDENT.fullmatch(t or ""))


def _is_dotted(t):
    return bool(re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", t or ""))


def set_var(name, value):
    for local in reversed(pa.CALL_STACK):
        if name in local:
            local[name] = value
            return
    for _typ, table in pa.TYPE_dictionary.items():
        if name in table:
            table[name] = value
            return
    pa.TYPE_dictionary["int"][name] = value


def _eval_args(args_tokens):
    adv = _adv()
    return [adv._call_arg(a) for a in args_tokens]


# ==================== 类参数 ====================
class _Missing:
    pass


MISSING = _Missing()


def _parse_param_specs(args_tokens):
    specs = []
    for arg in args_tokens:
        arg = list(arg)
        if not arg:
            continue
        if arg[0] == "@":
            if len(arg) != 2 or not _is_ident(arg[1]):
                raise SyntaxError(err("E133", stmt=arg))
            m = arg[1]
            coll = core.COLLECTIONS.get(m) or {}
            for mname in (coll.get("members") or {}):
                specs.append({"name": mname, "default": ("member", m, mname)})
            continue
        if len(arg) >= 3 and arg[1] in (":", ".") and _is_ident(arg[0]):
            owner, member = arg[0], arg[2]
            if len(arg) >= 4 and arg[3] == "(":
                specs.append({"name": member, "default": ("call", owner, member)})
            else:
                specs.append({"name": member, "default": ("member", owner, member)})
        elif "=" in arg:
            idx = arg.index("=")
            specs.append({"name": arg[0], "default": ("expr", list(arg[idx + 1:]))})
        else:
            specs.append({"name": arg[0], "default": None})
    return specs


def _eval_default(spec):
    if spec is None:
        return MISSING
    adv = _adv()
    kind = spec[0]
    if kind == "member":
        _, owner, member = spec
        v = get_value(pa.TYPE_dictionary, f"{owner}.{member}")
        if v is not None:
            return v
        e = core.collection_member(owner, member)
        if e is not None:
            return e.get("value")
        e = core.find_member(core.CLASSES.get(owner), member) if owner in core.CLASSES else None
        if e is not None:
            return e.get("value")
        return MISSING
    if kind == "call":
        _, owner, member = spec
        # X:i() 取集合函数当默认参数，不调用
        e = core.collection_func(owner, member)
        if e is not None:
            return e
        fn = pa.FUNCTION_dictionary.get(f"{owner}.{member}")
        if fn is not None:
            return fn
        return MISSING
    if kind == "expr":
        return adv.eval_expr(spec[1])
    return MISSING


def _bind_instance_params(inst, param_args_tokens=None):
    """返回需要压入 CALL_STACK 的参数字典。"""
    cls = inst.cls
    if not cls or not cls.params:
        return {}
    values = {}
    if param_args_tokens:
        for i, p in enumerate(cls.params):
            if i < len(param_args_tokens):
                try:
                    values[p["name"]] = _adv()._call_arg(param_args_tokens[i])
                    continue
                except Exception:
                    pass
            v = _eval_default(p.get("default"))
            if v is not MISSING:
                values[p["name"]] = v
            else:
                values[p["name"]] = 0
    else:
        # 也从实例/类成员里拿同名值
        for p in cls.params:
            e = core.find_member(inst, p["name"])
            if e is not None:
                values[p["name"]] = e.get("value")
                continue
            v = _eval_default(p.get("default"))
            if v is not MISSING:
                values[p["name"]] = v
            else:
                values[p["name"]] = 0
    return values


def _bind_class_params(cls):
    values = {}
    for p in cls.params or []:
        v = _eval_default(p.get("default"))
        values[p["name"]] = v if v is not MISSING else 0
    return values


# ==================== & 语句解析 ====================
def _parse_amp(stmt):
    """解析 &name(args).method(args){block}，返回 dict。"""
    toks = list(stmt)
    if not toks or toks[0] != "&":
        raise SyntaxError(err("E007", stmt=stmt))
    i = 1
    if i >= len(toks):
        raise SyntaxError(err("E007", stmt=stmt))
    base_token = toks[i]
    i += 1
    parts = base_token.split(".")
    base = parts[0]
    methods = [(m, None) for m in parts[1:]]
    call_args = None
    block = None
    while i < len(toks):
        t = toks[i]
        if t == "(":
            end = find_matching(toks, i, "(", ")")
            args = split_args(toks[i + 1:end])
            if methods and methods[-1][1] is None:
                methods[-1] = (methods[-1][0], args)
            elif call_args is None:
                call_args = args
            else:
                # 额外的括号：接在前一个大方法后面（如 &x(1)(2)），否则当参数
                if methods:
                    methods[-1] = (methods[-1][0], args)
                else:
                    call_args = args
            i = end + 1
        elif t == ".":
            if i + 1 >= len(toks):
                raise SyntaxError(err("E007", stmt=stmt))
            name = toks[i + 1]
            i += 2
            methods.append((name, None))
        elif t == "{":
            end = find_matching(toks, i, "{", "}")
            block = toks[i + 1:end]
            i = end + 1
        else:
            # 未识别的尾巴（比如合并有问题）：当作结束
            i += 1
    return {"base": base, "call_args": call_args, "methods": methods,
            "block": block, "raw": toks}


def _method_args(methods, name):
    for i, (m, a) in enumerate(methods):
        if m == name:
            return a
    return None


def _has_method(methods, name):
    return any(m == name for m, _ in methods)


# ==================== 类/实例定义与运行 ====================
def _split_block(stmts, target, collection_name=None):
    """处理类/实例块里的声明和装饰器，返回运行体语句列表。"""
    runtime = []
    pending = None
    for st in stmts:
        if not st:
            continue
        if st[0] == ">":
            if len(st) == 3 and st[1] and st[2] == ">":
                pending = ("@@", st[1])
            elif len(st) == 2:
                pending = ("@", st[1])
            else:
                raise SyntaxError(err("E008", stmt=st))
            continue
        if len(st) == 2 and st[1] == ">" and _is_ident(st[0]):
            pending = ("@>", st[0])
            continue
        if st[0] == "@":
            if len(st) == 3 and st[2] == "@":
                pending = ("@@", st[1])
            elif len(st) == 2:
                pending = ("@", st[1])
            else:
                raise SyntaxError(err("E008", stmt=st))
            continue
        if st[0] == "def":
            _register_block_def(st, pending, target, collection_name)
            pending = None
            continue
        if st[0] in ("int", "float", "string", "list", "train") and len(st) >= 3:
            _register_block_member(st, target, collection_name)
            continue
        if st[0] == "X" and len(st) >= 3 and st[1] == ":":
            # 可能块里出现集合声明，交给正常执行
            runtime.append(st)
            pending = None
            continue
        # 包类实例覆盖块里的无类型赋值：`screen 90x80` / `background red`
        if (isinstance(target, (core.AilInstance, core.AilClass))
                and _is_ident(st[0]) and len(st) >= 2
                and st[1] not in ("=", ".", "[", "(", ":", ")")
                and core.find_member(target, st[0]) is not None):
            _set_member_override(target, st[0], st[1:])
            pending = None
            continue
        pending = None
        runtime.append(st)
    return runtime


def _set_member_override(target, name, value_tokens):
    """块内无类型覆盖已有成员：先按表达式求值，失败则保留原始字符串。"""
    adv = _adv()
    toks = merge_dotted(list(value_tokens))
    pushed = False
    core.push_context(target)
    pushed = True
    try:
        try:
            value = adv.eval_expr(toks)
        except BaseException:
            value = "".join(str(t) for t in toks)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
    finally:
        if pushed:
            core.pop_context()
    core.set_attr(target, name, value)


def _eval_block_decl_value(head, value_tokens):
    """块内类型声明的右值：按表达式求值（可引用之前声明的成员/参数）。"""
    adv = _adv()
    toks = merge_dotted(list(value_tokens))
    if head == "int":
        try:
            return int(float(adv.eval_expr(toks)))
        except Exception:
            try:
                return int(float(toks[0]))
            except Exception:
                return 0
    if head == "float":
        try:
            return float(adv.eval_expr(toks))
        except Exception:
            try:
                return float(toks[0])
            except Exception:
                return 0.0
    if head == "string":
        try:
            return str(adv.eval_expr(toks))
        except Exception:
            return str(toks[0]).strip('"') if toks else ""
    if head == "list":
        try:
            if toks and toks[0] == "[" and toks[-1] == "]":
                inner = toks[1:-1]
                items = split_args(inner) if inner else []
                return [adv.eval_expr(it) for it in items]
            v = adv.eval_expr(toks)
            return list(v) if isinstance(v, list) else []
        except Exception:
            try:
                return adv.literal(toks)
            except Exception:
                return []
    if head == "train":
        return toks[0] if toks else "0"
    return None


def _register_block_member(st, target, collection_name=None):
    head = st[0]
    name = st[1]
    pushed = False
    if isinstance(target, (core.AilInstance, core.AilClass)):
        core.push_context(target, collection_name)
        pushed = True
    elif collection_name:
        core.push_context(None, collection_name)
        pushed = True
    try:
        value = _eval_block_decl_value(head, st[2:])
    finally:
        if pushed:
            core.pop_context()
    if isinstance(target, (core.AilInstance, core.AilClass)):
        core.set_member(target, name, head, value)
    elif collection_name:
        core.add_collection_member(collection_name, name, head, value)
        pa.CLASS_dictionary.setdefault(collection_name, {})[name] = {"type": head, "value": value}


def _make_func_entry(st, decorator, target, collection_name=None):
    paren_groups = extract_groups(st, "(", ")")
    if not paren_groups:
        raise SyntaxError(err("E051", stmt=st))
    _, _, params_tokens = paren_groups[0]
    params = [p for p in params_tokens if p != ","]
    brace_groups = extract_groups(st, "{", "}")
    if not brace_groups:
        raise SyntaxError(err("E052", stmt=st))
    _, _, body = brace_groups[-1]
    body_stmts = split_statements(body)
    return {
        "params": params,
        "body": body,
        "stmts": body_stmts,
        "decorator": decorator,
        "instance": target if isinstance(target, core.AilInstance) else None,
        "owner": getattr(target, "name", None),
        "collection": collection_name or getattr(target, "collection", None),
    }


def _register_block_def(st, decorator, target, collection_name=None):
    if len(st) < 2 or not _is_ident(st[1]):
        raise SyntaxError(err("E051", stmt=st))
    name = st[1]
    entry = _make_func_entry(st, decorator, target, collection_name)
    if isinstance(target, (core.AilInstance, core.AilClass)):
        core.set_func(target, name, entry)
    elif collection_name:
        core.add_collection_func(collection_name, name, entry)


def _body_runner(stmts):
    def run():
        from runtime import run_stmt
        result = None
        for sub in stmts:
            r = run_stmt(sub)
            if r is not None:
                result = r
                break
        return result
    return run


def _process_class_block(block, target, collection_name=None):
    """把块里的声明注册进 target，并返回运行体语句。"""
    stmts = split_statements(block)
    return _split_block(stmts, target, collection_name)


def _define_class_from_chain(base, call_args, methods, block, collection_name=None):
    import ail_package
    pkg = core.current_package()
    if pkg is not None:
        if base in pkg.classes:
            base = pkg.classes[base]
        else:
            internal = pkg.prefix + base
            pkg.classes[base] = internal
            base = internal
    new_args = _method_args(methods, "new")
    if new_args is None:
        new_args = call_args or []
    specs = _parse_param_specs(new_args)
    parent = None
    with_args = _method_args(methods, "with")
    if with_args:
        try:
            vals = _eval_args(with_args)
            if vals:
                parent = vals[0]
        except Exception:
            parent = None
    if isinstance(parent, str):
        if pkg is not None and parent in pkg.classes:
            parent = core.CLASSES.get(pkg.classes[parent])
        elif parent in core.CLASSES:
            parent = core.CLASSES[parent]
    cls = core.define_class(base, collection_name, specs, parent, replace=True)
    if pkg is not None:
        cls.package = pkg
    # 注册集合里的类名（如果有集合）
    if collection_name:
        core.collection(collection_name).setdefault("classes", {})[base] = cls
    if block is not None:
        # 类声明块里的初始化：声明挂到类，语句用类上下文执行一次
        runtime = _process_class_block(block, cls, collection_name)
        if runtime:
            params_frame = _bind_class_params(cls)
            if params_frame:
                pa.CALL_STACK.append(params_frame)
            core.push_context(cls, collection_name)
            try:
                for sub in runtime:
                    execute(sub)
            finally:
                core.pop_context()
                if params_frame:
                    pa.CALL_STACK.pop()
    return cls


def _int_value(tokens):
    if not tokens:
        return None
    try:
        return int(float(_adv().eval_expr(tokens)))
    except Exception:
        return None


def _run_instance(inst, param_args=None):
    if inst is None:
        return None
    locals_ = _bind_instance_params(inst, param_args)
    if locals_:
        pa.CALL_STACK.append(locals_)
    core.push_context(inst, inst.collection)
    try:
        if inst.body is not None:
            return inst.body()
        return None
    finally:
        core.pop_context()
        if locals_:
            pa.CALL_STACK.pop()


def _run_or_define_instance(base, call_args, methods, block, collection_name=None):
    pkg = core.current_package()
    if pkg is not None and base in pkg.classes:
        base = pkg.classes[base]
    cls = core.CLASSES.get(base)
    if cls is None:
        if base in pa.CLASS_dictionary:
            # 旧式集合当类：转成新类
            cls = core.define_class(base, base if base in core.COLLECTIONS else collection_name)
            for m, e in pa.CLASS_dictionary[base].items():
                if e.get("type") == "def":
                    continue
                core.set_member(cls, m, e.get("type"), e.get("value"))
            for fn_name, fn in pa.FUNCTION_dictionary.items():
                if fn_name.startswith(base + "."):
                    core.set_func(cls, fn_name.split(".", 1)[1], fn)
            core.CLASSES[base] = cls
        elif collection_name:
            # 变体：X.&xx.with(y).id(1) —— 未声明过的类在集合里就地定义
            cls = core.define_class(base, collection_name)
            core.collection(collection_name).setdefault("classes", {})[base] = cls
        else:
            raise NameError(err("E006", name=base))

    id_args = _method_args(methods, "id")
    run_args = _method_args(methods, "run")
    with_args = _method_args(methods, "with")
    if with_args:
        vals = _eval_args(with_args)
        if vals:
            p = vals[0]
            if isinstance(p, str) and pkg is not None and p in pkg.classes:
                p = core.CLASSES.get(pkg.classes[p]) or p
            cls.parent = p

    # 决定实例 id
    inst_id = None
    if id_args:
        inst_id = _int_value(id_args[0]) if id_args else None
        if inst_id is None and len(id_args) == 2:
            # .id("name") 也允许字符串 id？这里按字符串保留
            try:
                inst_id = _adv()._call_arg(id_args)
            except Exception:
                inst_id = None
    elif run_args:
        if len(run_args) >= 1:
            inst_id = _int_value(run_args[0])
        if inst_id is None and len(run_args) >= 2:
            inst_id = _int_value(run_args[-1])
    elif call_args and not cls.params and len(call_args) == 1:
        inst_id = _int_value(call_args)
    if inst_id is None:
        if _has_method(methods, "run") and cls.latest_id is not None:
            inst_id = cls.latest_id
        else:
            inst_id = 0

    # 参数 tokens：只有 .run(...) 形式里括号传参才是构造参数；
    # &xx(1) / &xx(1).id(1) 里的数字是实例 id。
    run_mode = _has_method(methods, "run")
    param_tokens = call_args if (run_mode and cls.params) else None

    inst = core.ensure_instance(cls, inst_id)
    if block is not None:
        runtime = _process_class_block(block, inst, collection_name or cls.collection)
        inst.body = _body_runner(runtime)
        return inst

    if run_mode:
        if cls.params and run_args:
            inst_id2 = _int_value(run_args[0])
            if inst_id2 is not None and inst_id2 != inst_id:
                inst = core.ensure_instance(cls, inst_id2)
                inst_id = inst_id2
        return _run_instance(inst, param_tokens)
    return inst


# ==================== 集合语句 ====================
def _eval_collection_value(value_tokens):
    """X:name value 的值：支持 X:a / X:i() 以及普通表达式。"""
    adv = _adv()
    toks = list(value_tokens)
    if not toks:
        return 0
    if len(toks) >= 3 and toks[1] in (":", ".") and _is_ident(toks[0]):
        ref = f"{toks[0]}.{toks[2]}"
        if len(toks) >= 4 and toks[3] == "(":
            return adv.call_function(ref, [])
        v = get_value(pa.TYPE_dictionary, ref)
        if v is not None:
            return v
        e = core.collection_member(toks[0], toks[2])
        if e is not None:
            return e.get("value")
        if toks[0] in core.CLASSES:
            e = core.find_member(core.CLASSES[toks[0]], toks[2])
            if e is not None:
                return e.get("value")
    if len(toks) == 1 and _is_ident(toks[0]):
        v = get_value(pa.TYPE_dictionary, toks[0])
        if v is not None:
            return v
        # 名字本身作为默认值 = 0 太奇怪；直接按表达式求值会报错
        return 0
    try:
        return adv.eval_expr(toks)
    except Exception:
        return 0


def handle_collection_stmt(stmt):
    """处理 X:... 语句（类成员/类函数/集合成员/集合函数/类声明）。"""
    coll = stmt[0]
    rest = stmt[2:]
    if not rest:
        raise SyntaxError(err("E040", stmt=stmt))
    # X:&name.new(...) 或 X.&name.new(...)
    if rest[0] == "&":
        amp_stmt = ["&"] + list(rest[1:])
        return handle_amp_stmt(amp_stmt, collection_name=coll)
    if len(rest) >= 2 and rest[0] == "." and rest[1] == "&":
        amp_stmt = ["&"] + list(rest[2:])
        return handle_amp_stmt(amp_stmt, collection_name=coll)
    # X: def name(...) {...}  → 在 runtime 里已被 __class_def__ 处理；这里兜底
    if rest[0] == "def":
        return handle_collection_def(stmt, coll)
    # X: int/float/string/train member value
    if rest[0] in ("int", "float", "string", "train") and len(rest) >= 3:
        return _handle_collection_typed(coll, rest[0], rest[1], rest[2:])
    # X: name(...) {...} 集合函数简写
    if len(rest) >= 3 and _is_ident(rest[0]) and rest[1] == "(":
        # 找 ) 和 {
        try:
            pend = find_matching(rest, 1, "(", ")")
        except Exception:
            pend = None
        if pend is not None:
            params_tokens = rest[2:pend]
            params = [p for p in params_tokens if p != ","]
            after = rest[pend + 1:]
            fn_name = rest[0]
            if after and after[0] == "{":
                bend = find_matching(after, 0, "{", "}")
                body = after[1:bend]
                entry = {
                    "params": params,
                    "body": body,
                    "stmts": split_statements(body),
                    "decorator": None,
                    "owner": coll,
                    "collection": coll,
                }
                pa.FUNCTION_dictionary[f"{coll}.{fn_name}"] = entry
                core.add_collection_func(coll, fn_name, entry)
                pa.CLASS_dictionary.setdefault(coll, {})[fn_name] = {
                    "type": "def", "value": entry,
                }
                return None
            # X:ai() —— 集合函数调用简写（X.i() 的冒号写法）
            if core.collection_func(coll, fn_name) is not None or f"{coll}.{fn_name}" in pa.FUNCTION_dictionary:
                adv = _adv()
                arg_values = [adv._call_arg(a) for a in split_args(rest[2:pend])]
                return adv.call_function(f"{coll}.{fn_name}", arg_values)
    # X: name value
    if len(rest) >= 2:
        member = rest[0]
        value = _eval_collection_value(rest[1:])
        pa.CLASS_dictionary.setdefault(coll, {})[member] = {"type": "any", "value": value}
        core.add_collection_member(coll, member, "any", value)
        return None
    raise SyntaxError(err("E040", stmt=stmt))


def _handle_collection_typed(coll, typ, member, value_tokens):
    toks = merge_dotted(list(value_tokens))
    if typ == "int":
        try:
            adv = _adv()
            value = int(float(adv.eval_expr(toks)))
        except Exception:
            value = 0
    elif typ == "float":
        try:
            adv = _adv()
            value = float(adv.eval_expr(toks))
        except Exception:
            value = 0.0
    elif typ == "string":
        adv = _adv()
        if len(toks) == 1 and adv.is_string_token(toks[0]):
            value = toks[0].strip('"')
        else:
            try:
                v = adv.eval_expr(toks)
                value = v if isinstance(v, str) else str(v)
            except Exception:
                value = str(toks[0]).strip('"') if toks else ""
    elif typ == "train":
        value = value_tokens[0]
    else:
        value = 0
    pa.CLASS_dictionary.setdefault(coll, {})[member] = {"type": typ, "value": value}
    core.add_collection_member(coll, member, typ, value)
    if typ == "train":
        TRAIN_class.setdefault(coll, {})[member] = {"value": value}
        return None
    for _typ, table in pa.TYPE_dictionary.items():
        pass
    return None


def handle_collection_def(stmt, coll):
    # stmt: [coll, ':', 'def', name, '(', ..., ')', '{', ..., '}']
    if len(stmt) < 4:
        raise SyntaxError(err("E042", stmt=stmt))
    name = stmt[3]
    rest = list(stmt[2:])  # def ...
    st2 = list(stmt)
    # 交给 _make_func_entry（它找 ( ) { }）
    entry = _make_func_entry(st2, pa.DECORATOR_STATE.get("pending"), None, coll)
    pa.DECORATOR_STATE["pending"] = None
    pa.FUNCTION_dictionary[f"{coll}.{name}"] = entry
    core.add_collection_func(coll, name, entry)
    pa.CLASS_dictionary.setdefault(coll, {})[name] = {"type": "def", "value": entry}
    return None


# ==================== 内置 &main / &exit / &try ====================
def _block_of(info):
    return info.get("block")


def _register_main(info):
    block = info.get("block")
    if block is None:
        raise SyntaxError(err("E007", stmt="&main"))
    stmts = split_statements(block)
    core.MAIN_DEF = {"stmts": stmts, "body": _body_runner(stmts)}


def _param_names(args_tokens):
    names = []
    for arg in args_tokens or []:
        arg = [t for t in arg if t]
        if not arg:
            continue
        # 支持 (int x) 或 (x)
        names.append(str(arg[-1]))
    return names


def _register_exit(info):
    block = info.get("block")
    if block is None:
        raise SyntaxError(err("E007", stmt="&exit"))
    stmts = split_statements(block)
    core.EXIT_DEF = {
        "params": _param_names(info.get("call_args")),
        "stmts": stmts,
        "body": _body_runner(stmts),
    }


def _run_exit(args_tokens, terminate=True):
    adv = _adv()
    values = [adv._call_arg(a) for a in args_tokens]
    if core.EXIT_DEF:
        d = core.EXIT_DEF
        local = {}
        for i, p in enumerate(d.get("params") or []):
            if i < len(values):
                local[p] = values[i]
        pa.CALL_STACK.append(local)
        try:
            d["body"]()
        finally:
            pa.CALL_STACK.pop()
    if terminate:
        raise SystemExit(0)
    return None


def _parse_try_cases(block):
    cases = []
    stmts = split_statements(block)
    for st in stmts:
        if not st:
            continue
        if st[0] != "case":
            raise SyntaxError(err("E008", stmt=st))
        toks = list(st[1:])
        # 找 {
        try:
            bidx = toks.index("{")
        except ValueError:
            raise SyntaxError(err("E008", stmt=st))
        codes = []
        for t in toks[:bidx]:
            if re.fullmatch(r"[A-Z]+\d+", t or ""):
                codes.append(t)
        bend = find_matching(toks, bidx, "{", "}")
        body = toks[bidx + 1:bend]
        body_stmts = split_statements(body)
        cases.append({"codes": codes, "stmts": body_stmts, "body": _body_runner(body_stmts)})
    return cases


def _register_try(info):
    block = info.get("block")
    if block is None:
        raise SyntaxError(err("E007", stmt="&try"))
    args = info.get("call_args") or []
    param = "e"
    if args:
        toks = [t for t in args[0] if t]
        if toks:
            param = str(toks[-1])
    core.TRY_DEF = {"param": param, "cases": _parse_try_cases(block)}


_TRY_BUSY = [False]
_CALLBACK_RESULT = [None]


def handle_try_exception(exc, rerun):
    d = core.TRY_DEF
    if not d or _TRY_BUSY[0]:
        return False
    text = str(exc)
    m = re.search(r"\[([A-Z]+\d+)\]", text)
    code = m.group(1) if m else None
    if code is None and isinstance(exc, KeyError) and exc.args:
        m = re.search(r"\[([A-Z]+\d+)\]", str(exc.args[0]))
        code = m.group(1) if m else None
    if code is None:
        return False
    cases = d.get("cases") or []
    matched = None
    for c in cases:
        if code in c["codes"]:
            matched = c
            break
    if matched is None:
        return False
    _TRY_BUSY[0] = True
    old_cb = core.CALLBACK
    core.CALLBACK = rerun
    _CALLBACK_RESULT[0] = None
    pa.CALL_STACK.append({d.get("param", "e"): code})
    core.push_context(None, None)
    try:
        matched["body"]()
    finally:
        core.pop_context()
        pa.CALL_STACK.pop()
        core.CALLBACK = old_cb
        _TRY_BUSY[0] = False
    return True


def run_callback():
    cb = core.CALLBACK
    if cb is None:
        raise RuntimeError(err("E008", stmt="callback()"))
    # 回调期间不再被 try 拦截，避免失败后死循环
    _TRY_BUSY[0] = True
    try:
        return cb()
    finally:
        _TRY_BUSY[0] = False


def run_main():
    if core.MAIN_DEF:
        core.MAIN_DEF["body"]()


def run_exit_statement(args_tokens, terminate=True):
    return _run_exit(args_tokens, terminate)


def handle_main(stmt):
    pass


def is_builtin_def(stmt):
    if not stmt or stmt[0] != "&" or len(stmt) < 2:
        return None
    name = str(stmt[1]).split(".", 1)[0]
    if name in ("main", "exit", "try"):
        return name
    return None


# ==================== & 语句分派 ====================
def handle_amp_stmt(stmt, collection_name=None):
    info = _parse_amp(stmt)
    base = info["base"]
    methods = info["methods"]
    call_args = info["call_args"]
    block = info["block"]
    try:
        import ail_package
        handled, result = ail_package.try_handle_amp_stmt(info)
        if handled:
            return result
    except ImportError:
        pass
    if base == "main":
        if block is None:
            # &main 作为语句出现：可能只是引用，忽略
            return None
        _register_main(info)
        return None
    if base == "exit":
        if block is not None:
            _register_exit(info)
            return None
        run_args = _method_args(methods, "run")
        if run_args is not None:
            return _run_exit(run_args)
        if call_args is not None:
            return _run_exit(call_args)
        return None
    if base == "try":
        _register_try(info)
        return None
    if _has_method(methods, "new"):
        return _define_class_from_chain(base, call_args, methods, block, collection_name)
    # &exit.run 等已在上面
    if block is not None or _has_method(methods, "run") or _has_method(methods, "run") or (
            call_args is not None and base in core.CLASSES):
        return _run_or_define_instance(base, call_args, methods, block, collection_name)
    # &test_2 单独出现：当作实例引用（不创建/不运行）
    if base in core.CLASSES:
        cls = core.CLASSES[base]
        if methods:
            # 其他链式：id/with 之类的定义
            return _run_or_define_instance(base, call_args, methods, block, collection_name)
        return None
    raise NameError(err("E006", name=base))


# ==================== bool / signal ====================
def _eval_bool_operand(tokens):
    adv = _adv()
    toks = list(tokens)
    if not toks:
        return False
    return adv.eval_condition(toks)


def _split_top_word(tokens, word):
    out, cur, depth = [], [], 0
    for t in tokens:
        if t in ("(", "[", "{"):
            depth += 1
        elif t in (")", "]", "}"):
            depth -= 1
        if t == word and depth == 0:
            out.append(cur); cur = []
        else:
            cur.append(t)
    out.append(cur)
    return out


@register("bool")
def handle_bool(stmt):
    if len(stmt) < 3 or not _is_ident(stmt[1]):
        raise SyntaxError(err("E008", stmt=stmt))
    name = stmt[1]
    rest = list(stmt[2:])
    if len(rest) >= 2 and rest[0] == "{" and rest[-1] == "}":
        expr = rest[1:-1]
    else:
        expr = rest
    core.BOOLS.setdefault(name, {"value": False, "signals": []})
    b = core.BOOLS[name]
    expr_tokens = tuple(expr)
    # 条件变量：每次读取时按当前变量值重新求值；-x 通过 negated 持久反转
    b["expr"] = lambda toks=expr_tokens: bool(_eval_bool_operand(list(toks)))
    b["negated"] = False
    core.refresh_bool(name)
    return None


@register("signal")
def handle_signal(stmt):
    if len(stmt) < 4 or not _is_ident(stmt[1]) or stmt[2] != "&":
        raise SyntaxError(err("E008", stmt=stmt))
    name = stmt[1]
    target = stmt[3]
    rest = list(stmt[4:])
    args = []
    if rest:
        if rest[0] != "(":
            raise SyntaxError(err("E008", stmt=stmt))
        end = find_matching(rest, 0, "(", ")")
        args = split_args(rest[1:end])
    core.add_signal(name, target, args)
    return None


@register(">")
def handle_gt_decorator(stmt):
    if len(stmt) == 3 and stmt[2] == ">":
        pa.DECORATOR_STATE["pending"] = ("@@", stmt[1])
    elif len(stmt) == 2:
        pa.DECORATOR_STATE["pending"] = ("@", stmt[1])
    else:
        raise SyntaxError(err("E053", stmt=stmt))
    return None


def handle_decorator_suffix(stmt):
    # a>
    pa.DECORATOR_STATE["pending"] = ("@>", stmt[0])
    return None


def handle_decorator(stmt):
    # 兼容 @ / @name / @name@
    if len(stmt) == 2:
        pa.DECORATOR_STATE["pending"] = ("@", stmt[1])
    elif len(stmt) == 3 and stmt[2] == "@":
        pa.DECORATOR_STATE["pending"] = ("@@", stmt[1])
    else:
        raise SyntaxError(err("E053", stmt=stmt))
    return None


def toggle_bool_stmt(stmt):
    if len(stmt) != 2 or not _is_ident(stmt[1]):
        raise SyntaxError(err("E008", stmt=stmt))
    name = stmt[1]
    if name not in core.BOOLS:
        raise NameError(err("E009", name=name))
    core.toggle_bool(name)
    return None


# ==================== signal 调用器 ====================
def _signal_invoker(target, raw_args):
    adv = _adv()
    # signal x &u(参数)：目标是 & 类/实例时运行它；否则当作普通函数调用
    if target in core.CLASSES:
        cls = core.CLASSES[target]
        inst = cls.instances.get(cls.latest_id) if cls.latest_id is not None else None
        if inst is not None:
            return _run_instance(inst, raw_args)
        return None
    args = []
    for a in (raw_args or []):
        try:
            args.append(adv._call_arg(a))
        except Exception:
            pass
    return adv.call_function(target, args)


core.SIGNAL_INVOKER = _signal_invoker
