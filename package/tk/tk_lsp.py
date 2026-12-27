# -*- coding: utf-8 -*-
"""tk 包的 LSP 扩展：tk 窗口 DSL 的补全。

由 lsp/ail_lsp.py 按 package.acfg 的 `lsp:` 字段加载。模块不依赖 AIL 运行时，
只使用标准库；入口：

    completions(text, line, character, context=None)

返回 None 表示不影响（由核心 LSP 继续处理），或返回
`{"items": [LSP CompletionItem...], "exclusive": bool}`：
- exclusive=True：当前光标在 tk DSL 的上下文里，只用这里的补全项；
- exclusive=False：和核心补全合并（例如信号处理块里既补 tk 关键字也补 AIL 语句）。
"""
import re

KIND_TEXT = 1
KIND_METHOD = 2
KIND_FUNCTION = 3
KIND_FIELD = 5
KIND_VARIABLE = 6
KIND_CLASS = 7
KIND_MODULE = 9
KIND_PROPERTY = 10
KIND_KEYWORD = 14

COLORS = [
    "black", "white", "red", "green", "blue", "yellow", "gray", "grey",
    "orange", "purple", "cyan", "magenta", "brown", "pink", "lime",
    "silver", "navy", "teal", "olive", "maroon", "lightgray", "lightgrey",
    "darkgray", "darkgrey", "gold", "skyblue",
]

CONTROL_KINDS = [
    ("label", "标签"),
    ("button", "按钮"),
    ("input", "输入框"),
    ("checkbox", "单选复选框"),
    ("checkboxes", "多选复选框"),
]
GRAPHIC_KINDS = [("rect", "矩形图形")]
KIND_DETAIL = dict(CONTROL_KINDS + GRAPHIC_KINDS)
CONTROL_TYPE_SET = set(k for k, _ in CONTROL_KINDS)

SECTION_ITEMS = [
    ("screen", "窗口属性（标题/大小/位置/背景）"),
    ("graphics", "图形区：new rect"),
    ("control", "控件区：new button/input/label/checkbox/checkboxes"),
    ("contorl", "control 的兼容拼写"),
    ("signal", "信号处理块"),
    ("singal", "signal 的兼容拼写"),
    ("group.id", "组管理块：group.id(1) { 成员 }"),
]

SCREEN_PROPS = [
    ("title", "窗口标题（带引号或 AIL 变量/表达式）"),
    ("size", "宽x高 或 auto"),
    ("position", "(x,y) 或 Center"),
    ("background", "背景色：颜色名 / (r,g,b)"),
    ("color", "背景色别名：颜色名 / (r,g,b)"),
]

ITEM_PROPS = [
    ("name", "控件/图形名称（必须带引号）"),
    ("in", "放进已有图形（名字带引号）"),
    ("text", "显示文字/输入框内容（带引号或变量）"),
    ("value", "文字值（带引号或变量）"),
    ("position", "(x,y)、Center 或变量"),
    ("size", "宽x高 或 auto"),
    ("background", "背景色或控件颜色"),
    ("color", "颜色（label 是文字颜色）"),
    ("shape", "rect / round"),
    ("bind", "点击信号 id（必须带引号，可多行）"),
    ("in_control", "嵌套子控件/子图形"),
    ("x", ".while 每轮 x 步长（x + n）"),
    ("y", ".while 每轮 y 步长（y + n）"),
    ("group", "加入已有组（组号，如 group 1）"),
]
CHECKBOX_PROP = ("option", "选项：\"A\".bind(\"信号\") 或 option { ... }")

CONTROL_SIGNAL_IDS = ["click"]
EVENT_TYPES = ["click", "options"]

