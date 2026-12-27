"""AIL tk 窗口包：解释器侧的 tk DSL 解析 + Win32 C DLL (tk_win.dll) 桥。"""
import copy
import ctypes
import os
import re
import sys
import time

import attributes as pa
from base_syntax import split_args, split_statements, Tok
from ail_errors import err

# ---------------------------------------------------------------- DLL 桥
_HERE = os.path.dirname(os.path.abspath(__file__))
_DLL_PATH = os.path.join(_HERE, "tk_win.dll")
_lib = None
_CB = None
_AWAIT = False
_QUIT_HANDLER = None     # list[token] | None
_QUIT_BINDS = set()
_WINDOWS = {}            # win_id -> dict
_CONTROLS = {}           # name -> TkControl (latest)
_ALL_CONTROLS = []       # list[TkControl]
_TEXT_BINDINGS = []      # [{win_id, ctl, expr, last}]  text 变量/表达式绑定
_GROUPS = {}             # gid -> {"controls": [TkControl], "refs": [(ref, wid)]}


def _get_lib():
    global _lib, _CB
    if _lib is not None:
        return _lib
    lib = ctypes.CDLL(_DLL_PATH)
    CB = ctypes.CFUNCTYPE(None, ctypes.c_char_p, ctypes.c_char_p,
                          ctypes.c_int, ctypes.c_int,
                          ctypes.c_char_p, ctypes.c_char_p)
    lib.tk_set_callback.argtypes = [CB]
    lib.tk_window_create.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_ulong]
    lib.tk_window_create.restype = ctypes.c_int
    for fn in ("tk_window_show", "tk_window_hide", "tk_window_close"):
        getattr(lib, fn).argtypes = [ctypes.c_int]
    lib.tk_window_move.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.tk_window_set_client_size.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.tk_window_alive.argtypes = [ctypes.c_int]
    lib.tk_window_alive.restype = ctypes.c_int
    lib.tk_window_set_bg.argtypes = [ctypes.c_int, ctypes.c_ulong]
    lib.tk_graphic_add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_ulong, ctypes.c_int]
    lib.tk_graphic_add.restype = ctypes.c_int
    lib.tk_control_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p,
                                      ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
                                      ctypes.c_int]
    lib.tk_control_create.restype = ctypes.c_int
    lib.tk_control_add_bind.argtypes = [ctypes.c_int, ctypes.c_char_p]
    lib.tk_option_add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p]
    lib.tk_control_set_value.argtypes = [ctypes.c_int, ctypes.c_char_p]
    lib.tk_control_get_text.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    lib.tk_control_get_text.restype = ctypes.c_int
    lib.tk_option_get.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.tk_option_get.restype = ctypes.c_int
    lib.tk_option_count.argtypes = [ctypes.c_int]
    lib.tk_option_count.restype = ctypes.c_int
    lib.tk_option_set.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.tk_option_set.restype = None
    lib.tk_control_set_pos.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.tk_control_set_size.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.tk_control_set_color.argtypes = [ctypes.c_int, ctypes.c_ulong]
    lib.tk_control_set_round.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.tk_control_set_name.argtypes = [ctypes.c_int, ctypes.c_char_p]
    lib.tk_control_clear_binds.argtypes = [ctypes.c_int]
    lib.tk_any_alive.restype = ctypes.c_int
    lib.tk_window_destroy_all.restype = None
    lib.tk_pump.restype = None
    lib.tk_sleep.argtypes = [ctypes.c_int]

    def _cb(event, signal_id, win_id, ctrl_id, name, value):
        try:
            _on_event((event or b"").decode("utf-8", "replace"),
                      (signal_id or b"").decode("utf-8", "replace"),
                      win_id, ctrl_id,
                      (name or b"").decode("utf-8", "replace"),
                      (value or b"").decode("utf-8", "replace"))
        except BaseException as exc:  # 不让 Python 异常穿过 ctypes 边界
            try:
                print(err("E001", msg=str(exc)), file=sys.stderr)
            except Exception:
                pass

    _CB = CB(_cb)
    lib.tk_set_callback(_CB)
    _lib = lib
    return lib


def _b(s):
    return str(s).encode("utf-8")


# ---------------------------------------------------------------- 颜色/尺寸解析
_COLOR_NAMES = {
    "black": 0x000000, "white": 0xFFFFFF, "red": 0x0000FF, "green": 0x008000,
    "blue": 0xFF0000, "yellow": 0x00FFFF, "gray": 0x808080, "grey": 0x808080,
    "orange": 0x00A5FF, "purple": 0x800080, "cyan": 0xFFFF00, "magenta": 0xFF00FF,
    "brown": 0x2A2AA5, "pink": 0xB469FF, "lime": 0x00FF00, "silver": 0xC0C0C0,
    "navy": 0x800000, "teal": 0x808000, "olive": 0x008080, "maroon": 0x000080,
    "lightgray": 0xD3D3D3, "lightgrey": 0xD3D3D3, "darkgray": 0xA9A9A9,
    "darkgrey": 0xA9A9A9, "gold": 0x00D7FF, "skyblue": 0xEBCE87,
}
_BG_ABGR = lambda rgb: ((rgb & 0xFF) << 16) | (rgb & 0xFF00) | ((rgb >> 16) & 0xFF)
# 说明：Windows COLORREF 是 0x00BBGGRR；上面名字表按 0xRRGGBB 存，这里转成 COLORREF。


def _strip_outer(text):
    text = text.strip()
    while len(text) >= 2 and text[0] in "([" and text[-1] in ")]":
        inner = text[1:-1].strip()
        if text[0] == "(" and text[-1] != ")":
            break
        text = inner
    return text


def parse_color(text, default=0xFFFFFF):
    if text is None:
        return default
    s = _strip_outer(str(text)).strip().strip('"')
    if not s:
        return default
    if s.startswith("#"):
        h = s[1:]
        if len(h) in (3, 6):
            if len(h) == 3:
                h = "".join(c * 2 for c in h)
            try:
                return _BG_ABGR(int(h, 16))
            except ValueError:
                pass
    m = re.fullmatch(r'\(?\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)?', s)
    if m:
        r, g, b = (max(0, min(255, int(x))) for x in m.groups())
        return (b << 16) | (g << 8) | r
    # 名字表里已经按 COLORREF(0x00BBGGRR) 存好了，不需要再换通道。
    return _COLOR_NAMES.get(s.lower(), default)


def parse_size(text, default=(300, 200)):
    if not text:
        return default
    s = _strip_outer(str(text)).replace(" ", "").strip('"').lower()
    s = s.replace("×", "x")
    m = re.fullmatch(r'(\d+)x(\d+)', s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.fullmatch(r'(\d+),(\d+)', s)
    if m:
        return int(m.group(1)), int(m.group(2))
    if "x" in s:
        parts = s.split("x")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]), int(parts[1])
    return default


def _is_size_auto(text):
    if text is None:
        return False
    s = _strip_outer(str(text)).strip().strip('"').strip("'").lower()
    return s == "auto"


def parse_pos(text, default=None, parent=(0, 0), area=None):
    """返回绝对坐标 (x, y)。area=(w,h) 时支持 Center。"""
    if text is None:
        x, y = default if default is not None else (0, 0)
        return parent[0] + x, parent[1] + y
    s = _strip_outer(str(text)).strip().strip('"')
    if not s:
        x, y = default if default is not None else (0, 0)
        return parent[0] + x, parent[1] + y
    if s.lower() == "center":
        if area:
            return area[0] // 2 + parent[0], area[1] // 2 + parent[1]
        return parent[0] + 300, parent[1] + 200
    m = re.fullmatch(r'\(?\s*(-?\d+)\s*,\s*(-?\d+)\s*\)?', s)
    if m:
        return parent[0] + int(m.group(1)), parent[1] + int(m.group(2))
    return parent


