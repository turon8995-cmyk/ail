"""AIL 编译产物运行时（ailrt）。

语义严格对齐现有解释器（advanced_syntax / tools / py_import / nn）：
- 所有数值运算结果最终是 float；
- 变量名会被编译器 mangle 成 v_xxx / 参数 _p_xxx，所以这里按 AIL 原名查表；
- 实例是 dict：{member: {"type": ..., "value": ...}}，与解释器完全相同，
  因此 print(实例) 的输出也能一致。
"""
import builtins
import importlib
import importlib.util
import inspect
import numbers
import os
import sys

# ---------------- 全局状态（对应解释器的各个 dictionary） ----------------
LAYERS = {}            # layer_auto 定义：name -> [(in, out), ...]
TRAIN_CLASS = {}       # CLASS: train 成员
CLASSES = {}           # 类表：name -> {member: {"type","value"}}
FUNCS = {}             # 动态调用注册表：name -> {"fn","nparams","decorator","kind"}
IMPORTED_VARS = {}     # import ... with attribute 带进来的变量（原名或 ns.name）

last_value = None
last_return = {}
pending_main = False
pending_finish = False

BUILTIN_FUNCTIONS = {}
for _name in ("abs", "bool", "chr", "dict", "float", "hash", "hex",
              "int", "len", "list", "max", "min", "oct", "ord", "print",
              "repr", "round", "set", "sorted", "str", "sum", "tuple", "type"):
    BUILTIN_FUNCTIONS[_name] = getattr(builtins, _name)


# ---------------- 打印 / 数值 ----------------
def show(value):
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(show(x) for x in value) + "]"
    if isinstance(value, dict):
        return str(value)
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
    """复刻解释器 eval_expr 对“函数调用结果”的再解释：

    - 纯数字列表会被拆成 token 后整体当数值 → 变成第一个元素的 float；
    - 空列表 / 含字符串的列表 → 解释器会报错；
    - 其它对象（层列表、dict 等）原样返回。
    """
    if isinstance(result, list):
        if not result:
            raise SyntaxError("无法求值: []")
        if all(isinstance(x, (int, float)) and not isinstance(x, bool)
               for x in result):
            return float(result[0])
        if all(isinstance(x, (int, float, str)) and not isinstance(x, bool)
               for x in result):
            raise SyntaxError("无法求值: 含字符串的列表")
        return result
    return numify(result)


def invalid_input():
    # 解释器 input() 无参分支找 BUILTIN_FUNCTIONS["input"]，那里没有 input
    raise KeyError("input")


def invalid_list_literal():
    raise SyntaxError("列表字面量只能出现在声明/赋值右侧")


def invalid_unary_minus():
    raise SyntaxError("一元负号只支持整个表达式为 -数字")


def add(a, b):
    if isinstance(a, str) or isinstance(b, str):
        return _cat(a) + _cat(b)
    return a + b


def _cat(v):
    if isinstance(v, str):
        return v
    return show(v)


# ---------------- 变量 / 成员 ----------------
def getvar(name, g):
    key = "v_" + name
    if key in g:
        return g[key]
    if name in IMPORTED_VARS:
        return IMPORTED_VARS[name]
    raise NameError(f"未定义变量: {name}")


def get_member(obj, member):
    """类实例作为函数参数时的成员读取（解释器走 CALL_STACK + dict）。"""
    if isinstance(obj, dict) and member in obj:
        entry = obj[member]
        if isinstance(entry, dict) and "value" in entry:
            return entry["value"]
    raise NameError(f"无法读取成员: {member}")


def set_member(obj, member, value):
    if isinstance(obj, dict):
        if member in obj and isinstance(obj[member], dict) \
                and "value" in obj[member]:
            obj[member]["value"] = value
            return
        obj[member] = {"type": "any", "value": value}
        return
    raise NameError(f"无法赋值成员: {member}")