TK_FUNCTIONS = [
    ("run", "tk.run(窗口id)：显示并阻塞运行窗口"),
    ("show", "tk.show(窗口id)：显示窗口"),
    ("hide", "tk.hide(窗口id)：隐藏窗口"),
    ("move", "tk.move(窗口id, x, y)：移动窗口"),
    ("close", "tk.close(窗口id)：关闭窗口"),
    ("quit", "tk.quit()：关闭所有 tk 窗口"),
    ("get", "tk.get(\"控件名\")：取控件对象"),
    ("set", "tk.set(\"控件名\", 值)：设置控件文字"),
]
TK_PARAMS = [
    ("title", "所有窗口的默认标题（tk title \"...\"）"),
    ("background", "所有窗口的默认背景色（tk background red）"),
    ("size", "所有窗口的默认大小（tk size 400x300 / auto）"),
    ("position", "所有窗口的默认位置（tk position (100,100) / Center）"),
]
CONTROL_PROP_SET = [
    ("text", "文字（带引号或变量/表达式）"),
    ("value", "文字值（带引号或变量/表达式）"),
    ("position", "(x,y) 或变量"),
    ("size", "宽x高 或变量"),
    ("background", "背景色"),
    ("color", "颜色（label 是文字颜色）"),
    ("shape", "rect / round"),
    ("name", "控件名（带引号的字符串）"),
    ("bind", "信号 id（带引号的字符串）"),
]
VALUE_HINTS = {
    "background": COLORS,
    "color": COLORS,
    "size": ["auto", "560x380", "400x300"],
    "position": ["Center", "(100,100)"],
    "shape": ["round", "rect"],
}


def _item(label, kind, detail=None, insert=None):
    it = {"label": label, "kind": kind}
    if detail:
        it["detail"] = detail
    it["insertText"] = label if insert is None else insert
    return it


def _filter(items, prefix):
    if not prefix:
        return items
    p = prefix.lower()
    out = []
    for it in items:
        key = str(it.get("filterText") or it.get("label") or "")
        if key.lower().startswith(p):
            out.append(it)
    return out


def _result(items, prefix, exclusive=True):
    return {"items": _filter(items, prefix), "exclusive": exclusive}


def _mask_line(s):
    """去掉注释、把字符串内容替换为空格（保留长度）。"""
    out = list(s)
    i = 0
    n = len(s)
    in_str = None
    while i < n:
        c = s[i]
        if in_str:
            out[i] = " "
            if c == in_str:
                in_str = None
            i += 1
            continue
        if c in "\"'":
            in_str = c
            out[i] = " "
            i += 1
            continue
        if c == "/" and i + 1 < n and s[i + 1] == "/":
            for j in range(i, n):
                out[j] = " "
            break
        i += 1
    return "".join(out)


def _quote_context(before_line):
    """光标处是否在一个没闭合的字符串里；返回引号字符或 None。"""
    in_str = None
    i = 0
    n = len(before_line)
    while i < n:
        c = before_line[i]
        if in_str:
            if c == in_str:
                in_str = None
            i += 1
            continue
        if c in "\"'":
            in_str = c
            i += 1
            continue
        if c == "/" and i + 1 < n and before_line[i + 1] == "/":
            return None
        i += 1
    return in_str


def _utf16_before(line_text, character):
    raw = line_text.encode("utf-16-le")
    s = raw[:2 * max(0, int(character))].decode("utf-16-le", errors="ignore")
    return s[:len(line_text)]


def _tk_names(text):
    """本文件 import tk 的别名（默认包含 tk）以及是否用到了 tk。"""
    names = set()
    for m in re.finditer(r'\bimport\s+tk\b(?:\s+as\s+([A-Za-z_]\w*))?', text):
        names.add(m.group(1) or "tk")
    for m in re.finditer(r'\bimport\s+["\'][^"\']*tk(?:\.ail)?["\']\s+as\s+([A-Za-z_]\w*)', text):
        names.add(m.group(1))
    used = bool(names)
    if "&tk_quit" in text or "tk_quit." in text:
        used = True
    if names:
        for name in names:
            if re.search(r'&\s*' + re.escape(name) + r'\b', text):
                used = True
                break
            if re.search(r'\b' + re.escape(name) + r'\s*[.( ]', text):
                used = True
                break
    return names, used