def _unquote(tok):
    s = str(tok).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def _is_quoted(tok):
    s = str(tok).strip()
    return len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'")


def _require_quoted(tok, field):
    """名字/信号/选项等字面字符串必须加引号。"""
    s = str(tok).strip()
    if not _is_quoted(s):
        raise NameError(err("E180", field=field, value=s))
    return s[1:-1]


def _is_string_literal(raw):
    """整个 raw 只有一个带引号字符串 token 时才是静态字面量。"""
    try:
        import base_syntax as bs
        toks = bs.tokenize(str(raw).strip())
        return len(toks) == 1 and _is_quoted(str(toks[0]))
    except Exception:
        return _is_quoted(str(raw).strip())


def _resolve_prop(raw):
    """属性值：能当成 AIL 表达式求值就求值（变量/表达式），否则保留原始字符串。"""
    if raw is None:
        return None
    s = str(raw)
    if not s.strip():
        return s
    # `(20,20)` / `(300,200)` 这类坐标/尺寸：AIL 表达式里逗号会被吞掉，保留原文给 parse_pos/parse_size
    if "," in s:
        return s
    try:
        import base_syntax as bs
        import advanced_syntax as adv
        toks = bs.tokenize(s)
        if not toks:
            return s
        val = adv.eval_expr(toks)
        if val is None:
            return s
        if isinstance(val, str):
            return val
        if isinstance(val, (list, tuple)):
            # `(20,20)` / `(300,200)` 在 AIL 里会求成列表，tk 这里要保留原始写法
            return s
        return str(val)
    except Exception:
        return s


def _eval_prop(raw, field):
    """文字/标题属性：必须是带引号的字符串或已定义的 AIL 变量/表达式。"""
    s = str(raw).strip()
    val = None
    ok = False
    try:
        import base_syntax as bs
        import advanced_syntax as adv
        toks = bs.tokenize(s)
        if toks:
            val = adv.eval_expr(toks)
            ok = True
    except Exception:
        ok = False
    if not ok or val is None:
        raise NameError(err("E180", field=field, value=s))
    return val if isinstance(val, str) else str(val)


# ---------------------------------------------------------------- tk 块解析
def _collect_brace(tokens, i):
    """tokens[i] == '{'，返回 (内部 token, 结束后的下标)。"""
    depth = 0
    j = i
    while j < len(tokens):
        t = str(tokens[j])
        if t == "{":
            depth += 1
        elif t == "}":
            depth -= 1
            if depth == 0:
                return list(tokens[i + 1:j]), j + 1
        j += 1
    return list(tokens[i + 1:]), len(tokens)


def _lines(tokens):
    out = []
    cur = []
    line = None
    for t in tokens:
        ln = getattr(t, "line", None)
        if cur and ln is not None and line is not None and ln != line:
            out.append(cur)
            cur = []
        cur.append(t)
        line = ln if ln is not None else line
    if cur:
        out.append(cur)
    return out


def _join_val(vals):
    return "".join(str(t) for t in vals)


def _parse_screen(tokens):
    props = {}
    for line in _lines(tokens):
        if not line:
            continue
        key = str(line[0])
        if key in ("size", "position", "background", "title", "color") and len(line) >= 2:
            raw = _join_val(line[1:])
            props[key] = _eval_prop(raw, key) if key == "title" else _resolve_prop(raw)
    return props


def _parse_options(tokens):
    opts = []
    for part in split_args(tokens):
        if not part:
            continue
        # 跳过空/逗号
        text = ""
        bind = ""
        k = 0
        while k < len(part):
            t = str(part[k])
            if not text and _is_quoted(t):
                text = _require_quoted(t, "option")
                k += 1
                continue
            if t == "bind":
                if k + 1 < len(part) and str(part[k + 1]) == "(":
                    end = k + 2
                    depth = 1
                    while end < len(part) and depth:
                        if str(part[end]) == "(":
                            depth += 1
                        elif str(part[end]) == ")":
                            depth -= 1
                        end += 1
                    inner = part[k + 2:end - 1]
                    if len(inner) != 1:
                        raise NameError(err("E180", field="option.bind", value=_join_val(inner)))
                    bind = _require_quoted(str(inner[0]), "option.bind")
                    k = end
                    continue
            k += 1
        if not text:
            raw = _join_val(part).strip()
            if raw:
                raise NameError(err("E180", field="option", value=raw))
        if text:
            opts.append((text, bind))
    return opts


def _parse_inline_child(tokens, kind):
    """解析 `in_control new rect position (80,90) ...` 或链式一行。"""
    props = {}
    i = 0
    keys = ("name", "in", "bind", "text", "value", "position", "size", "background",
            "color", "shape", "title")
    while i < len(tokens):
        t = str(tokens[i])
        if t in keys:
            line = getattr(tokens[i], "line", None)
            j = i + 1
            while j < len(tokens):
                if line is not None and getattr(tokens[j], "line", line) != line:
                    break
                if str(tokens[j]) in keys and j > i + 1:
                    break
                j += 1
            raw = _join_val(tokens[i + 1:j])
            if t in ("name", "in"):
                props.setdefault(t, _require_quoted(raw, t))
            elif t == "bind":
                props.setdefault("bind", []).append(_require_quoted(raw, "bind"))
            elif t in ("text", "value", "title"):
                props.setdefault(t, _eval_prop(raw, t))
                if t == "text" and not _is_string_literal(raw):
                    props.setdefault("_text_expr", raw)
            else:
                props.setdefault(t, _resolve_prop(raw))
            i = j
            continue
        i += 1
    return {"kind": kind, "props": props, "children": []}


def _parse_step_delta(tokens):
    """解析 `x + 10` / `y - 1` 里 + 后的步长。"""
    text = "".join(str(t) for t in tokens).strip()
    m = re.fullmatch(r'([+-]?)(\d+)', text)
    if not m:
        return None
    value = int(m.group(2))
    return -value if m.group(1) == "-" else value


def _repeat_count_from_header(tokens):
    """从 `new <kind>` 与 `{` 之间的 `.while 10` 解析重复次数。"""
    n = len(tokens)
    i = 0
    while i < n:
        t = str(tokens[i])
        if t == "." and i + 1 < n and str(tokens[i + 1]).lower() == "while":
            rest = tokens[i + 2:]
        elif t.lower() == "while":
            rest = tokens[i + 1:]
        else:
            i += 1
            continue
        text = _strip_outer("".join(str(x) for x in rest).strip())
        if re.fullmatch(r'-?\d+', text):
            return int(text)
        return None
    return None


def _expand_repeat_item(item, count):
    """把带 .while N 的控件展开成 N 个；x/y 每轮分别累加。"""
    count = max(0, int(count))
    steps = item.get("steps") or {}
    dx = int(steps.get("x", 0))
    dy = int(steps.get("y", 0))
    out = []
    x, y = 0, 0
    for _ in range(count):
        cp = copy.deepcopy(item)
        if steps:
            cp.setdefault("props", {})["position"] = f"({x},{y})"
        cp.pop("steps", None)
        out.append(cp)
        x += dx
        y += dy
    return out


