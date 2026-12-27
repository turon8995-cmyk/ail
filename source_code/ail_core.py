"""AIL 新语法的共享运行时核心。

解释器（advanced_syntax/ail_scene）和 ailc 编译产物（ailrt）共用这一层来保存：
- 集合 X 的成员/函数
- 类（定义、参数、父对象、类成员/函数）
- 实例（成员/函数、父实例、运行体 callable、id）
- bool 变量和 signal 监听
- &main / &exit / &try 的定义

函数条目、运行体 callable 的具体调用方式由各自运行时通过回调/入口处理，
这里只负责数据和查找/继承规则。
"""
import copy

COLLECTIONS = {}        # name -> {"members": {}, "funcs": {}}
CLASSES = {}            # class name -> AilClass
BOOLS = {}              # name -> {"value": bool, "signals": [{"target":..., "args": raw}]}
SIGNALS = {}            # name -> list of {"target": str, "args": raw}
CURRENT = []            # 执行上下文栈：{"instance": AilInstance|None, "collection": str|None, "package": PackageInstance|None}
PACKAGES = {}           # alias -> PackageInstance

MAIN_DEF = None         # {"body": callable, ...}
EXIT_DEF = None         # {"name":..., "params": raw/parsed, "body": callable}
TRY_DEF = None          # {"param": str, "cases": [{"codes": [...], "body": callable, "raw": raw}]}
CALLBACK = None         # 当前 try 的 callback 函数
SIGNAL_INVOKER = None   # callback(target_name, raw_args)
SIG_VALUE_GETTER = None # 可选，编译运行时用来解析 signal 原始参数


class AilClass:
    def __init__(self, name, collection=None, params=None, parent=None):
        self.name = name
        self.collection = collection
        self.params = params or []          # list of {"name":..., "default": spec|None}
        self.parent = parent                # AilInstance / AilClass / None
        self.members = {}                   # name -> {"type":..., "value":...}
        self.funcs = {}                     # name -> runtime function entry
        self.instances = {}                 # id -> AilInstance
        self.latest_id = None
        self.body = None                    # 类体默认运行体（可空）

    def __repr__(self):
        return f"<AilClass {self.name}>"


class AilInstance:
    def __init__(self, cls, id=0, parent=None):
        self.cls = cls
        self.id = id
        self.collection = cls.collection if cls else None
        self.parent = parent                # AilInstance / AilClass / None
        self.members = {}                   # name -> {"type":..., "value":...}
        self.funcs = {}                     # name -> function entry
        self.body = None                    # class/instance body callable

    @property
    def name(self):
        return self.cls.name if self.cls else None

    def __repr__(self):
        return f"<AilInstance {self.name}#{self.id}>"


def reset():
    COLLECTIONS.clear()
    CLASSES.clear()
    BOOLS.clear()
    SIGNALS.clear()
    CURRENT.clear()
    PACKAGES.clear()
    global MAIN_DEF, EXIT_DEF, TRY_DEF, CALLBACK
    MAIN_DEF = EXIT_DEF = TRY_DEF = CALLBACK = None


# ---------- 集合 ----------
def collection(name):
    c = COLLECTIONS.get(name)
    if c is None:
        c = {"members": {}, "funcs": {}}
        COLLECTIONS[name] = c
    return c


def add_collection_member(name, member, kind, value):
    collection(name)["members"][member] = {"type": kind, "value": value}


def add_collection_func(name, member, entry):
    collection(name)["funcs"][member] = entry


def collection_member(name, member):
    c = COLLECTIONS.get(name)
    if not c:
        return None
    return c["members"].get(member)


def collection_func(name, member):
    c = COLLECTIONS.get(name)
    if not c:
        return None
    return c["funcs"].get(member)


# ---------- 类 ----------
def define_class(name, collection_name=None, params=None, parent=None, replace=False):
    cls = CLASSES.get(name)
    if cls is None or replace:
        cls = AilClass(name, collection_name, params, parent)
        CLASSES[name] = cls
    else:
        if collection_name is not None:
            cls.collection = collection_name
        if params is not None:
            cls.params = params
        if parent is not None:
            cls.parent = parent
    return cls


