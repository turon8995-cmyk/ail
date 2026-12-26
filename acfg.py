"""统一 .acfg 配置读取/创建。

所有 .acfg 文件必须以 `type:"<kind>"` 开头：
  error / opt / cfg / build
后续每行是 `key = value`（可带引号）；# 或 // 开头为注释。
"""
import os

ACFG_TYPES = ("error", "opt", "cfg", "build")

DEFAULTS = {
    "error": [
        'type:"error"',
        "# AIL 错误信息配置：错误码 = 模板文本（代码里只写错误码，显示时自动替换）",
        "# 模板占位符用 {name}；换行写 \\n。显示时会自动在前面加 [错误码]。",
        "E001 = 运行错误: {msg}",
        "E002 = 运行已中断",
        "E003 = 无法读取输入",
        "E004 = 找不到文件: {path}",
    ],
    "opt": [
        'type:"opt"',
        "# 优化器配置（train opt 使用）",
        "param {",
        "lr = 0.01",
        "beta_1 = 0.9",
        "beta_2 = 0.999",
        "eps = 0.00000001",
        "}",
        "state {",
        "m",
        "v",
        "t",
        "}",
    ],
    "cfg": [
        'type:"cfg"',
        "# 编译器配置",
        "out = build/ailpy",
        "cython = false",
    ],
    "build": [
        'type:"build"',
        "# 构造配置",
        "out = build/ailpy",
        "onefile = false",
    ],
}


def parse_type(line):
    """解析 type:\"kind\" 行，不是类型行时返回 None。"""
    s = line.strip()
    if not s.startswith("type"):
        return None
    rest = s[4:].lstrip()
    if not rest.startswith(":"):
        return None
    value = rest[1:].strip().strip('"').strip("'")
    return value


def load_acfg(path):
    """返回 {"type": str|None, "values": {key: str}, "raw": [(key, value)]}。"""
    result = {"type": None, "values": {}, "raw": []}
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.readlines()
    except OSError:
        return result
    in_block = False
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        kind = parse_type(line)
        if kind is not None:
            result["type"] = kind
            continue
        if in_block:
            if line == "}":
                in_block = False
            continue
        if line.endswith("{"):
            in_block = True
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            result["values"][key] = value
            result["raw"].append((key, value))
    return result


def acfg_path(name, base="config"):
    """`ail cfg <type> <name>` 的文件路径。name 可以带 .acfg 或路径。"""
    if name.endswith(".acfg") or os.sep in name or "/" in name:
        path = name
    else:
        path = os.path.join(base, name + ".acfg")
    return os.path.abspath(path)


def create_acfg(kind, name, base="config"):
    if kind not in ACFG_TYPES:
        raise ValueError(f"未知 acfg 类型: {kind}（可用: {', '.join(ACFG_TYPES)}）")
    path = acfg_path(name, base)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(DEFAULTS[kind]) + "\n")
    return path
