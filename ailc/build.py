import os
import shutil
import subprocess
import sys
from ail_errors import err, install_dir


# ---------------- 路径 / 外部 Python ----------------
def runtime_dir():
    """ailrt.py 所在目录：源码运行时是项目根；打包后是 PyInstaller 的 _MEIPASS。"""
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if base and os.path.isfile(os.path.join(base, "ailrt.py")):
            return base
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        if os.path.isfile(os.path.join(exe_dir, "ailrt.py")):
            return exe_dir
        if base:
            return base
        return exe_dir
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def python_exe():
    env = os.environ.get("AIL_PYTHON")
    if env and os.path.isfile(env):
        return env
    if not getattr(sys, "frozen", False):
        return sys.executable
    found = shutil.which("python") or shutil.which("python3") \
        or shutil.which("python.exe") or shutil.which("python3.exe")
    if found:
        return found
    raise RuntimeError(err("E160"))


def _candidate_pylibs():
    here = runtime_dir()
    return [
        os.environ.get("AIL_CYTHON_LIBS"),
        os.path.join(here, "vendor"),
        os.path.join(here, "_scratch", "toolchain", "pylibs"),
        os.path.join(here, "pylibs"),
    ]


def ensure_cython():
    try:
        import Cython  # noqa: F401
        return True
    except ImportError:
        pass
    for path in _candidate_pylibs():
        if path and os.path.isdir(path):
            sys.path.insert(0, path)
            try:
                import Cython  # noqa: F401
                return True
            except ImportError:
                sys.path.pop(0)
    return False


def _env_with_cython():
    env = os.environ.copy()
    extra = [p for p in _candidate_pylibs() if p and os.path.isdir(p)]
    if extra:
        parts = extra
        if env.get("PYTHONPATH"):
            parts = parts + [env["PYTHONPATH"]]
        env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


# ---------------- Cython 扩展 ----------------
SETUP_TEMPLATE = '''# 由 ailc 生成：编译 AIL 产出的 .pyx
from setuptools import Extension, setup
from Cython.Build import cythonize

EXTENSIONS = [
{extensions}
]

setup(
    name="ail_compiled",
    ext_modules=cythonize(
        EXTENSIONS,
        language_level=3,
        compiler_directives={{"boundscheck": False, "wraparound": False}},
        quiet=True,
    ),
    script_args=["build_ext", "--inplace", "--compiler=mingw32"],
)
'''