def _parse_items(tokens):
    """解析 graphics/control 里的 new xxx { ... }（支持 new xxx.while N）。"""
    items = []
    i = 0
    n = len(tokens)
    while i < n:
        t = str(tokens[i])
        if t in ("group", "group.id"):
            gh = _parse_group_head(tokens, i)
            if gh is not None:
                gid, pos = gh
                if pos < n and str(tokens[pos]) == "{":
                    inner, end = _collect_brace(tokens, pos)
                    gitems, grefs = _parse_group_body(inner)
                    _ensure_group(gid)
                    for it in gitems:
                        it.setdefault("_groups", []).append(gid)
                    items.extend(gitems)
                    for ref in grefs:
                        _ensure_group(gid)["refs"].append((ref, None))
                    i = end
                    continue
        if t == "new" and i + 1 < n:
            kind = str(tokens[i + 1])
            i += 2
            # 找到该 new 的块
            j = i
            while j < n and str(tokens[j]) != "{":
                if str(tokens[j]) == "new":
                    break
                j += 1
            if j < n and str(tokens[j]) == "{":
                inner, end = _collect_brace(tokens, j)
                header = tokens[i:j]
                repeat = None
                # runtime.execute() 会先 merge_dotted，把 `label.while 10` 变成
                # `label.while` + `10` 两个 token；这里把合并后的后缀也认出来。
                if ".while" in kind:
                    base_kind, _, tail = kind.partition(".while")
                    text = _strip_outer((tail + "".join(str(x) for x in header)).strip())
                    if re.fullmatch(r'-?\d+', text):
                        repeat = int(text)
                    kind = base_kind
                else:
                    repeat = _repeat_count_from_header(header)
                item = _parse_item_block(kind, inner)
                item["kind"] = kind
                if repeat is not None:
                    items.extend(_expand_repeat_item(item, repeat))
                else:
                    items.append(item)
                i = end
            else:
                # 无块：可能有单行属性
                line = getattr(tokens[i - 2], "line", None)
                k = i
                while k < n and getattr(tokens[k], "line", line) == line:
                    k += 1
                items.append(_parse_inline_child(tokens[i:k], kind))
                i = k
        else:
            i += 1
    return items


def _parse_item_block(kind, inner):
    props = {"bind": []}
    children = []
    steps = {}
    i = 0
    n = len(inner)
    prop_keys = ("name", "in", "text", "value", "position", "size", "background",
                 "color", "shape", "title", "group")
    while i < n:
        t = str(inner[i])
        if t in ("x", "y"):
            line = getattr(inner[i], "line", None)
            j = i + 1
            while j < n:
                if line is not None and getattr(inner[j], "line", line) != line:
                    break
                j += 1
            delta = _parse_step_delta(inner[i + 1:j])
            if delta is not None:
                steps[t] = steps.get(t, 0) + delta
            i = j
            continue
        if t == "in_control":
            if i + 1 < n and str(inner[i + 1]) == "{":
                sub, end = _collect_brace(inner, i + 1)
                ch_kind = "control" if kind in ("button", "input", "checkbox", "checkboxes", "label") else "graphic"
                children.extend(_parse_items(sub))
                i = end
            else:
                # 链式：in_control new rect position (80,90)
                line = getattr(inner[i], "line", None)
                j = i + 1
                while j < n and getattr(inner[j], "line", line) == line:
                    j += 1
                rest = inner[i + 1:j]
                # 可能连续多个 new
                k = 0
                while k < len(rest):
                    if str(rest[k]) == "new" and k + 1 < len(rest):
                        ck = str(rest[k + 1])
                        children.append(_parse_inline_child(rest[k + 2:], ck))
                        break
                    k += 1
                i = j
            continue
        if t == "option":
            if i + 1 < n and str(inner[i + 1]) == "{":
                sub, end = _collect_brace(inner, i + 1)
                opts = _parse_options(sub)
                props.setdefault("options", []).extend(opts)
                i = end
            else:
                line = getattr(inner[i], "line", None)
                j = i + 1
                while j < n and getattr(inner[j], "line", line) == line:
                    j += 1
                props.setdefault("options", []).extend(_parse_options(inner[i + 1:j]))
                i = j
            continue
        if t == "bind":
            if i + 1 < n:
                props["bind"].append(_require_quoted(str(inner[i + 1]), "bind"))
                i += 2
                continue
            i += 1
            continue
        if t in prop_keys:
            line = getattr(inner[i], "line", None)
            j = i + 1
            while j < n:
                if line is not None and getattr(inner[j], "line", line) != line:
                    break
                if str(inner[j]) in prop_keys and j > i + 1:
                    break
                if str(inner[j]) in ("in_control", "option", "bind"):
                    break
                j += 1
            raw = _join_val(inner[i + 1:j])
            if t == "group":
                gids = re.findall(r"-?\d+", raw)
                if gids:
                    props.setdefault("_groups", []).extend(int(g) for g in gids)
                i = j
                continue
            if t in ("name", "in"):
                props[t] = _require_quoted(raw, t)
            elif t in ("text", "value", "title"):
                props[t] = _eval_prop(raw, t)
                if t == "text" and not _is_string_literal(raw):
                    props["_text_expr"] = raw
            else:
                props[t] = _resolve_prop(raw)
            i = j
            continue
        i += 1
    return {"kind": kind, "props": props, "children": children, "steps": steps}


def _parse_signals(tokens):
    handlers = {}
    cur_type = "click"
    i = 0
    n = len(tokens)
    while i < n:
        t = str(tokens[i])
        if t == "type" and i + 1 < n:
            cur_type = _require_quoted(str(tokens[i + 1]), "type")
            i += 2
            continue
        if t == "id" and i + 1 < n:
            sid = _require_quoted(str(tokens[i + 1]), "id")
            j = i + 2
            while j < n and str(tokens[j]) != "{":
                j += 1
            if j >= n:
                break
            inner, end = _collect_brace(tokens, j)
            stype = cur_type
            body = inner
            if inner and str(inner[0]) == "type" and len(inner) > 1:
                stype = _require_quoted(str(inner[1]), "type")
                line = getattr(inner[0], "line", None)
                k = 2
                while k < len(inner) and getattr(inner[k], "line", line) == line:
                    k += 1
                body = inner[k:]
            handlers[sid] = {"type": stype, "body": list(body)}
            i = end
            continue
        i += 1
    return handlers


def _parse_tk_block(block):
    sections = {}
    group_control_items = []
    group_graphic_items = []
    group_refs = []
    i = 0
    n = len(block)
    section_names = ("screen", "graphics", "control", "singal", "signal", "contorl")
    while i < n:
        raw = str(block[i])
        t = "control" if raw == "contorl" else raw
        if raw in ("group", "group.id"):
            gh = _parse_group_head(block, i)
            if gh is not None:
                gid, pos = gh
                if pos < n and str(block[pos]) == "{":
                    inner, end = _collect_brace(block, pos)
                    gitems, grefs = _parse_group_body(inner)
                    _ensure_group(gid)
                    for it in gitems:
                        it.setdefault("_groups", []).append(gid)
                        if it.get("kind") in _CONTROL_KIND_NAMES:
                            group_control_items.append(it)
                        else:
                            group_graphic_items.append(it)
                    for ref in grefs:
                        group_refs.append((gid, ref))
                    i = end
                    continue
        if i + 1 < n and str(block[i + 1]) == "{":
            inner, end = _collect_brace(block, i + 1)
            sections.setdefault(t, []).extend(inner)
            i = end
            continue
        if t in ("graphics", "control"):
            # `control new checkboxes.while 10 { ... }` 这种直接带 new 项的写法。
            j = i + 1
            depth = 0
            while j < n:
                s = str(block[j])
                if s == "{":
                    depth += 1
                elif s == "}":
                    depth -= 1
                if depth == 0 and s in section_names:
                    break
                j += 1
            sections.setdefault(t, []).extend(block[i + 1:j])
            i = j
            continue
        i += 1
    specs = {
        "screen": _parse_screen(sections.get("screen", [])),
        "graphics": _parse_items(sections.get("graphics", [])),
        "control": _parse_items(sections.get("control", [])),
        "signals": _parse_signals(sections.get("singal", sections.get("signal", []))),
    }
    if group_control_items:
        specs["control"].extend(group_control_items)
    if group_graphic_items:
        specs["graphics"].extend(group_graphic_items)
    specs["group_refs"] = group_refs
    return specs


