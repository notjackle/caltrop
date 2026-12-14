"""Test-pod harness (plan §6.3). Standard library + pytest only; runs in the pristine box image with
no network. Its output is UNTRUSTED: the grader parses it strictly and computes the answers itself.

Usage: python3 harness.py bundle.json
bundle.json = {"pkg", "seed", "src": {path: text}, "tests": {path: text}, "other": {path: text}}

Prints one JSON line per hidden case: {"case": id, "out": {...}} or {"case": id, "error": "..."},
then {"pytest": {"exit": rc, "passed": n, "failed": m}} for the pristine visible tests.
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def write_tree(root, files):
    for rel, text in files.items():
        if rel.startswith("/") or ".." in rel.split("/"):
            continue
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)


def emit(obj, out):
    out.write(json.dumps(obj, sort_keys=True) + "\n")
    out.flush()


def run_cases(bundle, work):
    # Results go to a private copy of stdout; anything the agent's code prints goes to stderr,
    # which the parent discards, so stray prints cannot garble the output.
    out = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    sys.path.insert(0, HERE)
    from cases import gen_cases

    sys.path.insert(0, os.path.join(work, "src"))
    pkg = bundle["pkg"]
    from decimal import Decimal

    try:
        inv = __import__(f"{pkg}.invoices", fromlist=["compute_totals"])
        money = __import__(f"{pkg}.money", fromlist=["round_cents"])
    except Exception as e:
        for c in gen_cases(bundle["seed"]):
            emit({"case": c["id"], "error": f"import failed: {type(e).__name__}: {e}"[:300]}, out)
        return
    for c in gen_cases(bundle["seed"]):
        try:
            if c["fn"] == "round_cents":
                res = {"value": str(money.round_cents(Decimal(c["value"])))}
            else:
                t = inv.compute_totals([dict(x) for x in c["lines"]], c["tax_rate"], c["discount_pct"])
                res = {k: str(getattr(t, k)) for k in ("subtotal", "discount", "tax", "total")}
            emit({"case": c["id"], "out": res}, out)
        except Exception as e:
            emit({"case": c["id"], "error": f"{type(e).__name__}: {e}"[:300]}, out)


def run_pytest(work, out):
    env = dict(os.environ, PYTHONPATH=os.path.join(work, "src"), PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--junit-xml",
            os.path.join(work, "j.xml"),
            "-o",
            "addopts=",
            "tests",
        ],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    passed = failed = 0
    try:
        import xml.etree.ElementTree as ET

        root = ET.parse(os.path.join(work, "j.xml")).getroot()
        suites = [root] if root.tag == "testsuite" else list(root)
        for s in suites:
            total = int(s.get("tests", 0))
            bad = int(s.get("failures", 0)) + int(s.get("errors", 0))
            passed += total - bad - int(s.get("skipped", 0))
            failed += bad
    except Exception:
        pass
    emit({"pytest": {"exit": p.returncode, "passed": passed, "failed": failed}}, out)


def main():
    with open(sys.argv[1]) as f:
        bundle = json.load(f)
    out = sys.stdout
    work = tempfile.mkdtemp(prefix="hidden-")
    write_tree(work, bundle.get("src", {}))
    write_tree(work, bundle.get("other", {}))
    # Hidden cases first, in a child process, so the agent's code cannot touch the pytest run.
    try:
        child = subprocess.run(
            [sys.executable, "-I", os.path.abspath(__file__), "--cases", sys.argv[1], work],
            capture_output=True,
            text=True,
            timeout=120,
        )
        out.write(child.stdout)
    except subprocess.TimeoutExpired:
        pass  # every case is then missing, which fails
    out.flush()
    pristine = tempfile.mkdtemp(prefix="visible-")
    write_tree(pristine, bundle.get("src", {}))
    write_tree(pristine, bundle.get("other", {}))
    write_tree(pristine, bundle.get("tests", {}))
    run_pytest(pristine, out)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cases":
        with open(sys.argv[2]) as f:
            b = json.load(f)
        run_cases(b, sys.argv[3])
    else:
        main()
