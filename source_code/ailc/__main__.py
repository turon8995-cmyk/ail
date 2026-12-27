import os
import shutil
import subprocess
import sys

from .driver import Project, CompileError
from . import build as buildmod
from . import export as exportmod

from ail_errors import err, install_dir, config_file

RUNTIME_DIR = buildmod.runtime_dir()

USAGE = """ailc / ail 命令行

用法：
    ail check <file.ail>                       前端/语义检查并打印摘要
    ail run <file.ail> [--cython]              编译后立即运行
    ail build <file.ail> --out DIR             生成可分发 Python 包（含导入源文件，已去注释）
    ail build <file.ail> --cython --out DIR    生成 .pyx
    ail exe <file.ail> --out DIR               生成 onedir exe 目录
    ail exe <file.ail> --out DIR --onefile     生成单文件 exe（_internal 与导入源文件打进 exe）
    ail cfg <类型> <名字>                      在 config/ 新建 <名字>.acfg（类型: error/opt/cfg/build）
    ail pack-compiler [--out DIR]              把编译器本身打包成 ailc.exe / ail.exe
"""


def _usage():
    print(USAGE.strip())
    return 2


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return _usage()
    cmd = argv.pop(0)
    if cmd == "check":
        return cmd_check(argv)
    if cmd == "run":
        return cmd_run(argv)
    if cmd == "build":
        return cmd_build(argv)
    if cmd == "exe":
        return cmd_exe(argv)
    if cmd == "cfg":
        return cmd_cfg(argv)
    if cmd == "pack-compiler":
        return cmd_pack_compiler(argv)
    return _usage()


def _parse_args(argv):
    flags = set()
    out_dir = None
    positional = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--out":
            if i + 1 >= len(argv):
                raise SystemExit(err("E164"))
            out_dir = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--"):
            flags.add(arg)
            i += 1
            continue
        positional.append(arg)
        i += 1
    return positional, flags, out_dir


def _entry(argv):
    positional, _, _ = _parse_args(argv)
    if not positional:
        raise SystemExit(err("E165"))
    return positional[0]


def cmd_check(argv):
    try:
        path = _entry(argv)
        project = Project()
        name = project.compile_entry(path)
        from .frontend import compile_source
        from .sema import analyze
        source = open(path, encoding="utf-8").read()
        info = analyze(compile_source(source))
        print(f"入口: {path}  ->  {name}")
        print(f"函数: {len(info.functions)}  类: {len(info.classes)}  "
              f"全局变量: {len(info.globals)}  import: {len(info.imports)}")
        print(f"可静态标注为 double 的变量: "
              f"{', '.join(sorted(info.typed_num)) or '（无）'}")
        print(f"需要 last_value 追踪: {info.needs_tracking}")
        print(f"layer: {sorted(info.layer_rows)}")
        for fn in info.functions.values():
            print(f"  def {fn.key}({', '.join(fn.params)}) "
                  f"decorator={fn.decorator!r} -> {fn.return_type}")
        return 0
    except CompileError as exc:
        print(err("E166", msg=exc), file=sys.stderr)
        return 1


def cmd_run(argv):
    positional, flags, out_dir = _parse_args(argv)
    path = _entry(argv)
    cython = "--cython" in flags
    if out_dir is None:
        out_dir = os.path.join("build", "ailcy") if cython \
            else os.path.join("build", "ailpy")
    project = Project(cython=cython)
    try:
        name = project.compile_entry(path)
    except CompileError as exc:
        print(err("E166", msg=exc), file=sys.stderr)
        return 1
    try:
        py = buildmod.python_exe()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if cython:
        try:
            project.write(out_dir, ".pyx")
            buildmod.build_cython(out_dir, project.module_names, verbose=False)
        except RuntimeError as exc:
            print(err("E167", msg=exc), file=sys.stderr)
            return 1
    else:
        project.write(out_dir, ".py")
    env = os.environ.copy()
    parts = [out_dir, RUNTIME_DIR]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["AIL_ERROR_CONFIG"] = config_file()
    runner = (
        "import sys\n"
        "from ail_errors import err, format_exc\n"
        "try:\n"
        f"    import {name}\n"
        "except SystemExit:\n"
        "    raise\n"
        "except KeyboardInterrupt:\n"
        "    print('\\n' + err('E002'), file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "except BaseException as _exc:\n"
        "    print(err('E001', msg=format_exc(_exc)), file=sys.stderr)\n"
        "    sys.exit(1)\n"
    )
    return subprocess.call([py, "-c", runner], env=env)