# ---------------------------------------------------------------- 控制对象
class TkControl:
    def __init__(self, native_id, win_id, ctype, name):
        self.native_id = native_id
        self.win_id = win_id
        self.ctype = ctype
        self.name = name
        self.position = (0, 0)
        self.size = (0, 0)
        self.color = 0
        self.round = 0
        self.binds = []

    @property
    def value(self):
        lib = _get_lib()
        if self.ctype in (2, 3):
            return self.option_dict()
        buf = ctypes.create_string_buffer(4096)
        lib.tk_control_get_text(self.native_id, buf, 4095)
        return buf.value.decode("utf-8", "replace")

    def option_dict(self):
        lib = _get_lib()
        n = lib.tk_option_count(self.native_id)
        d = {}
        # option 文本在 Python 侧保存
        opts = []
        for w in _WINDOWS.values():
            for c in w.get("controls", []):
                if c.native_id == self.native_id:
                    opts = c.options
                    break
        for i in range(n):
            text = opts[i][0] if i < len(opts) else str(i)
            d[text] = 1 if lib.tk_option_get(self.native_id, i) else 0
        return d

    def set(self, value):
        lib = _get_lib()
        if self.ctype in (2, 3):
            if isinstance(value, dict):
                for w in _WINDOWS.values():
                    for c in w.get("controls", []):
                        if c.native_id == self.native_id:
                            for i, (text, _ob) in enumerate(c.options):
                                lib.tk_option_set(self.native_id, i, 1 if value.get(text) else 0)
                            return self
            return self
        lib.tk_control_set_value(self.native_id, _b(value))
        return self

    def get_text(self):
        return self.value

    def __repr__(self):
        return f"<tk:{self.name or self.native_id}>"


# ---------------------------------------------------------------- 窗口应用
def _find_control(name):
    if name in _CONTROLS:
        return _CONTROLS[name]
    for c in reversed(_ALL_CONTROLS):
        if c.name == name:
            return c
    return None


def _ctl_type_name(ctype):
    return {0: "button", 1: "input", 2: "checkbox", 3: "checkboxes", 4: "label"}.get(ctype, str(ctype))


def _resolve_control(wid, kind, cid):
    """按 `&tk(1).set.control.label(1)` 解析控件：本地创建顺序(1 起) + 同名/同类型第 n 个 + native_id。"""
    win = _WINDOWS.get(int(wid))
    if win is None:
        raise NameError(err("E048", name=f"tk 窗口 {wid}"))
    controls = win.get("controls") or []
    kind = str(kind)
    try:
        cid = int(cid)
    except Exception:
        cid = 1
    matches = [c for c in controls if c.name == kind or _ctl_type_name(c.ctype) == kind]
    if 1 <= cid <= len(controls):
        c = controls[cid - 1]
        if c.name == kind or _ctl_type_name(c.ctype) == kind:
            return c
    if 1 <= cid <= len(matches):
        return matches[cid - 1]
    for c in controls:
        if c.native_id == cid or c.native_id == int(wid) * 1000 + cid:
            return c
    raise NameError(err("E048", name=f"{kind}({cid})"))


# ---------------------------------------------------------------- 组管理
_CONTROL_KIND_NAMES = ("button", "input", "checkbox", "checkboxes", "label")
_GRAPHIC_KIND_NAMES = ("rect",)
_ALL_ITEM_KINDS = _CONTROL_KIND_NAMES + _GRAPHIC_KIND_NAMES


def _eval_gid(args):
    if not args:
        return 1
    import advanced_syntax as adv
    try:
        return int(float(adv.eval_expr(list(args))))
    except BaseException:
        raw = _strip_outer("".join(str(x) for x in args))
        try:
            return int(raw)
        except BaseException:
            return 1


def _ensure_group(gid):
    return _GROUPS.setdefault(int(gid), {"controls": [], "refs": []})


def _add_group_control(gid, ctl):
    if ctl is None:
        return
    bucket = _ensure_group(gid)
    if all(c is not ctl for c in bucket["controls"]):
        bucket["controls"].append(ctl)


def _item_groups(it):
    gids = list(it.get("_groups") or [])
    for g in (it.get("props") or {}).get("_groups") or []:
        if g not in gids:
            gids.append(g)
    return gids


def _parse_group_head(tokens, i=0):
    """解析 group.id(N) / group(N) 头，返回 (gid, next_index) 或 None。"""
    n = len(tokens)
    if i >= n:
        return None
    t = str(tokens[i])
    if t == "group.id":
        i += 1
    elif t == "group":
        i += 1
        if i < n and str(tokens[i]) == ".":
            if i + 1 < n and str(tokens[i + 1]) == "id":
                i += 2
            else:
                return None
    else:
        return None
    if i >= n or str(tokens[i]) != "(":
        return None
    end = _paren_end(tokens, i)
    if end is None:
        return None
    return _eval_gid(split_args(tokens[i + 1:end])), end + 1


def _group_ref_tokens(tokens):
    """把组块里剩余的 token 解析成 [("name", s)] / [("kind", kind, cid_args)]。"""
    refs = []
    i = 0
    n = len(tokens)
    while i < n:
        t = str(tokens[i])
        if t in (",", ";", "."):
            i += 1
            continue
        kind = None
        if t in _ALL_ITEM_KINDS and i + 1 < n and str(tokens[i + 1]) == "(":
            kind = t
            i += 1
        elif t.endswith(".id") and t[:-3] in _ALL_ITEM_KINDS and i + 1 < n and str(tokens[i + 1]) == "(":
            kind = t[:-3]
            i += 1
        if kind is not None:
            end = _paren_end(tokens, i)
            if end is not None:
                refs.append(("kind", kind, list(tokens[i + 1:end])))
                i = end + 1
                continue
        if t in ("control", "contorl", "graphic", "graphics", "group", "id"):
            i += 1
            continue
        if t.startswith('"') and t.endswith('"') and len(t) >= 2:
            name = _strip_outer(t)
            if name:
                refs.append(("name", name))
            i += 1
            continue
        if re.fullmatch(r"[A-Za-z_]\w*", t):
            refs.append(("name", t))
            i += 1
            continue
        i += 1
    return refs


def _parse_group_body(body):
    """解析 group 块内容：返回 (items, refs)。

    支持：control/graphics 段、new 项、直接 kind(...) { ... } / kind { ... }、
    直接引用名字 / kind(id) / kind.id(id)。
    """
    items = []
    rest = []
    i = 0
    n = len(body)
    while i < n:
        t = str(body[i])
        if t in ("control", "contorl", "graphics", "graphic") and i + 1 < n and str(body[i + 1]) == "{":
            inner, end = _collect_brace(body, i + 1)
            sub_items, sub_refs = _parse_group_body(inner)
            items.extend(sub_items)
            rest.extend(sub_refs)
            i = end
            continue
        if t == "new" and i + 1 < n:
            j = i + 2
            while j < n and str(body[j]) != "{":
                if str(body[j]) == "new":
                    break
                j += 1
            if j < n and str(body[j]) == "{":
                _inner, end = _collect_brace(body, j)
                items.extend(_parse_items(list(body[i:end])))
                i = end
                continue
        if t in _ALL_ITEM_KINDS:
            j = i + 1
            if j < n and str(body[j]) == "(":
                endp = _paren_end(body, j)
                if endp is None:
                    rest.append(body[i])
                    i += 1
                    continue
                j = endp + 1
            if j < n and str(body[j]) == "{":
                _inner, end = _collect_brace(body, j)
                line = getattr(body[i], "line", 0)
                col = getattr(body[i], "col", 0)
                synth = [Tok("new", line, col)] + list(body[i:end])
                items.extend(_parse_items(synth))
                i = end
                continue
        rest.append(body[i])
        i += 1
    return items, _group_ref_tokens(rest)