def get_dotted(path, g):
    if "." not in path:
        return getvar(path, g)
    base, member = path.split(".", 1)
    v = g.get("v_" + base)
    if isinstance(v, dict) and member in v:
        entry = v[member]
        if isinstance(entry, dict) and "value" in entry:
            return entry["value"]
    if path in IMPORTED_VARS:
        return IMPORTED_VARS[path]
    cls = CLASSES.get(base)
    if cls and member in cls:
        entry = cls[member]
        if isinstance(entry, dict) and "value" in entry:
            return entry["value"]
    raise NameError(f"无法读取: {path}")


def set_dotted(path, value, g):
    if "." not in path:
        raise NameError(f"无法赋值: {path}")
    base, member = path.split(".", 1)
    inst = g.get("v_" + base)
    if isinstance(inst, dict) and member in inst:
        if isinstance(inst[member], dict) and "value" in inst[member]:
            inst[member]["value"] = value
            return
    if isinstance(inst, dict):
        inst[member] = {"type": "any", "value": value}
        return
    cls = CLASSES.get(base)
    if cls and member in cls:
        cls[member]["value"] = value
        return
    raise NameError(f"无法赋值: {path}")


# ---------------- 数组下标 ----------------
def index(value, i):
    if isinstance(value, (list, str)):
        try:
            return value[int(i)]
        except IndexError:
            raise IndexError(f"下标越界: [{i}]")
    raise TypeError(f"不能下标访问: {type(value).__name__}")


def index_set(path, i, value, g):
    target = getvar(path, g) if "." not in path else get_dotted(path, g)
    index_set_value(target, i, value)


def index_set_value(target, i, value):
    if not isinstance(target, list):
        raise TypeError(f"不是数组，不能下标赋值")
    try:
        target[int(i)] = value
    except IndexError:
        raise IndexError(f"下标越界: [{i}]")


# ---------------- 类 / 实例 ----------------
def class_set(cls, member, kind, value):
    CLASSES.setdefault(cls, {})[member] = {"type": kind, "value": value}


def _nn_state():
    """与项目里的 nn/nn_state.py 同步：main.ail 里的训练函数会直接读它。"""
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


def train_set(cls, member, raw):
    TRAIN_CLASS.setdefault(cls, {})[member] = {"value": raw}
    ns = _nn_state()
    if ns is not None:
        try:
            ns.TRAIN_class.setdefault(cls, {})[member] = {"value": raw}
        except Exception:
            pass


def class_set_func(cls, member, fn, nparams, decorator=None):
    CLASSES.setdefault(cls, {})[member] = {"type": "def", "value": fn}
    FUNCS[cls + "." + member] = {
        "kind": "ail", "fn": fn, "nparams": nparams, "decorator": decorator,
    }


def instance_of(cls):
    if cls not in CLASSES:
        raise NameError(f"未定义类: {cls}")
    out = {}
    for member, entry in CLASSES[cls].items():
        if entry.get("type") == "def":
            continue
        out[member] = {"type": entry.get("type"), "value": entry.get("value")}
    return out


def _shape_rows(name):
    return LAYERS.get(name)


def instantiate(class_path, args):
    parts = class_path.split(".")
    if len(parts) == 2:
        namespace, class_name = parts
        entry = CLASSES.get(namespace, {}).get(class_name)
        if isinstance(entry, dict) and entry.get("type") == "py_class":
            cls = entry["value"]
            if args and len(args) == 1 and isinstance(args[0], str):
                shape = _shape_rows(args[0])
                if shape is not None:
                    return [cls(i, o) for i, o in shape]
            try:
                return cls(*args)
            except TypeError:
                return cls
        if class_name in CLASSES and class_name != namespace:
            return instance_of(class_name)
    elif class_path in CLASSES:
        return instance_of(class_path)
    raise NameError(f"未定义类: {class_path}")


