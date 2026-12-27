"""AIL 新语法编译产物的运行时（独立于解释器）。

编译后的模块定义函数并调用这里的注册/查找入口；集合/类/实例/bool/signal
等共享状态放在 ail_core 中，与解释器保持一致。
"""
import builtins
import importlib
import importlib.util
import inspect
import numbers
import os
import sys

import ail_core as core
from ail_errors import err

AI_API = {}
FUNCS = {}
LAYERS = {}
TRAIN_CLASS = {}
last_value = None
last_return = {}
IMPORTED_VARS = {}


class _Missing:
    pass


MISSING = _Missing()
_FRAMES = []          # 当前函数/实例参数帧
_TRY_BUSY = [False]
_CALLBACK_RESULT = [None]


# ---------------- 基础工具 ----------------
def show(value):
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(show(x) for x in value) + "]"
    if isinstance(value, dict):
        return str(value)
    if isinstance(value, (core.AilInstance, core.AilClass)):
        return repr(value)
    if hasattr(value, "__dict__") and not isinstance(value, type):
        return "<" + type(value).__name__ + ">"
    return str(value)


def numify(value):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, numbers.Real):
        return float(value)
    return value


def value(result):
    if isinstance(result, list):
        if not result:
            raise SyntaxError(err("E030", tokens="[]"))
        if all(isinstance(x, (int, float)) and not isinstance(x, bool)
               for x in result):
            return float(result[0])
        if all(isinstance(x, (int, float, str)) and not isinstance(x, bool)
               for x in result):
            raise SyntaxError(err("E030", tokens="含字符串的列表"))
        return result
    return numify(result)


def truth(v):
    return bool(v)


def _cat(v):
    if isinstance(v, str):
        return v
    return show(v)


def add(a, b):
    if isinstance(a, str) or isinstance(b, str):
        return _cat(a) + _cat(b)
    return a + b


def div(a, b):
    try:
        return a / b
    except ZeroDivisionError:
        raise ZeroDivisionError(err("E020"))


def compare(op, a, b):
    if op in (">", "<", ">=", "<="):
        if isinstance(a, str) or isinstance(b, str):
            if not (isinstance(a, str) and isinstance(b, str)):
                raise SyntaxError(err("E032", tokens=[op]))
        else:
            a, b = float(a), float(b)
    if op == "==":
        if isinstance(a, str) or isinstance(b, str):
            return a == b
        try:
            return float(a) == float(b)
        except (TypeError, ValueError):
            return a == b
    if op == "!=":
        if isinstance(a, str) or isinstance(b, str):
            return a != b
        try:
            return float(a) != float(b)
        except (TypeError, ValueError):
            return a != b
    return {">": lambda: a > b, "<": lambda: a < b,
            ">=": lambda: a >= b, "<=": lambda: a <= b}[op]()


def shorthand(left, options):
    for opt in options:
        if isinstance(left, str) or isinstance(opt, str):
            if left == opt:
                return True
        else:
            try:
                if float(left) == float(opt):
                    return True
            except (TypeError, ValueError):
                if left == opt:
                    return True
    return False


# ---------------- 变量/成员 ----------------
def loc(line=0, col=0):
    return None


def invalid_list_literal():
    raise SyntaxError(err("E060"))


def invalid_unary_minus():
    raise SyntaxError(err("E061"))


def assign_global(name, value, g):
    pkg = core.current_package()
    if pkg is not None and name in pkg.values:
        pkg.values[name] = value
        return
    if name in core.BOOLS:
        core.set_bool(name, value)
    else:
        g["v_" + name] = value


def add_collection_member(coll, member, kind, value):
    core.add_collection_member(coll, member, kind, value)


def collection_ref(name, g):
    try:
        return getvar(name, g)
    except (NameError, KeyError):
        return 0


def eval_safe(fn, default=0):
    try:
        return fn()
    except (NameError, KeyError, IndexError):
        return default


# ---------------- 包运行时支持 ----------------
def set_package_value(name, value):
    """包顶层/包函数里的变量声明写入当前包实例。"""
    pkg = core.current_package()
    if pkg is None:
        raise NameError(err("E023", name=name))
    pkg.values[name] = value
    return value


def execute_package(pkg):
    if pkg.executed or pkg.executing:
        return
    missing = pkg.missing_needs()
    if missing:
        raise NameError(err("E173", name=pkg.alias, params=",".join(missing)))
    pkg.executing = True
    core.push_context(None, None, pkg)
    try:
        top = getattr(pkg, "top_fn", None)
        if top is not None:
            top()
        pkg.executed = True
    finally:
        core.pop_context()
        pkg.executing = False


def ensure_executed(pkg):
    if pkg.executed:
        return pkg
    if not pkg.ready():
        raise NameError(err("E173", name=pkg.alias, params=",".join(pkg.missing_needs())))
    execute_package(pkg)
    return pkg


