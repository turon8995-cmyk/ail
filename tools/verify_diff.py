import argparse
import concurrent.futures
import difflib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES_DIR = os.path.join(ROOT, "ail_tests", "verify")
BUILD = os.path.join(ROOT, "build")
PY = sys.executable
TIMEOUT = 300


def norm(text):
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def run(cmd, workdir=ROOT):
    try:
        proc = subprocess.run(
            cmd, cwd=workdir, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT,
        )
        return {"rc": proc.returncode,
                "out": norm(proc.stdout),
                "err": (proc.stderr or "")[-4000:]}
    except subprocess.TimeoutExpired:
        return {"rc": "TIMEOUT", "out": "", "err": "timeout"}


def interp(path):
    return run([PY, "main.py", "src", path])


def backend(path, cython):
    stem = os.path.splitext(os.path.basename(path))[0]
    out_dir = os.path.join(BUILD, ("verify_cy_" if cython else "verify_py_") + stem)
    cmd = [PY, "-m", "ailc", "run"]
    if cython:
        cmd.append("--cython")
    cmd += [path, "--out", out_dir]
    return run(cmd)


def one_case(path, do_cython):
    stem = os.path.splitext(os.path.basename(path))[0]
    base = interp(path)
    again = interp(path)
    stable = (base["rc"], base["out"]) == (again["rc"], again["out"])
    res = {"stem": stem, "path": path, "interp": base, "stable": stable}
    py = backend(path, False)
    res["py"] = py
    res["py_ok"] = (py["rc"], py["out"]) == (base["rc"], base["out"])
    if do_cython:
        cy = backend(path, True)
        res["cy"] = cy
        res["cy_ok"] = (cy["rc"], cy["out"]) == (base["rc"], base["out"])
    return res


def show_diff(label, base, got):
    if base["rc"] != got["rc"]:
        print(f"    {label}: returncode {base['rc']!r} -> {got['rc']!r}")
    if base["out"] != got["out"]:
        diff = list(difflib.unified_diff(
            base["out"].split("\n"), got["out"].split("\n"),
            fromfile="interp", tofile=label, lineterm="", n=2))
        print("    " + "\n    ".join(diff[:40]))
        if len(diff) > 40:
            print(f"    ... ({len(diff) - 40} more diff lines)")
    if got["err"].strip():
        tail = [ln for ln in got["err"].strip().split("\n") if ln.strip()][-3:]
        print(f"    {label} stderr: " + " | ".join(tail))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", default="", help="文件名过滤子串")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--no-cython", action="store_true")
    args = ap.parse_args(argv)

    if not os.path.isdir(CASES_DIR):
        print(f"没有用例目录: {CASES_DIR}")
        return 1
    files = sorted(
        os.path.join(CASES_DIR, n) for n in os.listdir(CASES_DIR)
        if n.endswith(".ail") and args.k in n)
    if not files:
        print("没有匹配的用例")
        return 1

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futs = {pool.submit(one_case, f, not args.no_cython): f for f in files}
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda r: r["stem"])

    print(f"{'case':32} {'interp':>10} {'py':>8} {'cython':>8}  stable")
    print("-" * 78)
    for r in results:
        base = r["interp"]
        bdesc = f"{base['out'].count(chr(10)) + (1 if base['out'] else 0)}L/rc{base['rc']}"
        py = "PASS" if r["py_ok"] else "DIFF"
        cy = "-" if "cy_ok" not in r else ("PASS" if r["cy_ok"] else "DIFF")
        flag = "" if r["stable"] else "  NON-DETERMINISTIC!"
        print(f"{r['stem']:32} {bdesc:>10} {py:>8} {cy:>8}{flag}")

    diffs = []
    print()
    for r in results:
        bad = [n for n, k in (("py", "py_ok"), ("cython", "cy_ok"))
               if k in r and not r[k]]
        if not bad and r["stable"]:
            continue
        print(f"[DIFF] {r['stem']}  ({r['path']})")
        if not r["stable"]:
            print("    interp 两次运行结果不同（用例不可复现）")
        if "py" in bad:
            show_diff("py", r["interp"], r["py"])
        if "cython" in bad:
            show_diff("cython", r["interp"], r["cy"])
        print()
        diffs.append(r)

    n_py = sum(1 for r in results if r["py_ok"])
    n_cy = sum(1 for r in results if r.get("cy_ok"))
    n_cy_total = sum(1 for r in results if "cy_ok" in r)
    print("=" * 78)
    print(f"用例数: {len(results)}")
    print(f"解释器 vs py 后端     : {n_py}/{len(results)} PASS")
    if n_cy_total:
        print(f"解释器 vs cython 后端 : {n_cy}/{n_cy_total} PASS")
    if diffs:
        print(f"有差异的用例: {', '.join(r['stem'] for r in diffs)}")
    return 0 if not diffs else 1


if __name__ == "__main__":
    sys.exit(main())
