"""集中错误信息：错误码 -> 模板定义在安装目录的 config/error.acfg。"""
import os
import re
import sys

_cache = {}
_LOC = [None, None]  # 当前执行位置 [line, col]
_LOC_TAIL = re.compile(r" \((?:l:\d+,c:\d+|第 \d+ 行(?:, 第 \d+ 列)?)\)$")


def set_location(line=None, col=None):
    _LOC[0] = line
    _LOC[1] = col


def get_location():
    return _LOC[0], _LOC[1]


def location_suffix(line=None, col=None):
    if line is None:
        line, col = _LOC[0], _LOC[1]
    if not line:
        return ""
    if col:
        return f" (l:{line},c:{col})"
    return f" (第 {line} 行)"


def install_dir():
    """安装目录：打包后为 exe 所在目录；源码运行为项目根目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def config_file():
    override = os.environ.get("AIL_ERROR_CONFIG")
    if override:
        return os.path.abspath(override)
    return os.path.join(install_dir(), "config", "error.acfg")


def load(path=None, force=False):
    path = os.path.abspath(path or config_file())
    if not force and path in _cache:
        return _cache[path]
    table = {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or line.startswith("//"):
                    continue
                if "=" not in line:
                    continue
                code, value = line.split("=", 1)
                table[code.strip()] = value.strip().replace("\\n", "\n")
    except OSError:
        table = {}
    _cache[path] = table
    return table


def template(code, path=None):
    path = os.path.abspath(path or config_file())
    table = load(path)
    if code in table:
        return table[code]
    if not table and not os.path.isfile(path):
        return "错误配置缺失: config/error.acfg"
    return "错误码未在 error.acfg 中定义"


def err(code, **params):
    # 外层包装（如 运行错误: {msg} / 编译错误: {msg}）若包着一条已带错误码的消息，
    # 把内层错误码提到最前，只显示一个编号，避免 [E001] 运行错误: [E023] ...
    msg = params.get("msg")
    display_code = code
    if msg is not None and not isinstance(msg, str):
        msg = str(msg)
        params = dict(params)
        params["msg"] = msg
    if isinstance(msg, str):
        m = re.match(r"^\[([A-Z]+\d+)\]\s*(.*)$", msg, re.S)
        if m:
            display_code = m.group(1)
            params = dict(params)
            params["msg"] = m.group(2)
    tpl = template(code)
    if params:
        try:
            tpl = tpl.format(**params)
        except (KeyError, IndexError, ValueError):
            pass
    text = f"[{display_code}] {tpl}"
    if _LOC[0] is not None and not _LOC_TAIL.search(text):
        text += location_suffix()
    return text


def format_exc(exc):
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    return str(exc) or type(exc).__name__


class AilError(Exception):
    def __init__(self, code, **params):
        self.code = code
        self.params = params
        super().__init__(err(code, **params))