def import_package_module(module_name, alias, g=None):
    """编译期 import 的包：按别名创建独立包实例，顶层语句推迟到 need 齐后。"""
    if alias in core.PACKAGES:
        return core.PACKAGES[alias]
    module = importlib.import_module(module_name)
    info = getattr(module, "AIL_PACKAGE", None)
    if not info:
        raise NameError(err("E048", name=alias))
    import ail_package
    pkg = ail_package.PackageInstance(
        alias, info.get("name") or alias, "",
        info.get("needs") or [], info.get("defaults") or {})
    pkg.module = module
    pkg.top_fn = info.get("top")
    core.PACKAGES[alias] = pkg
    for name, meta in (info.get("functions") or {}).items():
        if not meta:
            continue
        fn, params, decorator = meta
        if fn is None:
            continue
        pkg.funcs[name] = make_entry(name, fn, list(params or []), decorator, kind="ail")
    for name, fn in (info.get("pieces") or {}).items():
        if fn is not None:
            pkg.pieces[name] = fn
    if pkg.ready():
        execute_package(pkg)
    return pkg


def set_package_param(alias, param, value, g=None):
    pkg = core.PACKAGES.get(alias)
    if pkg is None:
        return None
    if param not in pkg.needs:
        raise NameError(err("E174", name=pkg.alias, param=param))
    pkg.values[param] = value
    if pkg.alias in core.PACKAGES and pkg.ready() and not pkg.executed:
        execute_package(pkg)
    return value


def run_piece(pkg, name, args=None):
    fn = pkg.pieces.get(name)
    if fn is None:
        raise NameError(err("E176", name=name))
    ensure_executed(pkg)
    core.push_context(None, None, pkg)
    try:
        return fn()
    finally:
        core.pop_context()


def call_package_func(pkg, name, args, fullname=None):
    if name in pkg.pieces:
        return run_piece(pkg, name, args)
    ensure_executed(pkg)
    fn = pkg.funcs.get(name)
    if fn is None:
        raise NameError(err("E048", name=fullname or name))
    core.push_context(None, None, pkg)
    try:
        return call_entry(fn, args or [], fullname or name)
    finally:
        core.pop_context()


def set_member_override(name, value_fn, raw):
    """类/实例块内无类型覆写：先求值表达式，失败回退原始字符串。"""
    try:
        value = value_fn() if value_fn is not None else raw
    except BaseException:
        value = raw
    target = core.current_instance()
    if target is None:
        coll = core.current_collection()
        if coll:
            core.set_attr(coll, name, value)
            return None
        raise NameError(err("E023", name=name))
    core.set_attr(target, name, value)
    return None


def _package_piece_owner(base):
    cur = core.current_package()
    if cur is not None and base in cur.pieces:
        return cur
    matches = [p for p in core.PACKAGES.values() if base in p.pieces]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise NameError(err("E179", name=base))
    return None


def import_ail_missing(rel, namespace=None, attribute=None):
    raise FileNotFoundError(err("E004", path=rel))


def _frame_get(name):
    for local in reversed(_FRAMES):
        if name in local:
            return True, local[name]
    return False, None


def _frame_set(name, value):
    for local in reversed(_FRAMES):
        if name in local:
            local[name] = value
            return True
    return False


def getname(name, g):
    found, v = _frame_get(name)
    if found:
        return v
    inst = core.current_instance()
    if inst is not None:
        e = core.find_member(inst, name)
        if e is not None:
            return e.get("value")
    coll = core.current_collection()
    if coll:
        e = core.collection_member(coll, name)
        if e is not None:
            return e.get("value")
    pkg = core.current_package()
    if pkg is not None and name in pkg.values:
        return pkg.values[name]
    key = "v_" + name
    if key in g:
        return g[key]
    if name in g:
        return g[name]
    if name in IMPORTED_VARS:
        return IMPORTED_VARS[name]
    if name in core.BOOLS:
        return core.get_bool(name)
    if name in core.CLASSES:
        cls = core.CLASSES[name]
        if cls.latest_id is not None and cls.latest_id in cls.instances:
            return cls.instances[cls.latest_id]
        return cls
    if name in core.COLLECTIONS:
        return core.COLLECTIONS[name]
    raise NameError(err("E023", name=name))


def setname(name, value, g):
    if _frame_set(name, value):
        return
    pkg = core.current_package()
    if pkg is not None and name in pkg.values:
        pkg.values[name] = value
        return
    key = "v_" + name
    if name in core.BOOLS:
        core.set_bool(name, bool(value))
        return
    g[key] = value


def arg_name(name, g):
    try:
        return getname(name, g)
    except (NameError, KeyError):
        return name


def _split_member(path):
    if "." not in path:
        return path, []
    parts = path.split(".")
    return parts[0], parts[1:]


def get_member(obj, member):
    e = core.find_member(obj, member)
    if e is not None:
        return e.get("value")
    if isinstance(obj, dict):
        if member in obj:
            return obj[member]
        if "members" in obj and member in obj["members"]:
            return obj["members"][member].get("value")
        if "funcs" in obj and member in obj["funcs"]:
            return obj["funcs"][member]
    if isinstance(obj, core.AilInstance):
        pass
    raise NameError(err("E023", name=member))


def set_member(obj, member, value):
    if isinstance(obj, (core.AilInstance, core.AilClass)):
        core.set_attr(obj, member, value)
        return
    if isinstance(obj, str) and obj in core.COLLECTIONS:
        core.set_attr(obj, member, value)
        return
    if isinstance(obj, dict):
        if ("members" in obj and isinstance(obj["members"], dict)
                and member in obj["members"]):
            obj["members"][member]["value"] = value
        elif member in obj and isinstance(obj[member], dict) and "value" in obj[member]:
            obj[member]["value"] = value
        else:
            obj[member] = value
        return
    raise NameError(err("E045", value=f"{obj}.{member}"))