def _has_while(line):
    return bool(re.search(r'\.\s*while\b|\bwhile\b', line))


def _last_line(seg):
    for ln in reversed(seg.split("\n")):
        s = ln.strip()
        if s:
            return s
    return ""


def _child_group(stack):
    for b in reversed(stack):
        base = b.split(":", 1)[0]
        if base == "control":
            return "control"
        if base == "graphics":
            return "graphics"
        if base == "item":
            kind = b.split(":")[1] if ":" in b else ""
            if kind in CONTROL_TYPE_SET:
                return "control"
            if kind == "rect":
                return "graphics"
    return "control"


def _classify_header(line, stack, names):
    s = line.strip()
    if not s:
        return "ail"
    m = re.match(r'^&\s*([A-Za-z_]\w*)', s)
    if m:
        base = m.group(1)
        if base in names:
            return "window"
        return "ail"
    m = re.match(r'^(control|contorl|graphics)\s+new\s+([A-Za-z_]\w*)', s)
    if m:
        return "item:%s%s" % (m.group(2), ":while" if _has_while(s) else "")
    if re.match(r'^screen\b', s):
        return "screen"
    if re.match(r'^graphics\b', s):
        return "graphics"
    if re.match(r'^(control|contorl)\b', s):
        return "control"
    if re.match(r'^group(?:\.id)?\s*\(', s):
        return "group"
    if re.match(r'^(singal|signal)\b', s):
        return "signal"
    if re.match(r'^option\b', s):
        return "option"
    if re.match(r'^in_control\b', s):
        return _child_group(stack)
    m = re.match(r'^new\s+([A-Za-z_]\w*)', s)
    if m:
        return "item:%s%s" % (m.group(1), ":while" if _has_while(s) else "")
    if stack and stack[-1] == "group":
        m = re.match(r'^([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*$', s)
        if m and (m.group(1) in CONTROL_TYPE_SET or m.group(1) in ("rect",)):
            return "item:%s" % m.group(1)
    if re.match(r'^id\b', s):
        if stack and stack[-1] == "signal":
            return "signal_id"
        return "ail"
    return "ail"


def _scan(text, names):
    """扫描光标前的文本，返回 (块栈, 最后一个 { 之后的片段, 当前是否在字符串里)。"""
    stack = []
    seg = []
    in_str = None
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if in_str:
            if c == in_str:
                in_str = None
            i += 1
            continue
        if c in "\"'":
            in_str = c
            seg.append(" ")
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            if j < 0:
                break
            seg.append("\n")
            i = j + 1
            continue
        if c == "{":
            stack.append(_classify_header(_last_line("".join(seg)), stack, names))
            seg = []
            i += 1
            continue
        if c == "}":
            if stack:
                stack.pop()
            seg = []
            i += 1
            continue
        seg.append(c)
        i += 1
    return stack, "".join(seg), in_str


def _matching_brace(text, open_idx):
    depth = 0
    in_str = None
    i = open_idx
    n = len(text)
    while i < n:
        c = text[i]
        if in_str:
            if c == in_str:
                in_str = None
        elif c in "\"'":
            in_str = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _collect_doc(text):
    signal_ids = set()
    for m in re.finditer(r'\b(?:singal|signal)\s*\{', text):
        start = m.end() - 1
        end = _matching_brace(text, start)
        if end < 0:
            end = len(text)
        block = text[start:end]
        for mm in re.finditer(r'\bid\s+["\']([^"\']+)["\']', block):
            signal_ids.add(mm.group(1))
    for m in re.finditer(r'\bbind\s+["\']([^"\']+)["\']', text):
        signal_ids.add(m.group(1))
    for m in re.finditer(r'\.bind\s*\(\s*["\']([^"\']+)["\']', text):
        signal_ids.add(m.group(1))
    control_names = set()
    for m in re.finditer(r'\bname\s+["\']([^"\']+)["\']', text):
        control_names.add(m.group(1))
    return signal_ids, control_names


