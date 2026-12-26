from attributes import *
from base_syntax import tokenize, split_statements
from runtime import execute, run_stmt
import sys
import os
import advanced_syntax
import ail_import
import ail_scene
import ail_core as core
import nn.nn_syntax
import time
from ail_errors import err, format_exc
def src(text):
    tokens = tokenize(text)
    stmts = split_statements(tokens)
    handled = []
    has_main = False
    # 先注册 &main / &exit / &try 的定义（这样 main 里或更早的报错能被 try 捕获；
    # 且 &main 若存在，无论定义在哪都最先运行）。
    for stmt in stmts:
        if not stmt or stmt[0] != "&":
            continue
        try:
            info = ail_scene._parse_amp(stmt)
        except Exception:
            continue
        if info.get("block") is not None and info.get("base") in ("main", "exit", "try"):
            ail_scene.handle_amp_stmt(stmt)
            handled.append(stmt)
            if info.get("base") == "main":
                has_main = True
    if has_main:
        ail_scene.run_main()
        return
    for stmt in stmts:
        if any(stmt is h for h in handled):
            continue
        run_stmt(stmt)

def run_file(path):
    if not os.path.isfile(path):
        print(err("E004", path=path), file=sys.stderr)
        return 2
    with open(path, encoding="utf-8") as f:
        text = f.read()
    IMPORT_STATE["current"] = os.path.dirname(os.path.abspath(path))
    try:
        src(text)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 0
    except KeyboardInterrupt:
        print("\n" + err("E002"), file=sys.stderr)
        return 1
    except BaseException as exc:
        print(err("E001", msg=format_exc(exc)), file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    argv = [a for a in sys.argv[1:] if a != "-"]
    if argv:
        argv[0] = argv[0].lstrip("-")
    if argv and argv[0] == "src":
        if len(argv) < 2:
            print(err("E005"), file=sys.stderr)
            sys.exit(2)
        sys.exit(run_file(argv[1]))
    # 测试
#    src('''
#&layer xx
#layer{
#50,60
#60,30
#}
#
#&train_main
#def train() {
#    print("训练中")
#}
#
#print("完成")
#    ''')
