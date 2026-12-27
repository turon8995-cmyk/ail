import re
import sys
from attributes import *
from base_syntax import merge_dotted, split_statements, split_args, is_ident
from tools import *
from runtime import register, execute
from advanced_syntax import *
from nn.nn_state import *
from ail_errors import err
@register("&")
def handle_marker(stmt):
    kind = stmt[1] if len(stmt) > 1 else None

    if kind == "layer_auto":
        if len(stmt) < 3:
            raise SyntaxError(err("E074", stmt=stmt))
        LAYER_STATE["pending_name"] = stmt[2]
        return None

    if kind == "train_main":
        TRAIN_STATE["pending_main"] = True
        return None

    if kind == "train_finish":
        TRAIN_STATE["pending_finish"] = True
        return None

    raise SyntaxError(err("E075", stmt=stmt))
@register("{")
@register("layer_auto")
def handle_layer_block(stmt):
    name = LAYER_STATE["pending_name"]
    if name is None:
        raise SyntaxError(err("E076", stmt=stmt))

    if stmt[0] == "{":
        body = stmt[1:-1]
    else:
        body = stmt[2:-1]
    if not body:
        raise SyntaxError(err("E077", stmt=stmt))

    rows = []
    i = 0
    while i < len(body):
        a = body[i]
        if i + 2 < len(body) and body[i+1] == ",":
            b = body[i+2]
            rows.append((int(float(a)), int(float(b))))
            i += 3
        else:
            i += 1
    LAYER_dictionary[name] = rows
    LAYER_STATE["pending_name"] = None
    return None
@register("save")
def handle_save(stmt):
    path_tokens = stmt[2:-1]
    path = eval_string(resolve_expr(path_tokens))

    if TRAIN_STATE["pending_finish"]:
        TRAIN_STATE["finish_callbacks"].append(lambda p=path: real_save(p))
        TRAIN_STATE["pending_finish"] = False
    else:
        real_save(path)
    return None
def real_save(path):
    print(f"[save] {path}")
@register("train")
def handle_train(stmt):
    # 新语法：train layer x{1,4,6,1} → 相邻两项成层 (1,4)(4,6)(6,1)
    if len(stmt) >= 2 and stmt[1] == "layer":
        if len(stmt) < 4 or not is_ident(stmt[2]):
            raise SyntaxError(err("E075", stmt=stmt))
        name = stmt[2]
        try:
            brace = stmt.index("{", 3)
            close = find_matching(stmt, brace, "{", "}")
        except Exception:
            raise SyntaxError(err("E076", stmt=stmt))
        body = [t for t in stmt[brace + 1:close] if t != ","]
        nums = []
        try:
            nums = [int(float(t)) for t in body]
        except ValueError:
            raise SyntaxError(err("E077", stmt=stmt))
        if len(nums) < 2:
            raise SyntaxError(err("E077", stmt=stmt))
        rows = [(nums[i], nums[i + 1]) for i in range(len(nums) - 1)]
        LAYER_dictionary[name] = rows
        LAYER_STATE["pending_name"] = None
        return None
    if len(stmt) < 3:
        raise SyntaxError(err("E033", stmt=stmt))
    name, raw = stmt[1], stmt[2]
    TYPE_dictionary['train'][name] = raw