def _group_ref_ctl(ref, wid=None):
    if not ref:
        return None
    if ref[0] == "name":
        c = _find_control(ref[1])
        if c is not None:
            return c
        return None
    if ref[0] == "kind":
        kind, cid_args = ref[1], ref[2]
        cid = _eval_gid(cid_args)
        windows = [wid] if wid is not None else list(reversed(list(_WINDOWS)))
        for w in windows:
            try:
                return _resolve_control(w, kind, cid)
            except BaseException:
                continue
    return None


def _group_members(gid):
    bucket = _GROUPS.get(int(gid))
    if bucket is None:
        return None
    out = []
    seen = set()

    def _alive(c):
        w = _WINDOWS.get(getattr(c, "win_id", None))
        if not isinstance(w, dict):
            return False
        return c in (w.get("controls") or [])

    for c in list(bucket["controls"]):
        if _alive(c) and id(c) not in seen:
            seen.add(id(c))
            out.append(c)
    for ref, wid in list(bucket["refs"]):
        c = _group_ref_ctl(ref, wid)
        if c is not None and _alive(c) and id(c) not in seen:
            seen.add(id(c))
            out.append(c)
    return out


def _control_has_group_prop(ctl, prop):
    prop = str(prop).strip().lower()
    if prop in ("text", "value"):
        # 复选框/多选框没有单一 text 属性，跳过
        return ctl.ctype not in (2, 3)
    return prop in ("position", "size", "background", "color", "shape", "name", "bind")


def _apply_group_property(gid, prop, vtoks):
    members = _group_members(gid)
    if members is None:
        raise NameError(err("E048", name=f"group({gid})"))
    prop = str(prop).strip()
    for ctl in members:
        if not _control_has_group_prop(ctl, prop):
            continue
        try:
            _set_control_property(ctl, prop, vtoks)
        except NameError as exc:
            # 组里该成员没有这个属性时跳过（例如 rect/label 等没有 text）
            if "E048" in str(exc):
                continue
            raise
    return None


def _tk_names(pkg=None):
    names = {"tk"}
    try:
        import ail_core as core
        me = sys.modules.get(__name__)
        for p in core.PACKAGES.values():
            if getattr(p, "bridge", None) is me:
                names.add(getattr(p, "alias", "") or "")
                names.add(getattr(p, "name", "") or "")
    except Exception:
        pass
    if pkg is not None:
        names.add(getattr(pkg, "alias", "") or "")
        names.add(getattr(pkg, "name", "") or "")
    names.discard("")
    return names


def _paren_end(toks, start):
    depth = 0
    for i in range(start, len(toks)):
        t = str(toks[i])
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
            if depth == 0:
                return i
    return None


def _eval_tokens(tokens, field):
    import advanced_syntax as adv
    try:
        return adv.eval_expr(list(tokens))
    except BaseException as exc:
        raw = "".join(str(t) for t in tokens)
        raise NameError(err("E180", field=field, value=raw)) from exc


def _eval_pair(tokens, field):
    import advanced_syntax as adv
    toks = list(tokens)
    inner = toks[1:-1] if (len(toks) >= 2 and str(toks[0]) == "(" and str(toks[-1]) == ")") else toks
    try:
        parts = split_args(inner)
        if len(parts) == 2:
            a = adv.eval_expr(parts[0])
            b = adv.eval_expr(parts[1])
            return int(float(a)), int(float(b))
    except Exception:
        pass
    raw = "".join(str(t) for t in toks)
    try:
        val = adv.eval_expr(toks)
        if isinstance(val, str):
            x, y = parse_pos(val, default=(0, 0))
            return int(x), int(y)
        if isinstance(val, (list, tuple)) and len(val) >= 2:
            return int(float(val[0])), int(float(val[1]))
    except Exception:
        pass
    x, y = parse_pos(_resolve_prop(raw), default=(0, 0))
    return int(x), int(y)


def _set_control_property(ctl, prop, vtoks):
    """块外设置控件属性：text/value/position/size/background/color/shape/name/bind。"""
    import advanced_syntax as adv
    lib = _get_lib()
    prop = str(prop).strip().lower()
    toks = list(vtoks)
    raw = "".join(str(t) for t in toks)
    if prop in ("text", "value"):
        val = _eval_tokens(toks, prop)
        if ctl.ctype in (2, 3):
            if not isinstance(val, dict):
                raise NameError(err("E180", field=prop, value=raw))
            ctl.set(val)
        else:
            ctl.set(val)
            _TEXT_BINDINGS[:] = [b for b in _TEXT_BINDINGS if b.get("ctl") is not ctl]
        return None
    if prop == "position":
        x, y = _eval_pair(toks, prop)
        ctl.position = (x, y)
        lib.tk_control_set_pos(ctl.native_id, int(x), int(y))
        return None
    if prop == "size":
        val = _resolve_prop(raw)
        if isinstance(val, (list, tuple)) and len(val) >= 2:
            w, h = int(float(val[0])), int(float(val[1]))
        else:
            w, h = parse_size(val, ctl.size)
        ctl.size = (int(w), int(h))
        lib.tk_control_set_size(ctl.native_id, int(w), int(h))
        return None
    if prop in ("background", "color"):
        val = _resolve_prop(raw)
        color = parse_color(val, ctl.color)
        ctl.color = color
        lib.tk_control_set_color(ctl.native_id, int(color))
        return None
    if prop == "shape":
        val = _resolve_prop(raw)
        round_ = 1 if str(val).strip().lower() == "round" else 0
        ctl.round = round_
        lib.tk_control_set_round(ctl.native_id, round_)
        return None
    if prop == "name":
        val = _eval_tokens(toks, prop)
        new_name = _unquote(val)
        if not str(new_name).strip():
            raise NameError(err("E180", field=prop, value=raw))
        new_name = str(new_name).strip()
        old = ctl.name
        if old and _CONTROLS.get(old) is ctl:
            del _CONTROLS[old]
        ctl.name = new_name
        _CONTROLS[new_name] = ctl
        lib.tk_control_set_name(ctl.native_id, _b(new_name))
        return None
    if prop == "bind":
        val = _eval_tokens(toks, prop)
        vals = list(val) if isinstance(val, (list, tuple)) else [val]
        vals = [str(v) for v in vals]
        lib.tk_control_clear_binds(ctl.native_id)
        ctl.binds = vals
        for v in vals:
            lib.tk_control_add_bind(ctl.native_id, _b(v))
        return None
    raise NameError(err("E048", name=f"{ctl.name}.{prop}"))