def cmd_cfg(argv):
    positional, flags, out_dir = _parse_args(argv)
    if len(positional) < 2:
        return _usage()
    kind, name = positional[0], positional[1]
    allowed = ("error", "opt", "cfg", "build")
    if kind not in allowed:
        print(f"未知 acfg 类型: {kind}（可选: {', '.join(allowed)}）",
              file=sys.stderr)
        return 1
    if not name.endswith(".acfg"):
        name += ".acfg"
    base = out_dir or "config"
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, name)
    if os.path.exists(path):
        print(f"文件已存在: {path}", file=sys.stderr)
        return 1
    with open(path, "w", encoding="utf-8") as f:
        f.write(f'type:"{kind}"\n')
        if kind == "error":
            f.write("# 错误码 = 模板文本，例如: E001 = 未定义变量: {name}\n")
        elif kind == "opt":
            f.write("# 优化器配置（供 .aopt 使用）\n")
        elif kind == "build":
            f.write("# 构造配置\n")
        else:
            f.write("# 编译器配置\n")
    print(os.path.abspath(path))
    return 0


def _write_py_package(out_dir, project):
    """模块 + ailrt.py + ail_core.py + app.py + run.bat + 导入的 .py/.ail 源文件（递归、去注释）。"""
    written = project.write(out_dir, ".py")
    for runtime_file in ("ailrt.py", "ail_core.py", "ail_package.py", "ail_errors.py"):
        src = os.path.join(RUNTIME_DIR, runtime_file)
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(out_dir, runtime_file))
    ail_errors_src = os.path.join(RUNTIME_DIR, "ail_errors.py")
    cfg_src = os.path.join(install_dir(), "config")
    if os.path.isdir(cfg_src):
        shutil.copytree(cfg_src, os.path.join(out_dir, "config"),
                        dirs_exist_ok=True)

    entry = project.entry_name
    app = os.path.join(out_dir, "app.py")
    with open(app, "w", encoding="utf-8") as f:
        f.write("# 由 ailc 生成：Python 后端启动器\n")
        f.write("import os\nimport sys\n")
        f.write("sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n")
        f.write("from ail_errors import err, format_exc\n")
        f.write("try:\n")
        f.write(f"    import {entry}  # noqa: F401\n")
        f.write("except SystemExit:\n")
        f.write("    raise\n")
        f.write("except KeyboardInterrupt:\n")
        f.write('    print("\\n" + err("E002"), file=sys.stderr)\n')
        f.write("    sys.exit(1)\n")
        f.write("except BaseException as _exc:\n")
        f.write('    print(err("E001", msg=format_exc(_exc)), file=sys.stderr)\n')
        f.write("    sys.exit(1)\n")
    bat = os.path.join(out_dir, "run.bat")
    with open(bat, "w", encoding="ascii", newline="\r\n") as f:
        f.write("@echo off\r\n")
        f.write("cd /d \"%~dp0\"\r\n")
        f.write("chcp 65001 >nul\r\n")
        f.write("python \"%~dp0app.py\"\r\n")
        f.write("pause\r\n")

    exported = exportmod.export_sources(project, out_dir,
                                        getattr(project, "root", None))
    written += [app, bat, os.path.join(out_dir, "ailrt.py"),
                os.path.join(out_dir, "ail_core.py"),
                os.path.join(out_dir, "ail_package.py"),
                os.path.join(out_dir, "ail_errors.py")]
    return written, exported


def cmd_build(argv):
    positional, flags, out_dir = _parse_args(argv)
    path = _entry(argv)
    cython = "--cython" in flags
    if out_dir is None:
        out_dir = "build/ailcy" if cython else "build/ailpy"
    project = Project(cython=cython)
    try:
        project.compile_entry(path)
    except CompileError as exc:
        print(err("E166", msg=exc), file=sys.stderr)
        return 1
    exported = []
    if cython:
        written = project.write(out_dir, ".pyx")
    else:
        written, exported = _write_py_package(out_dir, project)
    for item in written:
        if os.path.exists(item):
            print(item)
    if not cython:
        if exported:
            print(f"\n已导出 {len(exported)} 个导入源文件（保持相对路径，已去注释）:")
            for rel, kind in exported:
                print(f"  {rel}  [{kind}]")
        print(f"\n分发目录: {os.path.abspath(out_dir)}")
        print("目标机有 Python 时双击 run.bat 即可；"
              "也可在该目录执行 python -m PyInstaller app.py 打成 exe。")
    return 0


def cmd_exe(argv):
    positional, flags, out_dir = _parse_args(argv)
    path = _entry(argv)
    if out_dir is None:
        out_dir = "build/cython"
    if "--pause" in flags:
        pause = True
    elif "--no-pause" in flags:
        pause = False
    else:
        pause = None
    project = Project(cython=True)
    try:
        project.compile_entry(path)
    except CompileError as exc:
        print(err("E166", msg=exc), file=sys.stderr)
        return 1
    project.write(out_dir, ".pyx")
    return buildmod.build_exe(project, out_dir, RUNTIME_DIR, pause=pause,
                              onefile=("--onefile" in flags))


def cmd_pack_compiler(argv):
    positional, flags, out_dir = _parse_args(argv)
    if out_dir is None:
        out_dir = "build/compiler"
    try:
        return buildmod.build_compiler(out_dir)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