def _q_values(values, quote, kind, detail, required_quote):
    """值补全项：在字符串里补时带上闭合引号，不在字符串里且必须带引号时补一对引号。"""
    out = []
    for v in values:
        if quote:
            ins = str(v) + quote
        elif required_quote:
            ins = '"' + str(v) + '"'
        else:
            ins = str(v)
        out.append(_item(str(v), kind, detail, ins))
    return out


def _keywords_for_section(section):
    if section == "graphics":
        return GRAPHIC_KINDS
    if section in ("control", "in_control:control"):
        return CONTROL_KINDS
    if section == "in_control:graphics":
        return GRAPHIC_KINDS
    return []


def _kind_items(pairs, prefix, suffix=" "):
    return [(_item(k, KIND_CLASS, "%s：%s" % (k, d), k + suffix)) for k, d in pairs]


def _value_context(bw, block, names):
    """判断是否在属性值位置；返回属性名或 None。bw 是去掉当前前缀、字符串已遮蔽的 before_word。"""
    if not (block in ("screen", "top") or block.startswith("item:")):
        return None
    m = re.search(r'(?<!\w)(background|color|size|position|shape|title)\s+(?:set\s+)?\(?$', bw)
    if not m:
        return None
    key = m.group(1)
    if block == "top":
        alias_re = r'(?:%s)' % "|".join(re.escape(x) for x in names)
        if re.match(r'^\s*' + alias_re + r'\s+' + key + r'\s+\(?$', bw):
            return key
        if re.search(r'\.' + key + r'\s+(?:set\s+)?\(?$', bw):
            return key
        return None
    return key


def _value_items(key, quote):
    if key == "title":
        return []
    vals = VALUE_HINTS.get(key, [])
    return _q_values(vals, quote, KIND_TEXT, "%s 取值" % key, False)


def _string_context(bw, block, names, quote, signal_ids, control_names):
    """字符串参数位置的补全；返回 (handled, items) 或 (False, None)。"""
    if block in ("signal", "signal_id"):
        if re.search(r'\btype\s+$', bw):
            return True, _q_values(EVENT_TYPES, quote, KIND_KEYWORD, "事件类型", True)
        if block == "signal" and re.search(r'\bid\s+$', bw):
            ids = sorted(set(signal_ids) | set(CONTROL_SIGNAL_IDS))
            return True, _q_values(ids, quote, KIND_TEXT, "信号 id", True)
    if block.startswith("item:"):
        if re.search(r'\bbind\s+$', bw):
            ids = sorted(set(signal_ids) | set(CONTROL_SIGNAL_IDS))
            return True, _q_values(ids, quote, KIND_TEXT, "信号 id（bind 必须带引号）", True)
        if re.search(r'\bin\s+$', bw):
            names2 = sorted(set(control_names) | set(signal_ids))
            return True, _q_values(names2, quote, KIND_TEXT, "已有图形/控件名", True)
    if block == "option":
        if re.search(r'\.\s*bind\s*\(\s*$', bw):
            ids = sorted(set(signal_ids) | set(CONTROL_SIGNAL_IDS))
            return True, _q_values(ids, quote, KIND_TEXT, "选项绑定的信号 id", True)
    if block == "top":
        alias_re = r'(?:%s)' % "|".join(re.escape(x) for x in names)
        if re.search(r'(?:^|[^\w])(?:' + alias_re + r'\.)?(?:get|set)\s*\(\s*$', bw):
            return True, _q_values(sorted(control_names), quote, KIND_TEXT, "控件名", True)
    return False, None


