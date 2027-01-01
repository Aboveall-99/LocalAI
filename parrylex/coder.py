# Write a Python script to a file, run it and print the answer.

import ast
import subprocess
import sys
import tempfile
from pathlib import Path
CODE_DIR = Path.home() / "ParrylexWorkspace"
SAFE_IMPORTS = {"math", "cmath", "random", "itertools"}
UNSAFE_NAMES = {"open", "exec", "eval", "compile", "__import__", "getattr", "setattr",
                "delattr", "globals", "locals", "vars", "input", "breakpoint",
                "__builtins__"}


def is_harmless(code):
    """True only for plain calculation scripts that cannot touch files or programs."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return True                          # it cannot run; let Python report it
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name not in SAFE_IMPORTS for a in node.names):
                return False
        elif isinstance(node, ast.ImportFrom):
            if node.module not in SAFE_IMPORTS or any(
                    a.name.startswith("_") or a.name == "*" for a in node.names):
                return False
        elif isinstance(node, ast.Name) and node.id in UNSAFE_NAMES:
            return False
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return False
    return True


def localize_paths(code):
    """Turn 'Desktop\\...' style strings into full paths; scripts run elsewhere."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    lines = code.encode("utf-8").splitlines(keepends=True)
    found = [n for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and n.lineno == n.end_lineno
             and re.match(r"(?i)(desktop|documents|downloads)[\\/\t\n\r\f\v\a\b]", n.value)]
    for node in sorted(found, key=lambda n: (n.lineno, n.col_offset), reverse=True):
        line = lines[node.lineno - 1]
        literal = line[node.col_offset:node.end_col_offset].decode("utf-8")
        written = re.fullmatch(r"""[rR]?(['"])(.*)\1""", literal)
        if not written:
            continue
        full = str(resolve_path(written.group(2).replace("\\\\", "\\")))
        lines[node.lineno - 1] = (line[:node.col_offset] + repr(full).encode("utf-8")
                                  + line[node.end_col_offset:])
    return b"".join(lines).decode("utf-8")


def run_code(code):
    code = localize_paths(str(code))
    if not code.strip():
        return {"error": "The script is empty."}
    CODE_DIR.mkdir(exist_ok=True)
    script = CODE_DIR / f"script-{datetime.now():%Y%m%d-%H%M%S-%f}.py"
    script.write_text(code, encoding="utf-8")

    if not is_harmless(code):
        print(f"\n{code}\n")
        if input("  Run this script? [y/N]: ").strip().lower() not in ("y", "yes"):
            return DECLINED
    return execute_script(script)


def execute_script(script, show=True):
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", str(script)], cwd=CODE_DIR,
            capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
            encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"error": "Script stopped after 60 seconds."}

    if show:
        print(f"\n  Script: {script}")
        print(done.stdout[-4000:] + done.stderr[-2000:])
    result = {"exit_code": done.returncode, "script": str(script),
              "output": done.stdout[-2000:]}
    if done.returncode:
        result["error"] = done.stderr[-1500:]
    return result
