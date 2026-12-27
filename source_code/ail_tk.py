"""AIL tk 窗口包：解释器侧的 tk DSL 解析 + Win32 C DLL (tk_win.dll) 桥。"""
import ctypes
import os
import re
import sys
import time

import attributes as pa
from base_syntax import split_args, split_statements
from ail_errors import err

# ---------------------------------------------------------------- DLL 桥
_HERE = os.path.dirname(os.path.abspath(__file__))
_DLL_PATH = os.path.join(_HERE, "package", "tk", "tk_win.dll")
_lib = None
_CB = None
_AWAIT = False
_QUIT_HANDLER = None     # list[token] | None
_QUIT_BINDS = set()
_WINDOWS = {}            # win_id -> dict
_CONTROLS = {}           # name -> TkControl (latest)
_ALL_CONTROLS = []       # list[TkControl]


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
    return _BG_ABGR(_COLOR_NAMES.get(s.lower(), default))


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
            props[key] = _join_val(line[1:])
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
            if not text and t.startswith('"'):
                text = _unquote(t)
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
                    if k + 2 < end - 1:
                        bind = _unquote(part[k + 2])
                    k = end
                    continue
            k += 1
        if text:
            opts.append((text, bind))
    return opts


def _parse_inline_child(tokens, kind):
    """解析 `in_control new rect position (80,90) ...` 或链式一行。"""
    props = {}
    i = 0
    keys = ("name", "in", "bind", "text", "position", "size", "background",
            "color", "shape")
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
            props.setdefault(t, _join_val(tokens[i + 1:j]))
            i = j
            continue
        i += 1
    return {"kind": kind, "props": props, "children": []}


def _parse_items(tokens):
    """解析 graphics/control 里的 new xxx { ... }。"""
    items = []
    i = 0
    n = len(tokens)
    while i < n:
        t = str(tokens[i])
        if t == "new" and i + 1 < n:
            kind = str(tokens[i + 1])
            i += 2
            props = {}
            children = []
            # 找到该 new 的块
            j = i
            while j < n and str(tokens[j]) != "{":
                if str(tokens[j]) == "new":
                    break
                j += 1
            if j < n and str(tokens[j]) == "{":
                inner, end = _collect_brace(tokens, j)
                item = _parse_item_block(kind, inner)
                item["kind"] = kind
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
    i = 0
    n = len(inner)
    prop_keys = ("name", "in", "text", "position", "size", "background",
                 "color", "shape", "title")
    while i < n:
        t = str(inner[i])
        if t == "in_control":
            if i + 1 < n and str(inner[i + 1]) == "{":
                sub, end = _collect_brace(inner, i + 1)
                ch_kind = "control" if kind in ("button", "input", "checkbox", "checkboxes") else "graphic"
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
                props["bind"].append(_unquote(str(inner[i + 1])))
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
            props[t] = _join_val(inner[i + 1:j])
            i = j
            continue
        i += 1
    return {"kind": kind, "props": props, "children": children}


def _parse_signals(tokens):
    handlers = {}
    cur_type = "click"
    i = 0
    n = len(tokens)
    while i < n:
        t = str(tokens[i])
        if t == "type" and i + 1 < n:
            cur_type = _unquote(str(tokens[i + 1]))
            i += 2
            continue
        if t == "id" and i + 1 < n:
            sid = _unquote(str(tokens[i + 1]))
            j = i + 2
            while j < n and str(tokens[j]) != "{":
                j += 1
            if j >= n:
                break
            inner, end = _collect_brace(tokens, j)
            stype = cur_type
            body = inner
            if inner and str(inner[0]) == "type" and len(inner) > 1:
                stype = _unquote(str(inner[1]))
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
    i = 0
    n = len(block)
    while i < n:
        t = str(block[i])
        if i + 1 < n and str(block[i + 1]) == "{":
            inner, end = _collect_brace(block, i + 1)
            sections[t] = inner
            i = end
        else:
            i += 1
    specs = {
        "screen": _parse_screen(sections.get("screen", [])),
        "graphics": _parse_items(sections.get("graphics", [])),
        "control": _parse_items(sections.get("control", [])),
        "signals": _parse_signals(sections.get("singal", sections.get("signal", []))),
    }
    return specs


# ---------------------------------------------------------------- 控制对象
class TkControl:
    def __init__(self, native_id, win_id, ctype, name):
        self.native_id = native_id
        self.win_id = win_id
        self.ctype = ctype
        self.name = name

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


def _apply_window(pkg, wid, specs):
    lib = _get_lib()
    defaults = getattr(pkg, "values", {}) or {}
    title = _unquote(defaults.get("title", "AIL tk"))
    bg = parse_color(defaults.get("background", "white"), 0xFFFFFF)
    size = parse_size(defaults.get("size", "400x300"), (400, 300))
    spos = parse_pos(defaults.get("position", "100,100"), default=(100, 100))
    screen = specs["screen"]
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

    # 图形
    graphs = list(specs.get("graphics") or [])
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

    # 控件
    controls = list(specs.get("control") or [])
    cindex = _prep_items(controls, "c")
    cdefault = {"button": (120, 36), "input": (200, 32),
                "checkbox": (160, 30), "checkboxes": (160, 60)}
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
            for b in props.get("bind") or []:
                lib.tk_control_add_bind(native, _b(b))
            for oname, obind in opts:
                lib.tk_option_add(native, _b(oname), _b(obind))
            win["controls"].append(ctl)
            _CONTROLS[nm] = ctl
            _ALL_CONTROLS.append(ctl)
            # 若用户控件名后出现同名多次，以最新为准
            it["_ctl"] = ctl
    return win


# ---------------------------------------------------------------- 事件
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
        pass


def _on_event(event, signal_id, win_id, ctrl_id, name, value):
    win = _WINDOWS.get(win_id)
    if event == "close":
        if win_id in _QUIT_BINDS and _QUIT_HANDLER:
            import runtime
            stmts = split_statements(list(_QUIT_HANDLER))
            for st in stmts:
                runtime.run_stmt(st)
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
        import ail_core as core
        return any(p.name == "tk" for p in core.PACKAGES.values())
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


def handle_tk_call_function(name, args):
    """解释器 call_function 的补充：无包名的 get/set 与 tk_quit.bind。"""
    if name == "get" and _tk_loaded():
        return global_get(*args)
    if name == "set" and _tk_loaded():
        return global_set(*args)
    return None


def ensure_quit_bind_call(name, args):
    if name == "tk_quit.bind":
        return bind_quit(args[0] if args else 1)
    return None