def _chain_items(bw, block, names, control_names, prefix, taken):
    """块外链式 / 直接设置控件属性、window 块外方法等顶层上下文。"""
    if block != "top":
        return None
    alias_re = r'(?:%s)' % "|".join(re.escape(x) for x in names)

    # &tk(1).set.control.label(1).text / &tk.id(1)....
    am = re.match(r'^\s*&\s*' + alias_re + r'(?:\.id)?\s*\(\s*[^)]*\)\s*(.*)$', bw)
    if am:
        rest = am.group(1).strip()
        if not rest.startswith("."):
            return None
        rest = rest[1:]
        if rest == "":
            return _result([_item("set", KIND_KEYWORD, "块外设置控件属性：&tk(1).set.control.label(1).text \"...\"", "set.")], prefix, True)
        if rest == "set.":
            return _result([_item("control", KIND_PROPERTY, "控件：&tk(1).set.control.<类型或名称>(<id>)", "control.")], prefix, True)
        if rest == "set.control.":
            pairs = list(CONTROL_KINDS) + [(n, "控件名") for n in sorted(control_names)]
            return _result([_item(k, KIND_CLASS, "控件 %s：%s" % (k, d), k + "(") for k, d in pairs], prefix, True)
        m = re.match(r'^set\.control\.[A-Za-z_]\w*\s*\(\s*[^)]*\)\s*\.\s*(.*)$', rest)
        if m:
            tail = m.group(1)
            if tail == "":
                items = [_item(p, KIND_PROPERTY, d, p + " ") for p, d in CONTROL_PROP_SET]
                return _result(items, prefix, True)
            if re.fullmatch(r'[A-Za-z_]\w*\s+', tail):
                return _result([_item("set", KIND_KEYWORD, "可选：text set \"...\"", "set ")], prefix, True)
            return None
        return None

    # &tk. -> id / &tk( ... 里的 & 上下文
    if re.match(r'^\s*&\s*' + alias_re + r'\.\s*$', bw):
        return _result([_item("id", KIND_KEYWORD, "&tk.id(1) { ... } 定义 1 号窗口", "id(")], prefix, True)

    # 组管理：group(1).prop / group.id(1).prop
    if re.match(r'^\s*group\.\s*$', bw):
        return _result([_item("id", KIND_KEYWORD, "group.id(1) { ... } 定义 1 号组", "id(")], prefix, True)
    if re.match(r'^\s*group(?:\.id)?\s*\(\s*$', bw):
        return _result([], prefix, True)
    if re.match(r'^\s*group(?:\.id)?\s*\(\s*[^)]*\)\s+$', bw):
        return _result([_item("{", KIND_KEYWORD, "打开组块：group.id(1) { 成员 }", "{")], prefix, True)
    if re.match(r'^\s*group(?:\.id)?\s*\(\s*[^)]*\)\s*\.\s*$', bw):
        items = [_item(p, KIND_PROPERTY, d, p + " set ") for p, d in CONTROL_PROP_SET]
        return _result(items, prefix, True)
    gpm = re.match(r'^\s*group(?:\.id)?\s*\(\s*[^)]*\)\s*\.([A-Za-z_]\w*)\s+$', bw)
    if gpm:
        return _result([_item("set", KIND_KEYWORD, "可选：group(1).%s set <值>" % gpm.group(1), "set ")], prefix, True)

    # 直接写 name.属性 set 值（标签名/控件名）
    dm = re.match(r'^\s*([A-Za-z_]\w*)\.\s*$', bw)
    if dm and dm.group(1) in control_names and dm.group(1) not in taken:
        items = [_item(p, KIND_PROPERTY, d, p + " set ") for p, d in CONTROL_PROP_SET]
        return _result(items, prefix, True)
    dm2 = re.match(r'^\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s+$', bw)
    if dm2 and dm2.group(1) in control_names and dm2.group(1) not in taken:
        return _result([_item("set", KIND_KEYWORD, "块外设置语法：%s.%s set <值>" % (dm2.group(1), dm2.group(2)), "set ")], prefix, True)

    # 属性值位置（text set / background set 等）：值交给核心，不补 tk 别名
    if re.match(r'^\s*(?:group(?:\.id)?\s*\([^)]*\)|[A-Za-z_]\w*)\s*\.\s*[A-Za-z_]\w*\s+set\s+$', bw):
        return _result([], prefix, False)

    # get("名字").value / set(...)
    if re.search(r'(?:^|[^\w])(?:[A-Za-z_]\w*\.)?get\s*\(\s*["\'][^"\']*["\']\s*\)\s*\.\s*$', bw):
        items = [
            _item("value", KIND_FIELD, "当前文字/值"),
            _item("set", KIND_METHOD, "set(新文字)", "set("),
        ]
        return _result(items, prefix, True)

    # tk.run / tk.get ...
    mm = re.match(r'^\s*' + alias_re + r'\.\s*$', bw)
    if mm:
        items = [_item(fn, KIND_FUNCTION, d, fn + "(") for fn, d in TK_FUNCTIONS]
        return _result(items, prefix, True)

    # tk title / tk background / tk size / tk position
    pm = re.match(r'^\s*' + alias_re + r'\s+$', bw)
    if pm:
        items = [_item(p, KIND_KEYWORD, d, p + " ") for p, d in TK_PARAMS]
        return _result(items, prefix, True)
    if re.match(r'^\s*' + alias_re + r'\s+title\s+$', bw):
        return _result([], prefix, True)

    # tk_quit.bind(...)
    if re.match(r'^\s*tk_quit\.\s*$', bw):
        return _result([_item("bind", KIND_METHOD, "tk_quit.bind(窗口id) 绑定关闭回调", "bind(")], prefix, True)

    return None


