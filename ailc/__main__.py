import os
import shutil
import subprocess
import sys

from .driver import Project, CompileError
from . import build as buildmod
from . import export as exportmod

RUNTIME_DIR = buildmod.runtime_dir()

USAGE = """ailc 命令行

用法：
    ailc check <file.ail>                      前端/语义检查并打印摘要
    ailc run <file.ail> [--cython]             编译后立即运行
    ailc build <file.ail> --out DIR            生成可分发 Python 包（含导入源文件，已去注释）
    ailc build <file.ail> --cython --out DIR   生成 .pyx
    ailc exe <file.ail> --out DIR              生成 onedir exe 目录
    ailc exe <file.ail> --out DIR --onefile    生成单文件 exe（_internal 与导入源文件打进 exe）
    ailc pack-compiler [--out DIR]             把编译器本身打包成 ailc.exe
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
                raise SystemExit("--out 缺少目录")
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
        raise SystemExit("缺少 .ail 文件")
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
        print(f"编译错误: {exc}", file=sys.stderr)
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
        print(f"编译错误: {exc}", file=sys.stderr)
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
            print(f"构建失败: {exc}", file=sys.stderr)
            return 1
    else:
        project.write(out_dir, ".py")
    env = os.environ.copy()
    parts = [out_dir, RUNTIME_DIR]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return subprocess.call([py, "-c", f"import {name}"], env=env)


def _write_py_package(out_dir, project):
    """模块 + ailrt.py + app.py + run.bat + 导入的 .py/.ail 源文件（递归、去注释）。"""
    written = project.write(out_dir, ".py")
    ailrt_src = os.path.join(RUNTIME_DIR, "ailrt.py")
    if os.path.isfile(ailrt_src):
        shutil.copyfile(ailrt_src, os.path.join(out_dir, "ailrt.py"))

    entry = project.entry_name
    app = os.path.join(out_dir, "app.py")
    with open(app, "w", encoding="utf-8") as f:
        f.write("# 由 ailc 生成：Python 后端启动器\n")
        f.write("import os\nimport sys\n")
        f.write("sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n")
        f.write(f"import {entry}  # noqa: F401\n")
    bat = os.path.join(out_dir, "run.bat")
    with open(bat, "w", encoding="ascii", newline="\r\n") as f:
        f.write("@echo off\r\n")
        f.write("cd /d \"%~dp0\"\r\n")
        f.write("chcp 65001 >nul\r\n")
        f.write("python \"%~dp0app.py\"\r\n")
        f.write("pause\r\n")

    exported = exportmod.export_sources(project, out_dir,
                                        getattr(project, "root", None))
    written += [app, bat, os.path.join(out_dir, "ailrt.py")]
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
        print(f"编译错误: {exc}", file=sys.stderr)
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
        print(f"编译错误: {exc}", file=sys.stderr)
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
