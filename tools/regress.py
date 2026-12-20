#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import json
import os
import shlex
import subprocess
import sys
from difflib import unified_diff
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / "ail_tests" / "regression"
DEFAULT_TIMEOUT = 30.0


# ---------------------------------------------------------------- 路径/用例

def rel_case(path):
    """用例相对项目根的路径，统一用 / 分隔。"""
    return Path(os.path.relpath(str(path), str(ROOT))).as_posix()


def stdin_path(case):
    return case.with_suffix(".stdin")


def expected_path(case):
    return case.with_suffix(".expected.json")


def iter_cases(name_filter=None):
    if not CASES_DIR.is_dir():
        raise SystemExit(f"找不到用例目录: {CASES_DIR}")
    cases = sorted(CASES_DIR.glob("*.ail"))
    if name_filter:
        cases = [c for c in cases if name_filter in rel_case(c)]
    return cases


# ---------------------------------------------------------------- 运行

def normalize(text):
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    if text is None:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def child_env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_case(argv, case, timeout=DEFAULT_TIMEOUT):
    stdin_file = stdin_path(case)
    handle = subprocess.DEVNULL
    try:
        if stdin_file.is_file():
            handle = open(stdin_file, "rb")
        try:
            proc = subprocess.run(
                argv,
                cwd=str(ROOT),
                stdin=handle,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                env=child_env(),
            )
        except subprocess.TimeoutExpired as exc:
            return normalize(exc.stdout), -1
        return normalize(proc.stdout), proc.returncode
    finally:
        if hasattr(handle, "close"):
            handle.close()


def interpreter_argv(case):
    return [sys.executable, "main.py", "src", str(case.resolve())]


# ---------------------------------------------------------------- 模板

def parse_template(template):
    if os.name == "nt":
        parts = shlex.split(template, posix=False)
        out = []
        for part in parts:
            if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
                part = part[1:-1]
            out.append(part)
        return out
    return shlex.split(template)


def build_argv(template_parts, case):
    subs = {"{file}": str(case.resolve()), "{case}": rel_case(case)}
    argv = []
    for part in template_parts:
        for key, value in subs.items():
            part = part.replace(key, value)
        argv.append(part)
    return argv


# ---------------------------------------------------------------- record

def write_expected(case, stdout, returncode):
    data = {
        "case": rel_case(case),
        "stdout": stdout,
        "returncode": returncode,
    }
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    expected_path(case).write_text(text, encoding="utf-8", newline="\n")


def load_expected(case):
    path = expected_path(case)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"__broken__": str(exc)}


def cmd_record(cases, timeout):
    print(f"录基线：{len(cases)} 个用例，cwd={ROOT}")
    unstable = []
    for case in cases:
        argv = interpreter_argv(case)
        stdout, rc = run_case(argv, case, timeout)
        stdout2, rc2 = run_case(argv, case, timeout)
        if (stdout, rc) != (stdout2, rc2):
            unstable.append(rel_case(case))
            print(f"  WARN 非确定性: {rel_case(case)}")
        write_expected(case, stdout, rc)
        lines = stdout.count("\n") + 1 if stdout else 0
        extra = "  [stdin]" if stdin_path(case).is_file() else ""
        print(f"  recorded {rel_case(case)}  rc={rc}  lines={lines}{extra}")
    print(f"记录 {len(cases)} 个用例" + (f"，其中 {len(unstable)} 个非确定" if unstable else "，全部两次一致"))
    return 0


# ---------------------------------------------------------------- 对拍

def print_diff(expected, actual, exp_rc, act_rc):
    if exp_rc != act_rc:
        print(f"  returncode: expected {exp_rc}, actual {act_rc}")
    if expected == actual:
        return
    diff = list(
        unified_diff(
            expected.split("\n"),
            actual.split("\n"),
            fromfile="expected",
            tofile="actual",
            lineterm="",
            n=1,
        )
    )
    limit = 24
    for line in diff[:limit]:
        print(f"  {line}")
    if len(diff) > limit:
        print(f"  ... 省略 {len(diff) - limit} 行")


def cmd_compare(cases, template, timeout):
    parts = parse_template(template)
    if not parts:
        print("--cmd 模板为空", file=sys.stderr)
        return 2
    print(f"对拍：{len(cases)} 个用例，命令={' '.join(parts)}，cwd={ROOT}")
    passed = failed = 0
    failed_names = []
    for case in cases:
        argv = build_argv(parts, case)
        expected = load_expected(case)
        name = rel_case(case)
        if expected is None:
            print(f"FAIL {name}  (缺少基线，先跑 --record)")
            failed += 1
            failed_names.append(name)
            continue
        if "__broken__" in expected:
            print(f"FAIL {name}  (基线文件损坏: {expected['__broken__']})")
            failed += 1
            failed_names.append(name)
            continue
        exp_stdout = expected.get("stdout", "")
        exp_rc = expected.get("returncode")
        actual, rc = run_case(argv, case, timeout)
        if actual == exp_stdout and rc == exp_rc:
            print(f"PASS {name}")
            passed += 1
        else:
            print(f"FAIL {name}")
            print_diff(exp_stdout, actual, exp_rc, rc)
            failed += 1
            failed_names.append(name)
    print(f"{passed} passed, {failed} failed")
    if failed_names:
        print("失败用例: " + ", ".join(failed_names))
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------- main

def cmd_list(cases):
    for case in cases:
        print(rel_case(case))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="AIL 行为冻结回归测试跑批工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            '  python tools/regress.py --record\n'
            '  python tools/regress.py --cmd "python main.py src {file}"\n'
            '  python tools/regress.py --list\n'
            '  python tools/regress.py --cmd "python main.py src {file}" --filter arith'
        ),
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--record", action="store_true", help="重新记录基线 .expected.json")
    group.add_argument("--cmd", metavar="TEMPLATE", help="用命令模板运行每个用例并对拍，例如 \"python main.py src {file}\"")
    group.add_argument("--list", action="store_true", help="列出所有用例")
    parser.add_argument("--filter", metavar="SUBSTR", default=None, help="只跑路径含该子串的用例")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, metavar="SEC", help=f"每例超时秒数（默认 {DEFAULT_TIMEOUT:g}）")
    args = parser.parse_args(argv)

    cases = iter_cases(args.filter)
    if not cases:
        print("没有匹配的用例", file=sys.stderr)
        return 1

    if args.record:
        return cmd_record(cases, args.timeout)
    if args.cmd:
        return cmd_compare(cases, args.cmd, args.timeout)
    return cmd_list(cases)


if __name__ == "__main__":
    sys.exit(main())