def get_class(name):
    return CLASSES.get(name)


def get_instance(name, id=None):
    cls = CLASSES.get(name)
    if cls is None:
        return None
    if id is None:
        return cls.instances.get(cls.latest_id) if cls.latest_id is not None else None
    return cls.instances.get(id)


def _copy_entry(entry):
    if not isinstance(entry, dict):
        return entry
    e = copy.copy(entry)
    if "value" in e:
        v = e["value"]
        if isinstance(v, (list, dict)):
            try:
                e["value"] = copy.deepcopy(v)
            except Exception:
                pass
    return e


def _parent_of(obj):
    if isinstance(obj, AilInstance):
        return obj.parent if obj.parent is not None else (obj.cls.parent if obj.cls else None)
    if isinstance(obj, AilClass):
        return obj.parent
    return None


def _inherit_into(target, parent):
    """把 parent（实例或类）的成员/函数复制到 target。"""
    seen = set()
    cur = parent
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, AilInstance):
            for k, v in cur.members.items():
                if k not in target.members:
                    target.members[k] = _copy_entry(v)
            for k, v in cur.funcs.items():
                if k not in target.funcs:
                    target.funcs[k] = v
        elif isinstance(cur, AilClass):
            for k, v in cur.members.items():
                if k not in target.members:
                    target.members[k] = _copy_entry(v)
            for k, v in cur.funcs.items():
                if k not in target.funcs:
                    target.funcs[k] = v
        cur = _parent_of(cur)


def ensure_instance(cls, id=0, parent=None, body=None):
    if cls is None:
        return None
    if id in cls.instances:
        inst = cls.instances[id]
        if parent is not None and inst.parent is None:
            inst.parent = parent
            _inherit_into(inst, parent)
        if body is not None:
            inst.body = body
        return inst
    inst = AilInstance(cls, id, parent if parent is not None else cls.parent)
    # 先继承父对象，再复制类自己的成员/函数
    if inst.parent is not None:
        _inherit_into(inst, inst.parent)
    for k, v in cls.members.items():
        inst.members[k] = _copy_entry(v)
    for k, v in cls.funcs.items():
        inst.funcs[k] = v
    if inst.collection is None:
        inst.collection = cls.collection
    if hasattr(cls, "package") and cls.package is not None:
        inst.package = cls.package
    cls.instances[id] = inst
    cls.latest_id = id
    if body is not None:
        inst.body = body
    return inst


def define_instance(name, id=0, collection_name=None, params=None, parent=None, body=None):
    if name not in CLASSES:
        define_class(name, collection_name, params, parent)
    cls = CLASSES[name]
    if collection_name is not None:
        cls.collection = collection_name
    if params is not None:
        cls.params = params
    if parent is not None:
        cls.parent = parent
    return ensure_instance(cls, id, body=body)


def set_member(obj, member, kind, value):
    if isinstance(obj, (AilInstance, AilClass)):
        obj.members[member] = {"type": kind, "value": value}
        return True
    return False


def set_func(obj, member, entry):
    if isinstance(obj, (AilInstance, AilClass)):
        obj.funcs[member] = entry
        return True
    return False


def find_member(obj, member, use_collection=True):
    """在对象（实例/类）的自身、父链、所属集合里找成员，返回 entry 或 None。"""
    if obj is None:
        return None
    seen = set()
    cur = obj
    collection_name = None
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, (AilInstance, AilClass)):
            e = cur.members.get(member)
            if e is not None:
                return e
            if collection_name is None:
                collection_name = getattr(cur, "collection", None)
            if isinstance(cur, AilInstance) and cur.cls is not None and collection_name is None:
                collection_name = cur.cls.collection
            cur = _parent_of(cur)
        else:
            break
    if use_collection and collection_name:
        e = collection_member(collection_name, member)
        if e is not None:
            return e
    return None