def write_setup(out_dir, module_names):
    lines = []
    for name in module_names:
        lines.append(f'    Extension("{name}", ["{name}.pyx"]),')
    path = os.path.join(out_dir, "setup.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(SETUP_TEMPLATE.format(extensions="\n".join(lines)))
    return path


def build_cython(out_dir, module_names, verbose=True):
    py = python_exe()
    if not getattr(sys, "frozen", False) and not ensure_cython():
        raise RuntimeError(err("E161"))
    setup_path = os.path.abspath(write_setup(out_dir, module_names))
    proc = subprocess.run([py, setup_path],
                          cwd=out_dir, env=_env_with_cython(),
                          capture_output=not verbose, text=True)
    if proc.returncode != 0:
        if not verbose:
            sys.stderr.write((proc.stdout or "") + (proc.stderr or ""))
        raise RuntimeError(err("E162"))
    return True


def _pyinstaller_available():
    try:
        py = python_exe()
    except RuntimeError:
        return False
    if not getattr(sys, "frozen", False):
        try:
            import PyInstaller 
            return True
        except ImportError:
            return False
    proc = subprocess.run([py, "-c", "import PyInstaller"],
                          capture_output=True)
    return proc.returncode == 0


# ---------------- 目标程序 exe ----------------
def build_exe(project, out_dir, runtime_dir_path, pause=None, onefile=False):
    """产物：
    - 默认 onedir：<out_dir>/dist/ailapp/ 目录（exe + _internal + 导入源文件）
    - onefile：<out_dir>/dist/ailapp.exe 单文件（_internal 与导入源文件一起打进 exe，
      运行时由 PyInstaller 自解压到系统临时目录 _MEIxxxx）

    pause：None = auto（交互式控制台才等回车），True = 总是等，False = 不等。
    """
    py = python_exe()
    build_cython(out_dir, project.module_names)

    mode = "auto" if pause is None else ("always" if pause else "never")
    launcher = os.path.abspath(os.path.join(out_dir, "app.py"))
    with open(launcher, "w", encoding="utf-8") as f:
        f.write("# 由 ailc 生成：入口启动器\n")
        f.write("import os\nimport sys\n\n")
        f.write("_here = os.path.dirname(os.path.abspath(sys.argv[0]))\n")
        f.write("for _p in (_here, os.getcwd()):\n")
        f.write("    if _p not in sys.path:\n")
        f.write("        sys.path.insert(0, _p)\n\n")
        f.write("from ail_errors import err, format_exc\n\n")
        f.write(f'_PAUSE_MODE = "{mode}"\n\n')
        f.write("def _ail_pause():\n")
        f.write("    try:\n")
        f.write('        if _PAUSE_MODE == "always":\n')
        f.write('            input("\\nPress Enter to exit...")\n')
        f.write('        elif _PAUSE_MODE == "auto" and sys.stdin is not None \\\n')
        f.write("                and sys.stdin.isatty():\n")
        f.write('            input("\\nPress Enter to exit...")\n')
        f.write("    except (EOFError, OSError):\n")
        f.write("        pass\n\n")
        f.write("_status = 0\n")
        f.write("try:\n")
        f.write("    import ailrt  # noqa: F401\n")
        for name in project.module_names:
            f.write(f"    import {name}  # noqa: F401\n")
        f.write("except SystemExit:\n")
        f.write("    raise\n")
        f.write("except KeyboardInterrupt:\n")
        f.write('    print("\\n" + err("E002"), file=sys.stderr)\n')
        f.write("    _status = 1\n")
        f.write("except BaseException as _exc:\n")
        f.write('    print(err("E001", msg=format_exc(_exc)), file=sys.stderr)\n')
        f.write("    _status = 1\n\n")
        f.write("_ail_pause()\n")
        f.write("if _status:\n")
        f.write("    raise SystemExit(_status)\n")

    if not _pyinstaller_available():
        print(err("E168"), file=sys.stderr)
        return 1

    work = os.path.abspath(os.path.join(out_dir, "pyi_work"))
    spec = os.path.abspath(os.path.join(out_dir, "pyi_spec"))
    dist = os.path.abspath(os.path.join(out_dir, "dist"))
    args = [
        py, "-m", "PyInstaller",
        "--onefile" if onefile else "--onedir",
        "--noconfirm", "--name", "ailapp",
        "--paths", os.path.abspath(out_dir),
        "--paths", os.path.abspath(runtime_dir_path),
        "--distpath", dist,
        "--workpath", work,
        "--specpath", spec,
        "--hidden-import", "ailrt",
        "--hidden-import", "ail_core",
        "--hidden-import", "ail_package",
        "--hidden-import", "numpy",
    ]
    for name in project.module_names:
        args += ["--hidden-import", name]

    if not onefile:
        args.append(launcher)
    else:
        # onefile 只把 _internal（CPython、numpy、编译后的模块）合并进 exe；
        # 导入的 .py/.ail 源文件夹仍放在 exe 旁边（保持外置，去注释）。
        args.append(launcher)

    proc = subprocess.run(args, cwd=out_dir)
    if proc.returncode != 0:
        print(err("E169"), file=sys.stderr)
        return proc.returncode

    from . import export as exportmod
    if onefile:
        target_dir = dist
        target = os.path.join(dist, "ailapp.exe")
    else:
        target_dir = os.path.join(dist, "ailapp")
        target = os.path.join(target_dir, "ailapp.exe")

    # 把 AIL import 的 .py/.ail 按相对路径复制到 exe 旁边/目录里（递归、去注释）。
    cfg_src = os.path.join(install_dir(), "config")
    if os.path.isdir(cfg_src):
        shutil.copytree(cfg_src, os.path.join(target_dir, "config"),
                        dirs_exist_ok=True)
    exported = exportmod.export_sources(project, target_dir,
                                        getattr(project, "root", None))
    if exported:
        print(f"已导出 {len(exported)} 个导入源文件（保持相对路径，已去注释）")
    print(target)
    return 0


def build_compiler(out_dir="build/compiler", names=("ailc", "ail")):
    """把编译器打包成 onedir 的 ailc.exe / ail.exe（含 ailrt.py、ail_core.py、可选 vendor/Cython）。"""
    py = python_exe()
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    root = runtime_dir()
    if getattr(sys, "frozen", False):
        root = os.path.dirname(os.path.abspath(__file__))
        root = os.path.dirname(root)

    check = subprocess.run([py, "-c", "import PyInstaller"], capture_output=True)
    if check.returncode != 0:
        raise RuntimeError(err("E163"))

    ailrt_path = os.path.join(root, "ailrt.py")
    ail_core_path = os.path.join(root, "ail_core.py")
    ail_package_path = os.path.join(root, "ail_package.py")
    ail_errors_path = os.path.join(root, "ail_errors.py")
    vendor_src = os.path.join(root, "_scratch", "toolchain", "pylibs")
    cfg_src = os.path.join(install_dir(), "config")
    for name in names:
        entry = os.path.join(out_dir, f"_{name}_entry.py")
        with open(entry, "w", encoding="utf-8") as f:
            f.write("import sys\n")
            f.write("from ailc.__main__ import main\n")
            f.write("sys.exit(main())\n")
        args = [
            py, "-m", "PyInstaller",
            "--onedir", "--noconfirm", "--name", name,
            "--paths", root,
            "--distpath", os.path.join(out_dir, "dist"),
            "--workpath", os.path.join(out_dir, "work"),
            "--specpath", os.path.join(out_dir, "spec"),
            "--add-data", f"{ailrt_path}{os.pathsep}.",
            "--add-data", f"{ail_core_path}{os.pathsep}.",
            "--add-data", f"{ail_package_path}{os.pathsep}.",
            "--add-data", f"{ail_errors_path}{os.pathsep}.",
            entry,
        ]
        if os.path.isdir(vendor_src):
            args += ["--add-data", f"{vendor_src}{os.pathsep}vendor"]
        proc = subprocess.run(args, cwd=out_dir)
        if proc.returncode != 0:
            print(err("E170"), file=sys.stderr)
            return 1
        if os.path.isdir(cfg_src):
            shutil.copytree(cfg_src, os.path.join(out_dir, "dist", name, "config"),
                            dirs_exist_ok=True)
        print(os.path.join(out_dir, "dist", name, name + ".exe"))
    return 0
