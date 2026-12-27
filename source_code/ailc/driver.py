import hashlib
import os

from .frontend import compile_source, CompileError
from ail_errors import err
import ail_package
from .sema import analyze
from .codegen import Emitter


def resolve_import(rel):
    root = os.getcwd()
    candidates = [
        os.path.join(root, rel),
        os.path.join(root, "packages", rel),
        os.path.abspath(rel),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return os.path.abspath(path)
    return None


def module_name(path):
    digest = hashlib.sha1(os.path.abspath(path).encode("utf-8")).hexdigest()[:12]
    return "ailmod_" + digest


class Project:
    def __init__(self, cython=False):
        self.cython = cython
        self.names = {}     
        self.codes = {}    
        self.order = []
        self.root = os.getcwd()
        self.py_imports = []   # AIL import 指向的 .py 绝对路径（去重）
        self.ail_imports = []  # import 的 .ail 源文件绝对路径（不含入口）
        self.package_imports = []  # import 的包源文件绝对路径
        self.entry_path = None

    def compile_entry(self, path):
        self.entry_path = os.path.abspath(path)
        return self._compile(self.entry_path, apply_mode=True)

    def _compile(self, path, apply_mode):
        if path in self.names:
            return self.names[path]
        name = module_name(path)
        self.names[path] = name
        try:
            with open(path, encoding="utf-8") as f:
                source = f.read()
        except OSError as exc:
            raise CompileError(err("E150", path=path, exc=exc))

        program = compile_source(source)
        info = analyze(program)
        package_defaults = None
        if program.package:
            package_defaults = ail_package.load_package_defaults(
                os.path.dirname(path), program.package)

        import_map = {}
        for imp in info.imports:
            if getattr(imp, "package", None):
                try:
                    pkg_path = ail_package.find_package_path(imp.package)
                except Exception:
                    if info.has_try:
                        import_map[id(imp)] = {"kind": "ail_missing", "rel": imp.rel}
                        continue
                    raise CompileError(
                        err("E151", rel=repr(imp.rel), path=path))
                if pkg_path not in self.package_imports:
                    self.package_imports.append(pkg_path)
                sub = self._compile(pkg_path, apply_mode=False)
                import_map[id(imp)] = {"kind": "package", "module": sub,
                                       "package": imp.package}
                continue
            resolved = resolve_import(imp.rel)
            if resolved is None:
                if info.has_try:
                    import_map[id(imp)] = {"kind": "ail_missing", "rel": imp.rel}
                    continue
                raise CompileError(
                    err("E151", rel=repr(imp.rel), path=path))
            if resolved.endswith(".py"):
                import_map[id(imp)] = {"kind": "py", "rel": imp.rel}
                if resolved not in self.py_imports:
                    self.py_imports.append(resolved)
            else:
                if resolved not in self.ail_imports:
                    self.ail_imports.append(resolved)
                sub = self._compile(resolved, apply_mode=False)
                import_map[id(imp)] = {"kind": "ail", "module": sub}

        emitter = Emitter(info, cython=self.cython, apply_mode=apply_mode,
                          import_map=import_map, top_name=name,
                          package=program.package,
                          package_needs=program.package_needs,
                          package_defaults=package_defaults)
        self.codes[path] = emitter.generate(program)
        self.order.append(path)
        return name

    def write(self, out_dir, ext=None):
        os.makedirs(out_dir, exist_ok=True)
        if ext is None:
            ext = ".pyx" if self.cython else ".py"
        written = []
        for path in self.order:
            name = self.names[path]
            target = os.path.join(out_dir, name + ext)
            with open(target, "w", encoding="utf-8") as f:
                f.write(self.codes[path])
            written.append(target)
        return written

    @property
    def entry_name(self):
        if self.entry_path and self.entry_path in self.names:
            return self.names[self.entry_path]
        return self.names[self.order[0]] if self.order else None

    @property
    def module_names(self):
        return [self.names[p] for p in self.order]