def _top_amp_items(bw, prefix, names):
    """顶层 & 后补充 tk / tk.id / tk_quit（与核心的类名合并）。"""
    if not re.match(r'^\s*(?:[^&]*\s)?&$', bw):
        return None
    if re.search(r'\bsignal\s+&\s*$', bw):
        return None
    items = [
        _item("tk", KIND_CLASS, "tk 窗口块：&tk.id(1) { ... }", "tk"),
        _item("tk.id", KIND_CLASS, "指定窗口 id：&tk.id(1) { ... }", "tk.id"),
        _item("tk_quit", KIND_CLASS, "窗口关闭回调：&tk_quit { ... }", "tk_quit"),
    ]
    return _result(items, prefix, False)


def completions(text, line, character, context=None):
    names, used = _tk_names(text)
    if not used:
        return None
    lines = text.split("\n")
    line = max(0, min(int(line), len(lines) - 1))
    line_text = lines[line]
    before_line = _utf16_before(line_text, character)
    m = re.search(r'[A-Za-z_]\w*$', before_line)
    prefix = m.group(0) if m else ""
    before_word = before_line[:m.start()] if m else before_line
    quote = _quote_context(before_line)
    bw = _mask_line(before_word)
    pre_text = "\n".join(lines[:line] + [before_line])
    stack, seg, _ = _scan(pre_text, names)
    block = stack[-1] if stack else "top"
    taken = set((context or {}).get("taken_names") or set())
    signal_ids, control_names = _collect_doc(text)

    # 1) 属性值位置（颜色 / size / position / shape / title）
    key = _value_context(bw, block, names)
    if key is not None:
        return _result(_value_items(key, quote), prefix, True)

    # 2) 引号内/字符串参数
    handled, items = _string_context(bw, block, names, quote, signal_ids, control_names)
    if handled:
        return _result(items, prefix, True)

    # 3) 顶层链式、块外属性、tk 命令等
    top = _chain_items(bw, block, names, control_names, prefix, taken)
    if top is not None:
        # signal &tk.click xx 的 id 列表在 _chain_items 里拿不到文档，单独处理
        return top

    # 顶层 signal &tk... . 后给信号 id
    if block == "top":
        alias_re = r'(?:%s)' % "|".join(re.escape(x) for x in names)
        sm = re.match(r'^\s*signal\s+&\s*' + alias_re + r'(?:\.id)?\s*\(\s*[^)]*\)\s*\.\s*$', bw)
        if not sm:
            sm = re.match(r'^\s*signal\s+&\s*' + alias_re + r'\.\s*$', bw)
        if sm:
            ids = sorted(set(signal_ids) | set(CONTROL_SIGNAL_IDS))
            items = [_item(sid, KIND_TEXT, "条件为真时按 click 类型触发 id \"%s\" 的信号" % sid, sid)
                     for sid in ids]
            return _result(items, prefix, True)

    if block == "option":
        # 选项文字由用户写；只补 .bind("信号")
        if re.search(r'\.\s*$', bw):
            return _result([_item("bind", KIND_METHOD, "给该选项绑定信号：\"文字\".bind(\"信号\")", "bind(")], prefix, True)
        return _result([], prefix, True)

    if block == "window":
        if re.search(r'\b(group(?:\.id)?)\s*\(\s*$', bw):
            return _result([], prefix, True)
        if re.search(r'\bgroup(?:\.id)?\s*\(\s*\d+\s*\)\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开组块：group.id(1) { 成员 }", "{")], prefix, True)
        if re.search(r'\b(control|contorl)\s+new\s+$', bw):
            return _result(_kind_items(CONTROL_KINDS, prefix), prefix, True)
        if re.search(r'\b(control|contorl)\s+new\s+\w+\.\s*$', bw):
            return _result([_item("while", KIND_KEYWORD, "重复创建：new label.while 10 { ... }", "while ")], prefix, True)
        if re.search(r'\b(control|contorl)\s+new\s+\w+\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开块", "{")], prefix, True)
        if re.search(r'(?:^|\s)(screen|graphics|control|contorl|signal|singal|group|group\.id)\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开块", "{")], prefix, True)
        items = []
        for k, d in SECTION_ITEMS:
            ins = (k + "(") if k.startswith("group") else (k + " ")
            items.append(_item(k, KIND_KEYWORD, d, ins))
        return _result(items, prefix, True)

    if block == "group":
        if re.search(r'\bnew\s+$', bw):
            return _result(_kind_items(CONTROL_KINDS + GRAPHIC_KINDS, prefix), prefix, True)
        if re.search(r'\bnew\s+\w+\.\s*$', bw):
            return _result([_item("while", KIND_KEYWORD, "重复创建：new label.while 10 { ... }", "while ")], prefix, True)
        if re.search(r'\bnew\s+\w+\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开块", "{")], prefix, True)
        if re.search(r'(?:^|\s)(control|contorl|graphics)\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开块", "{")], prefix, True)
        if re.search(r'\b(?:' + "|".join(k for k, _ in CONTROL_KINDS + GRAPHIC_KINDS) + r')\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开成员块", "{")], prefix, True)
        items = [
            _item("control", KIND_KEYWORD, "控件区块：control { ... }", "control "),
            _item("graphics", KIND_KEYWORD, "图形区块：graphics { ... }", "graphics "),
            _item("new", KIND_KEYWORD, "新建成员：new button { ... } / new button.while 10 { ... }", "new "),
        ]
        for k, d in CONTROL_KINDS + GRAPHIC_KINDS:
            items.append(_item(k, KIND_CLASS, "直接写成员：%s { ... } 或 %s(1) { ... }" % (k, k), k + " "))
        for n in sorted(control_names):
            if n not in taken:
                items.append(_item(n, KIND_TEXT, "引用已有控件/图形名", n))
        return _result(items, prefix, True)

    if block in ("graphics", "control"):
        if re.search(r'\bnew\s+$', bw):
            return _result(_kind_items(_keywords_for_section(block), prefix), prefix, True)
        if re.search(r'\bnew\s+\w+\.\s*$', bw):
            return _result([_item("while", KIND_KEYWORD, "重复创建：new label.while 10 { ... }", "while ")], prefix, True)
        if re.search(r'\bnew\s+\w+\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开块", "{")], prefix, True)
        if re.search(r'(?:^|\s)(graphics|control|contorl|in_control)\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开块", "{")], prefix, True)
        items = [_item("new", KIND_KEYWORD, "新建%s" % ("图形" if block == "graphics" else "控件"), "new ")]
        return _result(items, prefix, True)

    if block.startswith("item:"):
        parts = block.split(":")
        ikind = parts[1] if len(parts) > 1 else ""
        # in_control 内联链式
        if re.search(r'\bin_control\s+new\s+$', bw):
            group = _child_group(stack)
            return _result(_kind_items(_keywords_for_section(group), prefix), prefix, True)
        if re.search(r'\bin_control\s+new\s+\w+\.\s*$', bw):
            return _result([_item("while", KIND_KEYWORD, "重复创建", "while ")], prefix, True)
        if re.search(r'\bin_control\s+new\s+\w+\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "打开块", "{")], prefix, True)
        if re.search(r'\bin_control\s+$', bw):
            return _result([_item("new", KIND_KEYWORD, "内联子项：in_control new rect position (x,y)", "new "),
                            _item("{", KIND_KEYWORD, "打开子项块：in_control { new rect { ... } }", "{")], prefix, True)
        if re.search(r'\boption\s+$', bw):
            return _result([_item("{", KIND_KEYWORD, "选项块：option { \"A\".bind(\"信号\") }", "{")], prefix, True)
        # 字符串值位置（text/value/title）让核心补 AIL 变量/表达式；引号里不再补 AIL 关键字
        if re.search(r'\b(?:text|value|title)\s+$', bw):
            if quote:
                return _result([], prefix, True)
            return None
        # 属性列表
        items = []
        for p, d in ITEM_PROPS:
            if p in ("x", "y") and "while" not in block:
                continue
            items.append(_item(p, KIND_PROPERTY, d, p + " "))
        if ikind in ("checkbox", "checkboxes"):
            items.append(_item(CHECKBOX_PROP[0], KIND_PROPERTY, CHECKBOX_PROP[1], CHECKBOX_PROP[0] + " "))
        if re.search(r'\b(?:name)\s+$', bw):
            return _result([], prefix, True)
        return _result(items, prefix, True)

    if block == "screen":
        if re.search(r'\btitle\s+$', bw):
            return _result([], prefix, True) if quote else None
        items = [_item(p, KIND_PROPERTY, d, p + " ") for p, d in SCREEN_PROPS]
        return _result(items, prefix, True)

    if block == "signal":
        items = [
            _item("id", KIND_KEYWORD, "id \"信号名\" { ... }", 'id "'),
            _item("type", KIND_KEYWORD, "事件类型：type \"click\" / \"options\"", 'type "'),
        ]
        return _result(items, prefix, True)

    if block == "signal_id":
        # 信号块第一行可以写 type；其余是 AIL 语句，交给核心
        if not seg.strip():
            items = [
                _item('type "click"', KIND_KEYWORD, "点击事件（默认）", 'type "click"'),
                _item('type "options"', KIND_KEYWORD, "选项变化事件", 'type "options"'),
            ]
            return _result(items, prefix, False)
        return None

    if block == "ail":
        return None

    # 4) 顶层：& 后补充 tk 块、通用别名
    amp = _top_amp_items(bw, prefix, names)
    if amp is not None:
        return amp

    if block == "top":
        items = [_item(n, KIND_MODULE, "包别名 tk（import tk）", n) for n in sorted(names)]
        items.append(_item("group", KIND_KEYWORD, "组管理：group(1).text \"xxx\"", "group("))
        items.append(_item("group.id", KIND_KEYWORD, "定义组：group.id(1) { ... }", "group.id("))
        return _result(items, prefix, False)

    return None