def _handle_amp_chain(pkg, raw):
    """解析 `&tk(1).set.control.label(1).text [set] 值` 链式属性赋值。"""
    import advanced_syntax as adv
    toks = [str(t) for t in list(raw or [])]
    if len(toks) < 2 or toks[0] != "&":
        return None
    names = _tk_names(pkg)
    base = toks[1]
    parts = base.split(".")
    if parts[0] not in names:
        return None
    i = 2
    wid = None
    is_id_base = len(parts) >= 2 and parts[1] == "id"
    if is_id_base or (i < len(toks) and toks[i] == "("):
        if i >= len(toks) or toks[i] != "(":
            return None
        end = _paren_end(toks, i)
        if end is None:
            return None
        args = split_args(toks[i + 1:end])
        try:
            wid = int(float(adv.eval_expr(args[0]))) if args else 1
        except Exception:
            wid = 1
        i = end + 1
    if wid is None:
        wid = 1
    if i < len(toks) and toks[i] == ".":
        i += 1
    rest = toks[i:]
    if not rest:
        return None
    j = 0
    seg = []
    while j < len(rest) and rest[j] != "(":
        seg.append(rest[j])
        j += 1
    seg_text = "".join(seg).strip(".")
    if not seg_text.startswith("set.control") or j >= len(rest) or rest[j] != "(":
        return None
    kind = seg_text[len("set.control"):].lstrip(".")
    if not kind:
        return None
    end = _paren_end(rest, j)
    if end is None:
        return None
    cid_args = split_args(rest[j + 1:end])
    try:
        cid = int(float(adv.eval_expr(cid_args[0]))) if cid_args else 1
    except Exception:
        cid = 1
    i = end + 1
    if i < len(rest) and rest[i] == ".":
        i += 1
    if i >= len(rest):
        return None
    prop = rest[i]
    i += 1
    if i < len(rest) and rest[i] == "set":
        i += 1
    ctl = _resolve_control(wid, kind, cid)
    _set_control_property(ctl, prop, rest[i:])
    return True


def _handle_group_stmt(pkg, stmt):
    """`group.id(N) { ... }` 定义组；`group(N).prop [set] 值` 批量设置。"""
    toks = list(stmt)
    if not toks:
        return False, None
    head = str(toks[0])
    if head not in ("group", "group.id"):
        return False, None
    gh = _parse_group_head(toks, 0)
    if gh is None:
        return False, None
    gid, pos = gh
    # 定义块：group.id(1) { ... }
    if pos < len(toks) and str(toks[pos]) == "{":
        inner, _end = _collect_brace(toks, pos)
        items, refs = _parse_group_body(inner)
        bucket = _ensure_group(gid)
        bucket["controls"] = []
        bucket["refs"] = []
        for it in items:
            it.setdefault("_groups", []).append(gid)
        target_wid = None
        if _WINDOWS:
            target_wid = list(_WINDOWS)[-1]
        if items:
            if target_wid is None:
                specs = {"screen": _parse_screen([]), "graphics": [], "control": [],
                         "signals": {}, "group_refs": []}
                _apply_window(pkg, 1, specs)
                target_wid = 1
            _append_items_to_window(pkg, target_wid, items)
        for ref in refs:
            bucket["refs"].append((ref, None))
            c = _group_ref_ctl(ref, None)
            if c is not None:
                _add_group_control(gid, c)
        return True, None
    # 属性批量设置：group(N).prop [set] 值
    if pos >= len(toks):
        return True, None
    if str(toks[pos]) == ".":
        pos += 1
    if pos >= len(toks):
        return False, None
    prop = str(toks[pos])
    pos += 1
    if pos < len(toks) and str(toks[pos]) == "set":
        pos += 1
    vtoks = toks[pos:]
    if not vtoks:
        raise NameError(err("E180", field=prop, value=""))
    _apply_group_property(gid, prop, vtoks)
    return True, None


def _handle_tk_signal(pkg, stmt):
    """`signal &tk.click xx`：xx 为真时按 click 类型触发信号 id=click。"""
    import advanced_syntax as adv
    toks = [str(t) for t in list(stmt)]
    if len(toks) < 3 or toks[0] != "signal" or toks[1] != "&":
        return False, None
    names = _tk_names(pkg)
    rest = toks[2:]
    base = rest[0]
    parts = base.split(".")
    if parts[0] not in names:
        return False, None
    i = 1
    wid = None
    seg_name = None
    try:
        if len(parts) >= 2 and parts[1] == "id":
            if i >= len(rest) or rest[i] != "(":
                return False, None
            end = _paren_end(rest, i)
            args = split_args(rest[i + 1:end])
            wid = int(float(adv.eval_expr(args[0]))) if args else 1
            i = end + 1
            if i < len(rest) and rest[i] == ".":
                i += 1
            if i >= len(rest):
                return False, None
            seg_name = rest[i]
            i += 1
        elif len(parts) >= 2:
            seg_name = parts[1]
        else:
            if i < len(rest) and rest[i] == "(":
                end = _paren_end(rest, i)
                args = split_args(rest[i + 1:end])
                wid = int(float(adv.eval_expr(args[0]))) if args else 1
                i = end + 1
            if i < len(rest) and rest[i] == ".":
                i += 1
            if i >= len(rest):
                return False, None
            seg_name = rest[i]
            i += 1
    except BaseException:
        return False, None
    if wid is None:
        if not _WINDOWS:
            return True, None
        wid = list(_WINDOWS.keys())[-1]
    cond = rest[i:]
    if not cond:
        raise NameError(err("E180", field="signal", value=""))
    val = _eval_tokens(cond, "signal")
    if val:
        _on_event("click", seg_name, wid, 0, "", "")
    return True, None


def _global_ids():
    return [w["id"] for w in reversed(list(_WINDOWS.values()))]


def _prep_items(items, kind):
    """给 item 填默认 name，并建 name->item 索引。"""
    index = {}
    counter = [0]

    def walk(lst, parent_name=None):
        for it in lst:
            p = it["props"]
            nm = _unquote(p.get("name", "")).strip() if p.get("name") else ""
            if not nm:
                counter[0] += 1
                nm = f"__{kind}_{counter[0]}"
            it["_name"] = nm
            it["_parent"] = parent_name
            index.setdefault(nm, it)
            walk(it.get("children") or [], nm)

    walk(items)
    return index


def _abs_pos(item, index, win_area, default_size):
    props = item["props"]
    parent = (0, 0)
    pname = _unquote(props.get("in", "")).strip() if props.get("in") else ""
    if not pname:
        pname = item.get("_parent")
    if pname and pname in index and index[pname] is not item:
        parent = _abs_helper(index[pname], index, win_area, default_size)[0:2]
    # 尺寸
    size = default_size
    if props.get("size"):
        size = parse_size(props["size"], default_size)
    item["_size"] = size
    pos = parse_pos(props.get("position"), default=(0, 0), parent=(0, 0), area=win_area)
    if props.get("position") is None:
        x, y = 0, 0
        return parent[0] + x, parent[1] + y, size
    return parent[0] + pos[0], parent[1] + pos[1], size


def _abs_helper(item, index, win_area, default_size):
    if item.get("_abs") is not None:
        return item["_abs"]
    item["_abs"] = (0, 0, default_size)
    x, y, size = _abs_pos(item, index, win_area, default_size)
    item["_abs"] = (x, y, size)
    return item["_abs"]


def _iter_items(items):
    for it in items:
        yield it
        yield from _iter_items(it.get("children") or [])


def _apply_graphics(wid, win, graphs, size):
    lib = _get_lib()
    gindex = _prep_items(graphs, "g")
    gdefault = (50, 50)
    for root in graphs:
        for it in _iter_items([root]):
            props = it["props"]
            x, y, sz = _abs_helper(it, gindex, (size[0], size[1]), gdefault)
            color = parse_color(props.get("background", props.get("color", "red")), 0x808080)
            round_ = 1 if _unquote(props.get("shape", "rect")).lower() == "round" else 0
            nm = it["_name"]
            if lib.tk_graphic_add(wid, _b(nm), int(x), int(y), int(sz[0]), int(sz[1]),
                                  int(color), round_):
                win["graphics"].append({"name": nm, "x": x, "y": y, "w": sz[0], "h": sz[1],
                                        "color": color, "round": round_})