def get_dotted(path, g):
    if path in IMPORTED_VARS:
        return IMPORTED_VARS[path]
    head, rest = _split_member(path)
    obj = None
    try:
        obj = getname(head, g)
    except (NameError, KeyError):
        if head in core.COLLECTIONS:
            obj = core.COLLECTIONS[head]
        elif head in core.CLASSES:
            cls = core.CLASSES[head]
            obj = cls.instances.get(cls.latest_id) if cls.latest_id is not None else cls
    if obj is None:
        raise NameError(err("E023", name=path))
    cur = obj
    for m in rest:
        if cur is core.COLLECTIONS.get(head) if isinstance(head, str) else False:
            e = core.collection_member(head, m)
            cur = e.get("value") if e else None
        elif isinstance(cur, core.AilInstance):
            e = core.find_member(cur, m)
            if e is None:
                e = core.find_member(cur.cls, m) if cur.cls else None
            cur = e.get("value") if e else None
        elif isinstance(cur, core.AilClass):
            e = core.find_member(cur, m)
            cur = e.get("value") if e else None
        elif isinstance(cur, dict):
            if "members" in cur and m in cur["members"]:
                cur = cur["members"][m].get("value")
            elif m in cur:
                cur = cur[m]
            else:
                e = core.collection_member(head, m) if head in core.COLLECTIONS else None
                cur = e.get("value") if e else None
        else:
            cur = None
        if cur is None:
            raise NameError(err("E023", name=path))
    if cur is None:
        raise NameError(err("E023", name=path))
    return cur


def set_dotted(path, value, g):
    head, rest = _split_member(path)
    if not rest:
        setname(path, value, g)
        return
    obj = None
    try:
        obj = getname(head, g)
    except (NameError, KeyError):
        if head in core.COLLECTIONS:
            obj = head
        elif head in core.CLASSES:
            obj = core.CLASSES[head]
    if obj is None:
        if head in core.COLLECTIONS:
            obj = head
        else:
            raise NameError(err("E045", value=path))
    if len(rest) > 1:
        obj = get_member(obj, rest[0])
        rest = rest[1:]
    set_member(obj, rest[0], value)


def getvar(name, g):
    return getname(name, g)


def index(value, i):
    if isinstance(value, (list, str)):
        try:
            return value[int(i)]
        except (IndexError, ValueError):
            raise IndexError(err("E065", i=i))
    raise TypeError(err("E066", type=type(value).__name__))


def index_set_value(target, i, value):
    if not isinstance(target, list):
        raise TypeError(err("E067"))
    try:
        target[int(i)] = value
    except (IndexError, ValueError):
        raise IndexError(err("E065", i=i))


def index_set(path, i, value, g):
    target = getname(path, g) if "." not in path else get_dotted(path, g)
    index_set_value(target, i, value)


# ---------------- 函数条目 ----------------
def make_entry(name, pyfn, params, decorator=None, owner=None,
               collection=None, instance=None, kind="ail"):
    return {
        "key": name, "kind": kind, "python": pyfn,
        "params": list(params or []), "decorator": decorator,
        "owner": owner, "collection": collection, "instance": instance,
        "globals": getattr(pyfn, "__globals__", None),
    }


def register_func(name, pyfn, params, decorator=None):
    entry = make_entry(name, pyfn, params, decorator)
    FUNCS[name] = entry
    return entry


def register_collection_func(coll, name, pyfn, params, decorator=None):
    entry = make_entry(f"{coll}.{name}", pyfn, params, decorator,
                       owner=coll, collection=coll)
    FUNCS[f"{coll}.{name}"] = entry
    core.add_collection_func(coll, name, entry)
    return entry


def register_instance_func(target, name, pyfn, params, decorator=None,
                           collection=None):
    entry = make_entry(getattr(target, "name", None) + "." + name if getattr(target, "name", None) else name,
                       pyfn, params, decorator,
                       owner=getattr(target, "name", None),
                       collection=collection or getattr(target, "collection", None),
                       instance=target if isinstance(target, core.AilInstance) else None)
    core.set_func(target, name, entry)
    return entry


def register_class_func(target, name, pyfn, params, decorator=None,
                        collection=None):
    entry = make_entry(getattr(target, "name", None) + "." + name if getattr(target, "name", None) else name,
                       pyfn, params, decorator,
                       owner=target.name, collection=collection or getattr(target, "collection", None))
    core.set_func(target, name, entry)
    return entry


def _nearest_return(name):
    if name in FUNCS:
        v = last_return.get(name)
        if v is not None:
            return v
        return last_value
    return None


