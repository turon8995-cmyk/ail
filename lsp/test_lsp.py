#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ail_lsp.py 的最小协议自测：启动服务、initialize、didOpen、completion。"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "lsp", "ail_lsp.py")


class Client:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, SERVER, "--stdio"],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.next_id = 1

    def send(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.proc.stdin.write(b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data)
        self.proc.stdin.flush()

    def read(self):
        headers = {}
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("server closed")
            if line in (b"\r\n", b"\n"):
                break
            k, _, v = line.decode().partition(":")
            headers[k.strip().lower()] = v.strip()
        n = int(headers["content-length"])
        return json.loads(self.proc.stdout.read(n).decode("utf-8"))

    def request(self, method, params):
        mid = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        while True:
            msg = self.read()
            if msg.get("id") == mid:
                return msg

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self):
        try:
            self.request("shutdown", {})
            self.notify("exit", {})
        except Exception:
            pass
        try:
            self.proc.terminate()
        except Exception:
            pass


def utf16_len(s):
    return len(s.encode("utf-16-le")) // 2


def check(c, uri, doc, line, char, expect, forbid=()):
    c.notify("textDocument/didOpen", {"textDocument": {
        "uri": uri, "languageId": "ail", "version": 1, "text": doc}})
    resp = c.request("textDocument/completion", {"textDocument": {"uri": uri},
                                                 "position": {"line": line, "character": char}})
    assert "result" in resp, resp
    labels = [it["label"] for it in resp["result"]["items"]]
    for label in expect:
        assert label in labels, "missing %r; got %r" % (label, labels)
    for label in forbid:
        assert label not in labels, "unexpected %r; got %r" % (label, labels)
    return labels


def line_col(lines, needle, after_len=None):
    """找包含 needle 的行，光标在 after_len 字符后（默认 needle 结尾），返回 UTF-16 列。"""
    for i, line in enumerate(lines):
        if needle in line:
            prefix = line[:line.index(needle) + (len(needle) if after_len is None else after_len)]
            return i, utf16_len(prefix)
    raise AssertionError("line not found: %r" % needle)