def _apply_controls(wid, win, controls, size):
    lib = _get_lib()
    cindex = _prep_items(controls, "c")
    cdefault = {"button": (120, 36), "input": (200, 32),
                "checkbox": (160, 30), "checkboxes": (160, 60),
                "label": (100, 24)}
    for root in controls:
        for it in _iter_items([root]):
            props = it["props"]
            ckind = it["kind"]
            if ckind == "button":
                ctype = 0
            elif ckind == "input":
                ctype = 1
            elif ckind == "checkbox":
                ctype = 2
            elif ckind == "checkboxes":
                ctype = 3
            elif ckind == "label":
                ctype = 4
            else:
                continue
            opts = props.get("options") or []
            dsz = cdefault.get(ckind, (120, 36))
            if ckind in ("checkbox", "checkboxes") and opts:
                dsz = (dsz[0], max(30, 26 * len(opts) + 4))
            if props.get("size"):
                dsz = parse_size(props["size"], dsz)
            # 先放 parent 占位，避免绝对坐标递归时找不到
            it.setdefault("_size", dsz)
            it["_size"] = dsz
            x, y, sz = _abs_helper(it, cindex, (size[0], size[1]), dsz)
            text = _unquote(props.get("text", props.get("value", "")))
            nm = it["_name"]
            if ckind == "label" and not text:
                text = _unquote(props.get("name", "")) or "label"
            if ckind == "label":
                color = parse_color(props.get("color", props.get("background", "black")), 0x000000)
            else:
                color = parse_color(props.get("background", props.get("color", "lightgray")), 0xD3D3D3)
            round_ = 1 if _unquote(props.get("shape", "rect")).lower() == "round" else 0
            native = lib.tk_control_create(wid, ctype, _b(nm), _b(text),
                                           int(x), int(y), int(sz[0]), int(sz[1]),
                                           int(color), round_)
            if not native:
                continue
            ctl = TkControl(native, wid, ctype, nm)
            ctl.options = list(opts)
            ctl.position = (x, y)
            ctl.size = sz
            ctl.color = color
            ctl.round = round_
            ctl.binds = list(props.get("bind") or [])
            for b in props.get("bind") or []:
                lib.tk_control_add_bind(native, _b(b))
            for oname, obind in opts:
                lib.tk_option_add(native, _b(oname), _b(obind))
            win["controls"].append(ctl)
            _CONTROLS[nm] = ctl
            _ALL_CONTROLS.append(ctl)
            # text 写的是变量/表达式（不是带引号字面量）时，绑定到该表达式实时刷新
            expr_raw = props.get("_text_expr")
            if expr_raw is not None and ctype not in (2, 3):
                _TEXT_BINDINGS.append({"win_id": wid, "ctl": ctl, "expr": expr_raw,
                                       "last": text})
            # 若用户控件名后出现同名多次，以最新为准
            it["_ctl"] = ctl
            for gid in _item_groups(it):
                _add_group_control(gid, ctl)


def _append_items_to_window(pkg, wid, items):
    win = _WINDOWS.get(int(wid))
    if win is None:
        raise NameError(err("E048", name=f"tk 窗口 {wid}"))
    size = (win.get("w", 400), win.get("h", 300))
    graphs = [it for it in items if it.get("kind") in _GRAPHIC_KIND_NAMES]
    controls = [it for it in items if it.get("kind") in _CONTROL_KIND_NAMES]
    if graphs:
        _apply_graphics(wid, win, graphs, size)
    if controls:
        _apply_controls(wid, win, controls, size)
    for it in items:
        ctl = it.get("_ctl")
        if ctl is not None:
            for gid in _item_groups(it):
                _add_group_control(gid, ctl)
    return win


def _apply_window(pkg, wid, specs):
    lib = _get_lib()
    defaults = getattr(pkg, "values", {}) or {}
    title = _unquote(_resolve_prop(defaults.get("title", "AIL tk")))
    bg = parse_color(_resolve_prop(defaults.get("background", "white")), 0xFFFFFF)
    size = parse_size(_resolve_prop(defaults.get("size", "400x300")), (400, 300))
    spos = parse_pos(_resolve_prop(defaults.get("position", "100,100")), default=(100, 100))
    screen = specs["screen"]
    auto_size = _is_size_auto(screen.get("size"))
    if not screen.get("size"):
        auto_size = _is_size_auto(defaults.get("size"))
    if screen.get("title"):
        title = _unquote(screen["title"])
    if screen.get("size"):
        size = parse_size(screen["size"], size)
    if screen.get("position"):
        spos = parse_pos(screen["position"], default=(100, 100))
    if screen.get("background"):
        bg = parse_color(screen["background"], bg)
    elif screen.get("color"):
        bg = parse_color(screen["color"], bg)

    if not lib.tk_window_alive(wid):
        ok = lib.tk_window_create(wid, _b(title), int(spos[0]), int(spos[1]),
                                  int(size[0]), int(size[1]), int(bg))
        if not ok:
            raise RuntimeError(f"tk 窗口 {wid} 创建失败")
    else:
        lib.tk_window_set_bg(wid, int(bg))

    win = _WINDOWS.setdefault(wid, {})
    win.update({"id": wid, "title": title, "bg": bg, "w": size[0], "h": size[1],
                "signals": specs.get("signals", {}), "controls": [], "graphics": []})
    win["signals"] = specs.get("signals", {})
    win["controls"] = []
    win["graphics"] = []
    _TEXT_BINDINGS[:] = [b for b in _TEXT_BINDINGS if b.get("win_id") != wid]

    # 图形 + 控件
    graphs = list(specs.get("graphics") or [])
    controls = list(specs.get("control") or [])
    _apply_graphics(wid, win, graphs, (size[0], size[1]))
    _apply_controls(wid, win, controls, (size[0], size[1]))

    for gid, ref in specs.get("group_refs") or []:
        bucket = _ensure_group(gid)
        bucket["refs"].append((ref, wid))
        c = _group_ref_ctl(ref, wid)
        if c is not None:
            _add_group_control(gid, c)

    if auto_size:
        max_r, max_b = 0, 0
        for g in win.get("graphics") or []:
            max_r = max(max_r, g["x"] + g["w"])
            max_b = max(max_b, g["y"] + g["h"])
        for c in win.get("controls") or []:
            x, y = c.position
            w, h = c.size
            max_r = max(max_r, x + w)
            max_b = max(max_b, y + h)
            if c.ctype in (2, 3) and getattr(c, "options", None):
                max_b = max(max_b, y + 26 * len(c.options))
        cw = max(120, int(max_r) + 12)
        ch = max(80, int(max_b) + 12)
        lib.tk_window_set_client_size(wid, cw, ch)
        win["w"], win["h"] = cw, ch
    return win


# ---------------------------------------------------------------- 事件
def refresh_text_bindings(win_id=None):
    """重新求值 text 绑定的变量/表达式；值变化时更新控件文字。"""
    for b in list(_TEXT_BINDINGS):
        if win_id is not None and b.get("win_id") != win_id:
            continue
        try:
            val = _eval_prop(b["expr"], "text")
        except Exception:
            continue
        if val == b.get("last"):
            continue
        try:
            b["ctl"].set(val)
            b["last"] = val
        except Exception:
            pass


def _run_handler(win, sid, ctl, value):
    handler = (win.get("signals") or {}).get(sid)
    if handler is None:
        return
    # 未绑定/未定义的信号也允许空 handler
    body = handler.get("body") or []
    if not body:
        return
    import runtime
    import ail_scene
    stmts = split_statements(list(body))
    old_ctl = getattr(ail_scene, "_TK_CURRENT", None)
    try:
        for st in stmts:
            runtime.run_stmt(st)
    finally:
        refresh_text_bindings(win.get("id"))


