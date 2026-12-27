import re

from attributes import *
from base_syntax import *

from tools import *
from ail_errors import err, set_location
STATEMENT_HANDLERS = {}
HANDLER_OWNERS = {}

def register(head, override=False):
    def wrapper(fn):
        old = STATEMENT_HANDLERS.get(head)
        if old is not None and old is not fn and not override:
            raise RuntimeError(
                err("E010", head=repr(head),
                    old=f"{old.__module__}.{old.__name__}",
                    new=f"{fn.__module__}.{fn.__name__}"))
        STATEMENT_HANDLERS[head] = fn
        HANDLER_OWNERS[head] = fn.__module__ + "." + fn.__name__
        return fn
    return wrapper


def execute(stmt):
    if not stmt:
        return None
    line = getattr(stmt, "line", None)
    if line:
        set_location(line, getattr(stmt, "col", None))
    head = stmt[0]
    if len(stmt) > 3 and any(t == "." for t in stmt) and "." not in stmt[0]:
        from base_syntax import merge_dotted
        merged = merge_dotted(stmt)
        if merged != stmt:
            stmt = merged
            head = stmt[0]
    import ail_core as core
    # 包参数设置语句：`game screen 90x10`
    if (head in core.PACKAGES and len(stmt) >= 3
            and stmt[1] not in (".", "=", "[", "(")):
        import ail_package
        return ail_package.handle_package_set(stmt)
    import ail_scene
    # tk：await tk.run(2) / tk_quit.bind(1) / &tk_quit { ... }
    if head == "await":
        import ail_tk
        return ail_tk.handle_await(stmt)
    if head == "tk_quit.bind" and len(stmt) >= 3 and stmt[1] == "(" and stmt[-1] == ")":
        import ail_tk
        from base_syntax import split_args
        import advanced_syntax as adv
        vals = [adv.eval_expr(a) for a in split_args(list(stmt[2:-1]))]
        return ail_tk.bind_quit(vals[0] if vals else 1)
    # tk 包块里无等号赋值：`value get("12").value` / `option get("checkbox")`
    if (re.fullmatch(r'[A-Za-z_]\w*', stmt[0]) and len(stmt) >= 3
            and re.fullmatch(r'[A-Za-z_]\w*', stmt[1]) and stmt[2] == "("
            and stmt[0] not in ("print", "input", "return", "if", "while",
                                "def", "for", "bool", "signal", "list", "dict",
                                "int", "float", "string", "train", "import",
                                "case", "try", "new")):
        import advanced_syntax as adv
        value = adv.eval_expr(list(stmt[1:]))
        ail_scene.set_var(stmt[0], value)
        return None
    # 新语法：&main/&exit/&try/类实例 &xx 语句
    if head == "&":
        if len(stmt) > 1 and stmt[1] == "tk_quit":
            import ail_tk
            return ail_tk.handle_quit_amp(stmt)
        return ail_scene.handle_amp_stmt(stmt)
    # X.&xx.new(...) / X.&xx.with(y).id(1)
    if (len(stmt) >= 4 and re.fullmatch(r'[A-Za-z_]\w*', stmt[0])
            and stmt[1] == "." and stmt[2] == "&"):
        return ail_scene.handle_amp_stmt(["&"] + list(stmt[3:]),
                                         collection_name=stmt[0])
    # 新装饰器 >a> / >a / a>
    if head == ">" or (len(stmt) == 2 and stmt[1] == ">"
                       and re.fullmatch(r'[A-Za-z_]\w*', stmt[0])):
        if head == ">":
            return ail_scene.handle_gt_decorator(stmt)
        return ail_scene.handle_decorator_suffix(stmt)
    # -bool 反转
    if head == "-" and len(stmt) == 2 and re.fullmatch(r'[A-Za-z_]\w*', stmt[1]):
        return ail_scene.toggle_bool_stmt(stmt)
    if (len(stmt) >= 4 and stmt[1] == ":" and stmt[2] == "def"):
        return ail_scene.handle_collection_stmt(stmt)
    if len(stmt) >= 2 and stmt[1] == ":":
        return ail_scene.handle_collection_stmt(stmt)

    if (len(stmt) >= 5 and stmt[1] == "[" and "=" in stmt):
        h = STATEMENT_HANDLERS.get("__index_assign__")
        if not h:
            raise SyntaxError(err("E013", stmt=stmt))
        return h(stmt)

    if ((len(stmt) >= 3 and stmt[1] == "=" and "." in stmt[0])
            or (len(stmt) >= 5 and stmt[1] == "." and stmt[3] == "=")):
        h = STATEMENT_HANDLERS.get("__member_assign__")
        if not h:
            raise SyntaxError(err("E014", stmt=stmt))
        return h(stmt)

    if (len(stmt) >= 3 and stmt[1] == "="
            and re.fullmatch(r'[A-Za-z_]\w*', stmt[0])):
        h = STATEMENT_HANDLERS.get("__assign__")
        if not h:
            raise SyntaxError(err("E015", stmt=stmt))
        return h(stmt)
    if (len(stmt) >= 3 and stmt[1] == "(" and stmt[-1] == ")" 
            and re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', stmt[0])
            and stmt[0] not in STATEMENT_HANDLERS 
            and stmt[0] not in ("while", "if", "def", "return", "len", "print", "input")):
        from advanced_syntax import eval_expr
        eval_expr(stmt)
        return None
    h = STATEMENT_HANDLERS.get(head)
    if h:
        return h(stmt)

    raise SyntaxError(err("E016", stmt=stmt))


def run_stmt(stmt):
    """执行一条语句，并让 &try 在出错时接管。"""
    import ail_core
    import ail_scene
    if ail_core.TRY_DEF is None or ail_scene._TRY_BUSY[0]:
        return execute(stmt)
    try:
        return execute(stmt)
    except SystemExit:
        raise
    except BaseException as exc:
        if ail_scene.handle_try_exception(exc, lambda: execute(stmt)):
            return ail_scene._CALLBACK_RESULT[0]
        raise