def call_python(fn, args):
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args)
    required = [n for n, p in params.items()
                if p.default is p.empty
                and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    if len(required) == len(params) and len(required) - 1 == len(args):
        return fn(fn, *args)
    return fn(*args)


def call_entry(entry, args, name=None, instance=None):
    global last_value
    if entry.get("kind") == "py":
        result = call_python(entry["python"], args)
        last_value = result
        last_return[name] = result
        return result
    if entry.get("kind") == "py_class":
        return entry["python"](*args)
    name = name or entry.get("key")
    decorator = entry.get("decorator")
    dec_target = None
    if isinstance(decorator, (tuple, list)) and len(decorator) >= 2:
        dec_target = decorator[1]
    params = entry.get("params") or []
    args = list(args or [])
    if not args and len(params) == 1:
        v = last_return.get(dec_target) if dec_target else None
        if v is None:
            v = _nearest_return(name)
        if v is None:
            raise TypeError(err("E049", name=name))
        args = [v]
    if len(params) != len(args):
        raise TypeError(err("E050", name=name, count=len(params), given=len(args)))
    pyfn = entry.get("python")
    local = dict(zip(params, args))
    _FRAMES.append(local)
    ctx = instance or entry.get("instance")
    if ctx is None and entry.get("owner"):
        owner = entry["owner"]
        if owner in core.CLASSES:
            ctx = core.CLASSES[owner]
    collection = entry.get("collection") or getattr(ctx, "collection", None) or entry.get("owner")
    pushed = False
    if ctx is not None or collection:
        core.push_context(ctx, collection)
        pushed = True
    try:
        result = pyfn(*args)
    finally:
        if pushed:
            core.pop_context()
        _FRAMES.pop()
    last_value = result
    if isinstance(decorator, (tuple, list)) and decorator and decorator[0] == "@@":
        last_return[dec_target] = result
    last_return[name] = result
    return result


def _entry_globals(entry):
    g = entry.get("globals")
    if g:
        return g
    fn = entry.get("python")
    if callable(fn):
        return getattr(fn, "__globals__", {})
    return {}


def _builtin(name, args):
    if name == "len":
        return float(len(args[0])) if args else 0.0
    if name == "int":
        return int(args[0]) if args else 0
    if name == "float":
        return float(args[0]) if args else 0.0
    if name == "str":
        return show(args[0]) if args else ""
    if name == "bool":
        return bool(args[0]) if args else False
    if name == "abs":
        return abs(args[0])
    if name == "round":
        return round(*args)
    if name == "sum":
        return sum(args[0])
    if name == "min":
        return min(args[0]) if len(args) == 1 else min(args)
    if name == "max":
        return max(args[0]) if len(args) == 1 else max(args)
    if name == "sorted":
        return sorted(args[0])
    if name == "list":
        return list(args[0]) if args else []
    if name == "tuple":
        return tuple(args[0]) if args else ()
    if name == "dict":
        return dict(args[0]) if args else {}
    if name == "set":
        return set(args[0]) if args else set()
    if name == "type":
        return type(args[0]).__name__ if args else ""
    if name == "ord":
        return ord(args[0])
    if name == "chr":
        return chr(int(args[0]))
    if name == "repr":
        return repr(args[0])
    if name == "hash":
        return hash(args[0])
    if name == "hex":
        return hex(int(args[0]))
    if name == "oct":
        return oct(int(args[0]))
    if name == "input":
        raise KeyError(err("E003"))
    raise NameError(err("E048", name=name))


_LIST_METHODS = ("forward", "append", "pop", "remove", "insert", "clear",
                 "extend", "copy")


def _call_list_method(target, method, args, name, head):
    """列表方法；remove 按索引删除（AIL 约定）。"""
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
    return res(name, result)


def call_dynamic(name, args, g):
    global last_value
    if name == "callback":
        return run_callback()
    if name.endswith(".init"):
        base = name[:-5]
        if base in core.COLLECTIONS:
            import copy as _copy
            col = core.COLLECTIONS[base]
            snap = {
                "members": {
                    k: {"type": e.get("type"),
                        "value": _copy.deepcopy(e.get("value"))}
                    for k, e in (col.get("members") or {}).items()
                },
                "funcs": dict(col.get("funcs") or {}),
            }
            return res(name, snap)
        result = instantiate(base, args or [])
        return res(name, result)
    found, v = _frame_get(name)
    if found and isinstance(v, dict) and ("python" in v or "params" in v):
        return call_entry(v, args, name)
    if "." in name:
        head, method = name.rsplit(".", 1)
        pkg = core.PACKAGES.get(head)
        if pkg is not None:
            return call_package_func(pkg, method, args or [], name)
        target = None
        try:
            target = getname(head, g)
        except (NameError, KeyError):
            target = None
        if target is None and head in core.CLASSES:
            cls = core.CLASSES[head]
            target = cls.instances.get(cls.latest_id) if cls.latest_id is not None else cls
        if target is None and head in core.COLLECTIONS:
            target = core.COLLECTIONS[head]
        if target is None:
            cur = core.current_instance()
            if cur is not None:
                hf = core.find_func(cur, head)
                mf = core.find_func(cur, method)
                if hf is not None and mf is not None:
                    return call_entry(mf, args, name, cur)
        if isinstance(target, list) and method in _LIST_METHODS:
            return _call_list_method(target, method, args, name, head)
        if method == "get":
            val = args[0] if args else target
            setname(head, val, g)
            return res(name, val)
        if isinstance(target, (core.AilInstance, core.AilClass)):
            if method == "run":
                inst = target
                if isinstance(inst, core.AilClass):
                    inst = inst.instances.get(inst.latest_id)
                result = run_instance(inst, None)
                last_return[name] = result
                return result
            if method == "get":
                val = args[0] if args else target
                setname(head, val, g)
                return res(name, val)
            if method == "id":
                result = target.id if isinstance(target, core.AilInstance) else target
                return res(name, result)
            if method == "with":
                if args:
                    target.parent = args[0]
                return target
            if method == "new":
                if isinstance(target, core.AilClass):
                    inst_id = args[0] if args and isinstance(args[0], (int, float)) else 0
                    inst = core.ensure_instance(target, int(inst_id))
                    return res(name, inst)
            f = core.find_func(target, method)
            if f is not None:
                return call_entry(f, args, name, target)
        if isinstance(target, dict) and "funcs" in target:
            f = target["funcs"].get(method)
            if f is not None:
                return call_entry(f, args, name)
        if head in core.CLASSES:
            f = core.find_func(core.CLASSES[head], method)
            if f is not None:
                return call_entry(f, args, name, core.CLASSES[head])
        if head in core.COLLECTIONS:
            f = core.collection_func(head, method)
            if f is not None:
                return call_entry(f, args, name)
        # 命名空间导入的函数（train_mai.main / np.sum）
        entry = FUNCS.get(name)
        if entry is not None:
            return call_entry(entry, args, name)
        raise NameError(err("E048", name=name))

    entry = FUNCS.get(name)
    instance_ctx = None
    if entry is None:
        pkg = core.current_package()
        if pkg is not None:
            pe = pkg.funcs.get(name)
            if pe is not None:
                return call_entry(pe, args, name)
    if entry is None:
        cur = core.current_instance()
        if cur is not None:
            entry = core.find_func(cur, name)
            instance_ctx = cur
        if entry is None:
            coll = core.current_collection()
            if coll:
                entry = core.collection_func(coll, name)
        if entry is None and name in core.CLASSES:
            cls = core.CLASSES[name]
            if args:
                inst_id = int(args[0]) if isinstance(args[0], (int, float)) else 0
            else:
                inst_id = cls.latest_id if cls.latest_id is not None else 0
            inst = core.ensure_instance(cls, inst_id)
            return res(name, inst)
    if entry is None:
        try:
            return _builtin(name, args or [])
        except NameError:
            raise NameError(err("E048", name=name))
    return call_entry(entry, args, name, instance_ctx)


def res(name, value):
    global last_value
    last_value = value
    last_return[name] = value
    return value


# ---------------- 类/实例/块 ----------------
def _num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return int(v)
    return None


def spec_default(spec, g=None):
    g = g or {}
    if spec is None:
        return MISSING
    if not isinstance(spec, (tuple, list)):
        return spec
    kind = spec[0]
    if kind == "member":
        _, owner, member = spec
        if owner in core.COLLECTIONS:
            e = core.collection_member(owner, member)
            if e is not None:
                return e.get("value")
        try:
            obj = getname(owner, g)
        except Exception:
            obj = core.CLASSES.get(owner)
        if obj is not None:
            e = core.find_member(obj, member) if isinstance(obj, (core.AilInstance, core.AilClass)) else None
            if e is not None:
                return e.get("value")
        return MISSING
    if kind == "call":
        _, owner, member = spec
        e = core.collection_func(owner, member)
        if e is not None:
            return e
        try:
            obj = getname(owner, g)
        except Exception:
            obj = core.CLASSES.get(owner)
        if obj is not None:
            f = core.find_func(obj, member) if isinstance(obj, (core.AilInstance, core.AilClass)) else None
            if f is not None:
                return f
        return MISSING
    if kind == "expr":
        fn = spec[1]
        try:
            return fn()
        except Exception:
            return MISSING
    if kind == "value":
        return spec[1]
    return MISSING


def _normalize_specs(specs):
    out = []
    for s in specs or []:
        if isinstance(s, dict):
            out.append(s)
    return out


def expand_specs(specs):
    out = []
    for s in specs or []:
        if isinstance(s, dict) and s.get("all"):
            coll = s["all"]
            c = core.COLLECTIONS.get(coll) or {}
            for name in c.get("members", {}):
                out.append({"name": name, "default": ("member", coll, name)})
        elif isinstance(s, dict):
            out.append(s)
    return out


def bind_specs(specs, args, g, inst=None):
    values = {}
    for i, p in enumerate(specs or []):
        name = p.get("name")
        if args is not None and i < len(args) and args[i] is not None:
            values[name] = args[i]
            continue
        if inst is not None:
            e = core.find_member(inst, name)
            if e is not None:
                values[name] = e.get("value")
                continue
        v = spec_default(p.get("default"), g)
        values[name] = v if v is not MISSING else 0
    return values


def _apply_desc_members_funcs(target, collection, desc, inst=None):
    if not desc:
        return None
    members = desc.get("members") or []
    if members:
        # 成员右值按声明顺序在类/实例上下文里求值（可引用前面的成员/参数）
        core.push_context(
            target if isinstance(target, (core.AilInstance, core.AilClass))
            else None,
            collection)
        try:
            for kind, name, val in members:
                if (isinstance(val, tuple) and len(val) == 2
                        and val[0] == "__thunk__"):
                    val = val[1]()
                if isinstance(target, (core.AilInstance, core.AilClass)):
                    core.set_member(target, name, kind, val)
                elif collection:
                    core.add_collection_member(collection, name, kind, val)
        finally:
            core.pop_context()
    for name, pyfn, params, deco in desc.get("funcs") or []:
        if isinstance(target, core.AilInstance):
            entry = register_instance_func(target, name, pyfn, params, deco, collection)
        elif isinstance(target, core.AilClass):
            entry = register_class_func(target, name, pyfn, params, deco, collection)
        elif collection:
            entry = register_collection_func(collection, name, pyfn, params, deco)
        else:
            continue
        if isinstance(target, (core.AilInstance, core.AilClass)):
            pass
        _ = entry
    return desc.get("body")


def define_class_chain(base, collection, specs, parent, desc, g):
    specs = expand_specs(specs)
    pkg = core.current_package()
    if pkg is not None and collection is None:
        internal = pkg.classes.get(base)
        if internal is None:
            internal = pkg.prefix + base
            pkg.classes[base] = internal
        base = internal
    if isinstance(parent, str):
        if pkg is not None and parent in pkg.classes:
            parent = pkg.classes[parent]
        if isinstance(parent, str) and parent in core.CLASSES:
            parent = core.CLASSES[parent]
    cls = core.define_class(base, collection, specs, parent, replace=True)
    cls.package = pkg
    if collection:
        core.collection(collection).setdefault("classes", {})[base] = cls
    if desc is not None:
        body = _apply_desc_members_funcs(cls, collection, desc, inst=None)
        cls.body = body
        if body is not None:
            frame = bind_specs(cls.params, None, g, inst=None)
            if frame:
                _FRAMES.append(frame)
            core.push_context(cls, collection)
            try:
                body()
            finally:
                core.pop_context()
                if frame:
                    _FRAMES.pop()
    return cls


def run_instance(inst, param_args=None):
    if inst is None:
        return None
    cls = inst.cls
    frame = None
    if cls and cls.params:
        frame = {}
        for i, p in enumerate(cls.params):
            name = p.get("name")
            if param_args is not None and i < len(param_args):
                frame[name] = param_args[i]
                continue
            e = core.find_member(inst, name)
            if e is not None:
                frame[name] = e.get("value")
                continue
            v = spec_default(p.get("default"))
            frame[name] = v if v is not MISSING else 0
    if frame:
        _FRAMES.append(frame)
    core.push_context(inst, inst.collection)
    try:
        if inst.body is not None:
            return inst.body()
        return None
    finally:
        core.pop_context()
        if frame:
            _FRAMES.pop()


def amp_instance(base, collection, call_args, methods, desc, g):
    methods = methods or []
    # 包片段：&ga()（当前包或全局唯一）与 &包别名.片段(...)/.类...
    if collection is None:
        if desc is None and not methods and call_args is not None:
            owner = _package_piece_owner(base)
            if owner is not None:
                return run_piece(owner, base, call_args)
        pkg = core.PACKAGES.get(base)
        if pkg is not None:
            ensure_executed(pkg)
            if not methods:
                return None
            first, fargs = methods[0]
            if first in pkg.pieces and desc is None:
                return run_piece(pkg, first, fargs if fargs is not None else (call_args or []))
            if first in pkg.classes:
                internal = pkg.classes[first]
                core.push_context(None, None, pkg)
                try:
                    inst = amp_instance(internal, None, call_args, methods[1:], desc, g)
                    if desc is not None and inst is not None:
                        run_instance(inst, None)
                finally:
                    core.pop_context()
                return inst
            return None
    curpkg = core.current_package()
    if curpkg is not None and collection is None:
        mapped = curpkg.classes.get(base)
        if mapped is not None:
            base = mapped
    def method_args(name):
        for m, a in methods:
            if m == name:
                return a
        return None
    def has_method(name):
        return any(m == name for m, _ in methods)
    cls = core.get_class(base)
    if cls is None:
        if collection:
            # 变体：X.&xx.with(y).id(1) —— 未声明过的类在集合里就地定义
            cls = core.define_class(base, collection)
            core.collection(collection).setdefault("classes", {})[base] = cls
        else:
            raise NameError(err("E006", name=base))
    with_args = method_args("with")
    if with_args:
        cls.parent = with_args[0]
    id_args = method_args("id")
    run_args = method_args("run")
    inst_id = None
    if id_args:
        inst_id = _num(id_args[0])
        if inst_id is None and len(id_args) >= 2:
            inst_id = _num(id_args[1])
    elif run_args:
        if len(run_args) >= 1:
            inst_id = _num(run_args[0])
        if inst_id is None and len(run_args) >= 2:
            inst_id = _num(run_args[-1])
    elif call_args is not None and not cls.params and len(call_args) == 1:
        inst_id = _num(call_args[0])
    if inst_id is None:
        if has_method("run") and cls.latest_id is not None:
            inst_id = cls.latest_id
        else:
            inst_id = 0
    run_mode = has_method("run")
    param_values = call_args if (run_mode and cls.params) else None
    inst = core.ensure_instance(cls, inst_id)
    if desc is not None:
        body = _apply_desc_members_funcs(inst, collection or cls.collection, desc, inst=inst)
        inst.body = body
        return inst
    if run_mode:
        if cls.params and run_args:
            inst_id2 = _num(run_args[0])
            if inst_id2 is not None and inst_id2 != inst_id:
                inst = core.ensure_instance(cls, inst_id2)
        return run_instance(inst, param_values)
    return inst


def amp_expr(base, call_args, methods, g):
    methods = methods or []
    # 包片段/包类引用表达式
    pkg = core.PACKAGES.get(base)
    if pkg is None and not methods and call_args is not None:
        owner = _package_piece_owner(base)
        if owner is not None:
            return run_piece(owner, base, call_args)
    if pkg is not None:
        if not methods:
            return None
        first, fargs = methods[0]
        if first in pkg.pieces:
            return run_piece(pkg, first, fargs if fargs is not None else (call_args or []))
        if first in pkg.classes:
            ensure_executed(pkg)
            internal = pkg.classes[first]
            core.push_context(None, None, pkg)
            try:
                return amp_instance(internal, None, call_args, methods[1:], None, g)
            finally:
                core.pop_context()
        return None
    curpkg = core.current_package()
    if curpkg is not None:
        mapped = curpkg.classes.get(base)
        if mapped is not None:
            base = mapped
    obj = None
    if base in core.CLASSES:
        cls = core.CLASSES[base]
        obj = cls.instances.get(cls.latest_id) if cls.latest_id is not None else cls
    if obj is None:
        try:
            obj = getname(base, g)
        except (NameError, KeyError):
            obj = None
    if obj is None:
        if base == "exit":
            return run_exit_statement(call_args or [], terminate=False)
        raise NameError(err("E006", name=base))
    # 开头的括号调用（&xx(1)）：methods 里用 ("__call__", args) 表示
    if call_args is not None:
        methods = [("__call__", call_args)] + list(methods)
    for m, vals in methods:
        if m is None:
            continue
        vals = vals or []
        if m == "run":
            inst = obj
            if isinstance(inst, core.AilClass):
                inst = inst.instances.get(inst.latest_id)
            return run_instance(inst, None)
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
                iv = vals[0] if vals and isinstance(vals[0], (int, float)) else 0
                obj = core.ensure_instance(obj, int(iv))
                continue
        if m == "__call__":
            if isinstance(obj, core.AilClass):
                iv = int(vals[0]) if vals and isinstance(vals[0], (int, float)) else (obj.latest_id if obj.latest_id is not None else 0)
                obj = core.ensure_instance(obj, iv)
            elif isinstance(obj, core.AilInstance) and obj.body is not None:
                obj = run_instance(obj, vals)
            continue
        if isinstance(obj, (core.AilInstance, core.AilClass)):
            f = core.find_func(obj, m)
            if f is not None:
                obj = call_entry(f, vals, f"{base}.{m}", obj)
                continue
            e = core.find_member(obj, m)
            if e is not None:
                obj = e.get("value")
                continue
        if m in ("i", "add"):
            obj = call_dynamic(f"{base}.{m}", vals, g)
            continue
    return obj


def instantiate(name, args):
    cls = core.CLASSES.get(name)
    if cls is None:
        raise NameError(err("E044", name=name))
    if args and isinstance(args[0], (int, float)) and not isinstance(args[0], bool):
        inst_id = int(args[0])
    else:
        inst_id = cls.latest_id if cls.latest_id is not None else 0
    return core.ensure_instance(cls, inst_id)


# ---------------- bool / signal ----------------
def define_bool(name, fn):
    """声明动态 bool：每次读取时重新求值 fn（与解释器一致）。"""
    b = core.BOOLS.setdefault(name, {"value": False, "signals": []})
    b["expr"] = fn
    b["negated"] = False
    core.refresh_bool(name)
    return b.get("value")


def set_bool(name, value):
    core.set_bool(name, bool(value))


def toggle_bool(name):
    if name not in core.BOOLS:
        raise NameError(err("E009", name=name))
    core.toggle_bool(name)


def add_signal(name, target, arg_fns):
    core.add_signal(name, target, arg_fns)
    core.SIGNAL_INVOKER = _signal_invoker


def _signal_invoker(target, arg_fns):
    vals = []
    for fn in (arg_fns or []):
        try:
            vals.append(fn())
        except Exception:
            pass
    if target in core.CLASSES:
        cls = core.CLASSES[target]
        inst = cls.instances.get(cls.latest_id) if cls.latest_id is not None else None
        if inst is not None:
            return run_instance(inst, vals)
        return None
    entry = FUNCS.get(target)
    g = _entry_globals(entry) if entry else {}
    return call_dynamic(target, vals, g)


core.SIGNAL_INVOKER = _signal_invoker


# ---------------- &main / &exit / &try ----------------
def register_main(body):
    core.MAIN_DEF = {"body": body}


def run_main():
    if core.MAIN_DEF:
        return core.MAIN_DEF["body"]()
    return None


def register_exit(params, body):
    core.EXIT_DEF = {"params": list(params or []), "body": body}


def run_exit(args, g=None, terminate=True):
    values = list(args or [])
    d = core.EXIT_DEF
    if d:
        params = d.get("params") or []
        local = {}
        for i, p in enumerate(params):
            if i < len(values):
                local[p] = values[i]
        if local:
            _FRAMES.append(local)
        try:
            d["body"]()
        finally:
            if local:
                _FRAMES.pop()
    if terminate:
        raise SystemExit(0)
    return None


def run_exit_statement(args, terminate=True):
    return run_exit(args, terminate=terminate)


def register_try(param, cases):
    """cases: [(codes, body_fn), ...]"""
    core.TRY_DEF = {
        "param": param or "e",
        "cases": [{"codes": list(codes), "body": fn} for codes, fn in cases],
    }
    core.CALLBACK = None


def run_callback():
    cb = core.CALLBACK
    if cb is None:
        raise RuntimeError(err("E008", stmt="callback()"))
    _TRY_BUSY[0] = True
    try:
        return cb()
    finally:
        _TRY_BUSY[0] = False


def handle_try_exception(exc, rerun):
    import re
    d = core.TRY_DEF
    if not d or _TRY_BUSY[0]:
        return None
    text = str(exc)
    m = re.search(r"\[([A-Z]+\d+)\]", text)
    code = m.group(1) if m else None
    if code is None and isinstance(exc, KeyError) and exc.args:
        m = re.search(r"\[([A-Z]+\d+)\]", str(exc.args[0]))
        code = m.group(1) if m else None
    if code is None:
        return None
    for c in d.get("cases") or []:
        if code in c["codes"]:
            _TRY_BUSY[0] = True
            old_cb = core.CALLBACK
            core.CALLBACK = rerun
            _CALLBACK_RESULT[0] = None
            param = d.get("param", "e")
            _FRAMES.append({param: code})
            core.push_context(None, None)
            try:
                c["body"]()
            finally:
                core.pop_context()
                _FRAMES.pop()
                core.CALLBACK = old_cb
                _TRY_BUSY[0] = False
            return True
    return None


def run_guarded(fn, g=None):
    if core.TRY_DEF is None:
        return fn()
    try:
        return fn()
    except SystemExit:
        raise
    except BaseException as exc:
        if handle_try_exception(exc, fn):
            return _CALLBACK_RESULT[0]
        raise


# ---------------- 层/训练/IO ----------------
def _nn_state():
    try:
        from nn import nn_state
        return nn_state
    except Exception:
        return None


def set_layer(name, rows):
    LAYERS[name] = rows
    ns = _nn_state()
    if ns is not None:
        try:
            ns.LAYER_dictionary[name] = rows
        except Exception:
            pass


def train_set(cls, member, value):
    TRAIN_CLASS.setdefault(cls, {})[member] = {"value": value}
    ns = _nn_state()
    if ns is not None:
        try:
            ns.TRAIN_class.setdefault(cls, {})[member] = {"value": value}
        except Exception:
            pass


def read_input():
    return builtins.input()


def invalid_input():
    raise KeyError(err("E003"))


def save(path):
    print(f"[save] {path}")


def path_str(value):
    return value if isinstance(value, str) else show(value)


# ---------------- 路径/导入 ----------------
def _root_dirs():
    dirs = [os.getcwd()]

    def add(directory):
        if directory and directory not in dirs:
            dirs.append(directory)
    try:
        if getattr(sys, "frozen", False):
            add(os.path.dirname(os.path.abspath(sys.executable)))
    except Exception:
        pass
    try:
        add(getattr(sys, "_MEIPASS", None))
    except Exception:
        pass
    try:
        add(os.path.dirname(os.path.abspath(sys.argv[0])))
    except Exception:
        pass
    return dirs


def resolve_path(rel):
    for root in _root_dirs():
        for path in (os.path.join(root, rel),
                     os.path.join(root, "packages", rel),
                     os.path.join(root, rel.replace("/", os.sep))):
            if os.path.isfile(path):
                return os.path.abspath(path)
    path = os.path.abspath(rel)
    return path if os.path.isfile(path) else None


def _load_py_module(path):
    name = "_ail_import_" + "".join(
        ch if ch.isalnum() else "_" for ch in os.path.splitext(path)[0])
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def import_python(rel, namespace=None, attribute=None):
    path = resolve_path(rel)
    if path is None:
        raise FileNotFoundError(err("E004", path=rel))
    module = _load_py_module(path)
    for name, obj in vars(module).items():
        if name.startswith("_"):
            continue
        if inspect.isroutine(obj):
            if name in FUNCS:
                continue
            FUNCS[name] = {"kind": "py", "python": obj, "params": [], "decorator": None}
        elif isinstance(obj, type):
            if name not in core.CLASSES:
                core.CLASSES[name] = obj
    if namespace:
        for name, obj in vars(module).items():
            if name.startswith("_"):
                continue
            if inspect.isroutine(obj):
                FUNCS.setdefault(namespace + "." + name, FUNCS.get(name))
            elif isinstance(obj, type):
                core.CLASSES.setdefault(namespace, {})[name] = {
                    "type": "py_class", "value": obj}


def import_ail(module_name, namespace=None, attribute=None):
    module = importlib.import_module(module_name)
    api = getattr(module, "AI_API", None) or {}
    for name, meta in (api.get("functions") or {}).items():
        if not meta:
            continue
        fn, nparams, decorator = meta
        if fn is None:
            continue
        entry = make_entry(name, fn, [f"_a{i}" for i in range(nparams)],
                           decorator, kind="ail")
        target = name if namespace is None else namespace + "." + name
        FUNCS[target] = entry
        if namespace is not None and attribute:
            FUNCS.setdefault(name, entry)
    if attribute:
        for name, value in (api.get("vars") or {}).items():
            target = name if namespace is None else namespace + "." + name
            IMPORTED_VARS[target] = value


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
        x = layer.forward(x, activate)
    return x.tolist()