def main():
    c = Client()
    try:
        init = c.request("initialize", {
            "rootUri": None, "capabilities": {},
            "workspaceFolders": [{"uri": "file:///" + ROOT.replace("\\", "/"), "name": "ail"}],
        })
        assert "completionProvider" in init["result"]["capabilities"], init
        c.notify("initialized", {})

        doc = """X: int a 1
X: def f(n) { return n }
X:&test_1.with(test_2).new(w, X:a) {
    string name "hi"
    float score 1.5
    def run(v) { return v }
    def show() { return name }
}
&test_2 {
    int tes 9
    def twice() { return tes }
}
l.get(&test_2)
print(X.a)
print(l.tes)
print(1)
&main { print("m") }
X: int a 1
train layer ly{1,4}
>f
def deco(a) { return a }
"""
        lines = doc.splitlines()
        uri = "file:///test_doc.ail"

        # 按字符定位
        def at(needle, offset_in_needle_end=None, absolute=None):
            for i, line in enumerate(lines):
                if needle in line:
                    idx = line.index(needle)
                    if absolute is not None:
                        prefix = line[:absolute]
                    else:
                        prefix = line[:idx + len(needle) + (offset_in_needle_end or 0)]
                    return i, utf16_len(prefix)
            raise AssertionError(needle)

        # print(X.a) 中，光标在 X. 之后
        i, ch = at("print(X.a)", absolute=8)
        labels = check(c, uri, doc, i, ch, ["a", "f"], ["tes"])

        # 变量 -> 类 l.，光标在 l. 之后
        i, ch = at("print(l.tes)", absolute=len("print(l."))
        labels = check(c, uri, doc, i, ch, ["tes", "twice", "run"], ["a"])

        # 通用前缀 pri
        i, ch = at("print(1)", absolute=len("pri"))
        labels = check(c, uri, doc, i, ch, ["print"], ["tes"])

        # & 后类名/内置类
        i, ch = at("&main {", absolute=1)
        labels = check(c, uri, doc, i, ch, ["main", "exit", "try", "test_1", "test_2"])

        # X: 后集合上下文
        i, ch = at("X: int a 1", absolute=len("X: "))
        labels = check(c, uri, doc, i, ch, ["int", "float", "a", "f"], ["tes"])

        # train 后 layer
        i, ch = at("train layer ly", absolute=len("train "))
        labels = check(c, uri, doc, i, ch, ["layer"])

        # > 装饰器后函数名
        i, ch = at(">f", absolute=1)
        labels = check(c, uri, doc, i, ch, ["deco"])

        # UTF-16 偏移（同一个行内有 emoji，需要按 UTF-16 列计算）
        doc2 = doc.replace("print(1)", 'print("😀") X.a')
        lines2 = doc2.splitlines()
        i, ch = None, None
        for j, line in enumerate(lines2):
            if "😀" in line:
                i, ch = j, utf16_len(line[:line.index("X.") + 2])
                break
        assert i is not None
        labels = check(c, uri + "2", doc2, i, ch, ["a", "f"])

        # tk 包补全（package/tk/tk_lsp.py 经 package.acfg 的 lsp 字段加载）
        tkdoc = """import tk

&tk(1) {
    screen {
        size (400x300)
        background (white)
    }
    control {
        control new label(1) {
            name "label"
            text "hello"
            background (red)
        }
        control new button(2) {
            bind "click"
        }
        control new checkboxes(3) {
            option {
                "A" 0
            }
        }
        singal {
            id "click" {
                type "click"
                print("x")
            }
        }
    }
}
&tk(1).set.control.
&tk(1).set.control.label(1).
&tk(1).
tk.
signal &tk.
label.text set "x"
tk.get("c
"""
        tkuri = "file:///tk_doc.ail"
        tk_lines = tkdoc.splitlines()

        def tkat(needle, col_in_line):
            for j, ln in enumerate(tk_lines):
                if needle in ln:
                    idx = ln.index(needle)
                    return j, utf16_len(ln[:idx + col_in_line])
            raise AssertionError(needle)

        i, ch = tkat("&tk(1) {", 1)
        check(c, tkuri, tkdoc, i, ch, ["tk", "main"])
        i, ch = tkat("tk.", len("tk."))
        check(c, tkuri, tkdoc, i, ch, ["run", "get", "set"])
        i, ch = tkat("&tk(1).", len("&tk(1)."))
        check(c, tkuri, tkdoc, i, ch, ["set"])
        i, ch = tkat("&tk(1).set.control.", len("&tk(1).set.control."))
        check(c, tkuri, tkdoc, i, ch, ["label", "button"])
        i, ch = tkat("&tk(1).set.control.label(1).", len("&tk(1).set.control.label(1)."))
        check(c, tkuri, tkdoc, i, ch, ["text", "background"])
        i, ch = tkat("control new label(1) {", len("control new "))
        check(c, tkuri, tkdoc, i, ch, ["label", "button", "input", "checkboxes"])
        i, ch = tkat("background (red)", len("background ("))
        check(c, tkuri, tkdoc, i, ch, ["red", "blue"])
        i, ch = tkat('type "click"', len("type "))
        check(c, tkuri, tkdoc, i, ch, ["click", "options"])
        i, ch = tkat('bind "click"', len("bind "))
        check(c, tkuri, tkdoc, i, ch, ["click"])
        i, ch = tkat("signal &tk.", len("signal &tk."))
        check(c, tkuri, tkdoc, i, ch, ["click"])
        i, ch = tkat('label.text set "x"', len("label."))
        check(c, tkuri, tkdoc, i, ch, ["text", "background"])
        i, ch = tkat('tk.get("c', len('tk.get("'))
        check(c, tkuri, tkdoc, i, ch, ["label"])

        # 组管理 group 补全
        guri = "file:///tk_group_doc.ail"
        gdoc1 = 'import tk\n&tk(1) {\n    group.id(1) '
        check(c, guri, gdoc1, 2, len(gdoc1.split("\n")[2]), ["{"])
        gdoc2 = 'import tk\n&tk(1) {\n    group.id(1) {\n        \n    }\n}\n'
        check(c, guri, gdoc2, 3, 8, ["control", "graphics", "new", "button", "rect"])
        gdoc3 = 'import tk\n&tk(1){}\ngroup(1).'
        check(c, guri, gdoc3, 2, len(gdoc3.split("\n")[2]),
              ["text", "position", "background", "bind"])
        gdoc4 = 'import tk\n&tk(1){}\ngroup(1).text '
        check(c, guri, gdoc4, 2, len(gdoc4.split("\n")[2]), ["set"])
        gdoc5 = 'import tk\n&tk(1){\n    contorl {\n        new button { name "gb" }\n    }\n    group.id(1) {\n        '
        check(c, guri, gdoc5, 6, 8, ["gb", "control", "new", "button"])
        gdoc6 = 'import tk\n&tk(1){\n    group.id(1) {\n        button {\n            '
        check(c, guri, gdoc6, 4, 12, ["name", "text", "position", "group"])
        gdoc7 = 'import tk\n&tk(1){}\ngroup(1) '
        check(c, guri, gdoc7, 2, len(gdoc7.split("\n")[2]), ["{"])
        gdoc8 = 'import tk\n&tk(1){}\ngroup.id('
        check(c, guri, gdoc8, 2, len(gdoc8.split("\n")[2]), [])

        print("OK: all completion checks passed")
    finally:
        c.close()


if __name__ == "__main__":
    main()