def find_func(obj, member, use_collection=True):
    if obj is None:
        return None
    seen = set()
    cur = obj
    collection_name = None
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, (AilInstance, AilClass)):
            e = cur.funcs.get(member)
            if e is not None:
                return e
            if collection_name is None:
                collection_name = getattr(cur, "collection", None)
            if isinstance(cur, AilInstance) and cur.cls is not None and collection_name is None:
                collection_name = cur.cls.collection
            cur = _parent_of(cur)
        else:
            break
    if use_collection and collection_name:
        e = collection_func(collection_name, member)
        if e is not None:
            return e
    return None


def get_attr(obj, member):
    """返回对象/集合的成员值（入口 type=="function"/"def" 也返回值自身）。"""
    e = find_member(obj, member)
    if e is None:
        return None
    return e.get("value")


def set_attr(obj, member, value):
    """设置实例/类的成员（保持声明类别）；未找到时按 any 新增。"""
    if isinstance(obj, (AilInstance, AilClass)):
        e = obj.members.get(member)
        if e is not None:
            e["value"] = value
        else:
            obj.members[member] = {"type": "any", "value": value}
        return
    # 集合
    if isinstance(obj, str):
        c = COLLECTIONS.get(obj)
        if c and member in c["members"]:
            c["members"][member]["value"] = value


def push_context(instance=None, collection_name=None, package=None):
    if collection_name is None and instance is not None:
        collection_name = getattr(instance, "collection", None)
    if package is None:
        package = getattr(instance, "package", None) if instance is not None else None
        if package is None:
            for c in reversed(CURRENT):
                if c.get("package") is not None:
                    package = c.get("package")
                    break
    CURRENT.append({"instance": instance, "collection": collection_name, "package": package})


def pop_context():
    if CURRENT:
        CURRENT.pop()


def current_instance():
    for c in reversed(CURRENT):
        if c.get("instance") is not None:
            return c["instance"]
    return None


def current_collection():
    for c in reversed(CURRENT):
        if c.get("collection"):
            return c["collection"]
    return None


def current_package():
    for c in reversed(CURRENT):
        if c.get("package") is not None:
            return c["package"]
    return None


# ---------- 参数默认值/引用 ----------
def ref_key(owner, member):
    return f"{owner}.{member}"


# ---------- bool / signal ----------
def refresh_bool(name):
    """bool 变量的当前值；带 expr 时每次读取都重新求值（negated 表示 -x 反转）。"""
    b = BOOLS.get(name)
    if b is None:
        return None
    expr = b.get("expr")
    if expr is not None and not b.get("_busy"):
        b["_busy"] = True
        try:
            val = bool(expr())
        finally:
            b["_busy"] = False
        if b.get("negated"):
            val = not val
        old = b.get("value", False)
        b["value"] = val
        if val and not old:
            trigger_signals(name)
    return b.get("value")


def get_bool(name):
    if name not in BOOLS:
        return None
    return refresh_bool(name)


def set_bool(name, value, fire=True):
    value = bool(value)
    b = BOOLS.get(name, {})
    old = b.get("value", False)
    BOOLS[name] = {"value": value, "signals": b.get("signals", [])}
    if value and not old and fire:
        trigger_signals(name)
        return True
    return False


def toggle_bool(name):
    b = BOOLS.get(name)
    if b is None:
        raise KeyError(name)
    old = refresh_bool(name)
    new = not old
    if b.get("expr") is not None:
        b["negated"] = not b.get("negated", False)
    b["value"] = new
    if new and not old:
        trigger_signals(name)
    return new


def add_signal(name, target, args_raw):
    if name not in BOOLS:
        BOOLS[name] = {"value": False, "signals": []}
    BOOLS[name]["signals"].append({"target": target, "args": args_raw})
    SIGNALS.setdefault(name, []).append({"target": target, "args": args_raw})


def trigger_signals(name):
    b = BOOLS.get(name)
    if not b:
        return
    for sig in list(b.get("signals", [])):
        if SIGNAL_INVOKER is not None:
            SIGNAL_INVOKER(sig["target"], sig.get("args"))


def bool_var_names():
    return list(BOOLS.keys())