# ---------------- 调用追踪（对应 last_value / last_return） ----------------
def res(name, value, decorator=None):
    global last_value
    last_value = value
    last_return[name] = value
    if decorator:
        if isinstance(decorator, (tuple, list)):
            # 只有 @@ 才把结果回写给被装饰目标（@名字 只负责取它的返回值）
            if decorator[0] == "@@":
                last_return[decorator[1]] = value
        else:
            last_return[decorator] = value
    return value


def lr_get(name, decorator=None):
    if decorator:
        target = decorator[1] if isinstance(decorator, (tuple, list)) else decorator
        value = last_return.get(target)
        if value is not None:
            return value
    value = last_return.get(name)
    if value is None:
        value = last_value
    if value is None:
        raise TypeError(f"{name} 需要 1 个参数，但没有可用的上一个函数返回值")
    return value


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


def forward(net, x=None):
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


def call_dynamic(name, args, g):
    if name.endswith(".init"):
        return res(name, instantiate(name[:-5], args))
    if "." in name:
        base, method = name.rsplit(".", 1)
        target = g.get("v_" + base)
        if isinstance(target, list) and method == "forward":
            return res(name, forward(target, args[0] if args else None))
    entry = FUNCS.get(name)
    if entry is None:
        builtin_fn = BUILTIN_FUNCTIONS.get(name)
        if builtin_fn is not None:
            return builtin_fn(*args)
        raise NameError(f"未定义函数: {name}")
    if not args and entry["nparams"] == 1:
        args = [lr_get(name, entry.get("decorator"))]
    if entry["kind"] == "py":
        return res(name, call_python(entry["fn"], args))
    fn = entry["fn"]
    result = fn(*args)
    return res(name, result, entry.get("decorator"))


# ---------------- 导入 ----------------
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
        # PyInstaller 单文件 / onedir：打包数据解压在系统临时目录 sys._MEIPASS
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


def import_ail(module_name, namespace, attribute):
    module = importlib.import_module(module_name)
    api = getattr(module, "AI_API", None) or {}
    for name, meta in (api.get("functions") or {}).items():
        if not meta:
            continue
        fn, nparams, decorator = meta
        if fn is None:
            continue
        entry = {"kind": "ail", "fn": fn,
                 "nparams": nparams, "decorator": decorator}
        target = name if namespace is None else namespace + "." + name
        FUNCS[target] = entry
        if namespace is not None and attribute:
            FUNCS.setdefault(name, entry)
    for cls, members in (api.get("classes") or {}).items():
        CLASSES.setdefault(cls, {}).update(members)
    if attribute:
        for name, value in (api.get("vars") or {}).items():
            target = name if namespace is None else namespace + "." + name
            IMPORTED_VARS[target] = value


def import_python(rel, namespace):
    path = resolve_path(rel)
    if path is None:
        raise FileNotFoundError(f"找不到文件: {rel}")
    module = _load_py_module(path)
    for name, obj in vars(module).items():
        if name.startswith("_"):
            continue
        if inspect.isroutine(obj):
            if name in FUNCS:
                continue
            try:
                nparams = len(inspect.signature(obj).parameters)
            except (TypeError, ValueError):
                nparams = 0
            FUNCS[name] = {"kind": "py", "fn": obj,
                           "nparams": nparams, "decorator": None}
        elif isinstance(obj, type):
            if name not in CLASSES:
                CLASSES[name] = {"python": obj}
    if namespace:
        for name, obj in vars(module).items():
            if name.startswith("_"):
                continue
            if inspect.isroutine(obj):
                FUNCS.setdefault(namespace + "." + name, FUNCS.get(name))
        for name, obj in vars(module).items():
            if name.startswith("_") or not isinstance(obj, type):
                continue
            CLASSES.setdefault(namespace, {})[name] = {
                "type": "py_class", "value": obj}


# ---------------- 其余语句 ----------------
def read_input():
    return builtins.input()


def save(path):
    global pending_finish
    if pending_finish:
        pending_finish = False
        return
    print(f"[save] {path}")


def path_str(value):
    if isinstance(value, str):
        return value
    return show(value)