def _on_event(event, signal_id, win_id, ctrl_id, name, value):
    win = _WINDOWS.get(win_id)
    if event == "close":
        if win_id in _QUIT_BINDS and _QUIT_HANDLER:
            import runtime
            stmts = split_statements(list(_QUIT_HANDLER))
            try:
                for st in stmts:
                    runtime.run_stmt(st)
            finally:
                refresh_text_bindings()
        return
    if win is None:
        return
    ctl = None
    for c in win.get("controls", []):
        if c.native_id == ctrl_id:
            ctl = c
            break
    handler = (win.get("signals") or {}).get(signal_id)
    if handler is None:
        return
    stype = handler.get("type", "click")
    if event == "click":
        # signal 不写 type 默认 click；写了 options 或其它类型则不响应点击
        if stype not in ("click", None, ""):
            return
    elif event == "options":
        if stype not in ("options", None, ""):
            return
    _run_handler(win, signal_id, ctl, value)


# ---------------------------------------------------------------- 入口
def handle_tk_block(pkg, info):
    block = info.get("block") or []
    wid = 1
    for name, args in info.get("methods") or []:
        if name == "id" and args:
            try:
                import advanced_syntax as adv
                wid = int(float(adv.eval_expr(args[0])))
            except Exception:
                try:
                    wid = int(str(args[0][0]))
                except Exception:
                    wid = 1
            break
        elif info.get("call_args"):
            try:
                import advanced_syntax as adv
                wid = int(float(adv.eval_expr(info["call_args"][0])))
            except Exception:
                pass
    specs = _parse_tk_block(list(block))
    _apply_window(pkg, wid, specs)
    return None


def handle_quit_amp(stmt):
    global _QUIT_HANDLER
    import ail_scene
    info = ail_scene._parse_amp(stmt)
    if info.get("block") is not None:
        _QUIT_HANDLER = list(info["block"])
    return None


def bind_quit(wid):
    _QUIT_BINDS.add(int(wid))
    return None


def handle_await(stmt):
    """await tk.run(2)：只把 2 号窗口显示出来，不阻塞后续代码。"""
    global _AWAIT
    _AWAIT = True
    try:
        import advanced_syntax as adv
        return adv.eval_expr(list(stmt[1:]))
    finally:
        _AWAIT = False


def _tk_loaded():
    try:
        import sys
        import ail_core as core
        me = sys.modules.get(__name__)
        return any(getattr(p, "bridge", None) is me for p in core.PACKAGES.values())
    except Exception:
        return False


def _func_alias(name):
    # 允许 tk 脚本区不写包名调用 get/set/run/show... 的静态方法
    return name


def global_get(*args):
    if not args:
        raise TypeError("get 需要控件名")
    a = args[0]
    if isinstance(a, TkControl):
        return a
    c = _find_control(str(a))
    if c is None:
        raise NameError(err("E048", name=str(a)))
    return c


def global_set(*args):
    if len(args) < 2:
        raise TypeError("set 需要 (控件, 值)")
    a, v = args[0], args[1]
    c = a if isinstance(a, TkControl) else _find_control(str(a))
    if c is None:
        raise NameError(err("E048", name=str(a)))
    return c.set(v)


def call_func(pkg, name, args):
    lib = _get_lib()
    if name == "run":
        wid = int(args[0]) if args else 1
        w = _WINDOWS.get(wid)
        if w is None:
            return None
        refresh_text_bindings(wid)
        if _AWAIT:
            lib.tk_window_show(wid)
            return None
        lib.tk_window_show(wid)
        try:
            while lib.tk_window_alive(wid):
                lib.tk_pump()
                lib.tk_sleep(5)
        finally:
            lib.tk_pump()
        return None
    if name == "show":
        wid = int(args[0]) if args else 1
        refresh_text_bindings(wid)
        lib.tk_window_show(wid)
        return None
    if name == "hide":
        wid = int(args[0]) if args else 1
        lib.tk_window_hide(wid)
        return None
    if name == "move":
        if len(args) >= 3:
            lib.tk_window_move(int(args[0]), int(args[1]), int(args[2]))
        return None
    if name == "close":
        wid = int(args[0]) if args else 1
        lib.tk_window_close(wid)
        return None
    if name == "quit":
        for wid in list(_WINDOWS):
            lib.tk_window_close(wid)
        return None
    if name == "get":
        return global_get(*args)
    if name == "set":
        return global_set(*args)
    raise NameError(err("E048", name=f"tk.{name}"))


# ---------------------------------------------------------------- 通用桥协议
# 核心只认 package.acfg 里的 bridge: "xxx.py"；下面这些入口由 ail_package
# 在对应时机调用，核心代码不出现任何 tk 名字。每个入口返回 (handled, result)。

def claims_name(pkg, name):
    """无前缀函数名是否由本包桥接接管（如 get/set、tk_quit.bind）。"""
    return name in ("get", "set", "tk_quit.bind")


def call_name(pkg, name, args):
    if name == "get":
        return True, global_get(*args)
    if name == "set":
        return True, global_set(*args)
    if name == "tk_quit.bind":
        return True, bind_quit(args[0] if args else 1)
    return False, None


def call(pkg, name, args):
    """包函数调用：pkg.method(args)。"""
    if name in ("run", "show", "hide", "move", "close", "quit", "get", "set"):
        return True, call_func(pkg, name, args)
    return False, None


def amp(pkg, info):
    """& 语句：&tk.id(1) { ... }、&tk_quit { ... }。"""
    global _QUIT_HANDLER
    base = info.get("base")
    if base == "tk_quit":
        if info.get("block") is not None:
            _QUIT_HANDLER = list(info["block"])
        return True, None
    if base in (pkg.alias, pkg.name) or base == "tk":
        raw = info.get("raw")
        if raw:
            res = _handle_amp_chain(pkg, raw)
            if res is not None:
                return True, None
        return True, handle_tk_block(pkg, info)
    return False, None


def statement(pkg, stmt):
    """语句级语法扩展：await、tk_quit.bind(...)、无等号赋值。"""
    if not stmt:
        return False, None
    head = stmt[0]
    if head == "signal":
        return _handle_tk_signal(pkg, stmt)
    if head == "await":
        return True, handle_await(stmt)
    if head in ("group", "group.id"):
        return _handle_group_stmt(pkg, stmt)
    head_s = str(head)
    if ("." in head_s and len(stmt) >= 3 and str(stmt[1]) == "set"):
        cname, prop = head_s.rsplit(".", 1)
        ctl = _find_control(cname)
        if ctl is not None:
            return True, _set_control_property(ctl, prop, list(stmt[2:]))
    if head == "tk_quit.bind" and len(stmt) >= 3 and stmt[1] == "(" and stmt[-1] == ")":
        import advanced_syntax as adv
        vals = [adv.eval_expr(a) for a in split_args(list(stmt[2:-1]))]
        return True, bind_quit(vals[0] if vals else 1)
    if (re.fullmatch(r'[A-Za-z_]\w*', stmt[0]) and len(stmt) >= 3
            and re.fullmatch(r'[A-Za-z_]\w*', stmt[1]) and stmt[2] == "("
            and stmt[0] not in ("print", "input", "return", "if", "while",
                                "def", "for", "bool", "signal", "list", "dict",
                                "int", "float", "string", "train", "import",
                                "case", "try", "new")):
        import advanced_syntax as adv
        import ail_scene
        value = adv.eval_expr(list(stmt[1:]))
        ail_scene.set_var(stmt[0], value)
        return True, None
    return False, None


def decl_rhs(pkg, head, rhs):
    """声明语句右值的包相关语法糖：dict d option get("x")。"""
    if head == "dict" and rhs and rhs[0] == "option":
        return rhs[1:]
    return rhs
