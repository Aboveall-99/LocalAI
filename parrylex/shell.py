# ============================================================
# STAGE 2: POWERSHELL AND CMD
# ============================================================

import ctypes
import json
import re
import subprocess

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def clip(data, encoding, limit=2500):
    """Decode output, keeping the start and the end (errors are often last)."""
    text = data.decode(encoding, errors="replace").strip()
    if len(text) <= limit:
        return text
    return text[:limit // 2] + "\n...[cut]...\n" + text[-limit // 2:]


def is_safe_command(command):
    """Return True if the command looks non-destructive."""
    cmd = command.strip()
    # Chaining, pipes, redirects and sub-commands can hide destructive actions.
    if re.search(r"[;|&<>`(){}\r\n]", cmd):
        return False
    if cmd.lower().startswith("ipconfig") and cmd.lower() not in ("ipconfig", "ipconfig /all"):
        return False
    for pat in SAFE_COMMAND_PATTERNS:
        if re.match(pat, cmd, re.IGNORECASE):
            return True
    return False


def run_command(command, shell="powershell", working_directory=""):
    global TRUSTED_MODE
    command = str(command).strip()
    shell = str(shell).lower()
    if not command:
        return {"error": "Command is empty."}
    if shell not in ("powershell", "cmd"):
        return {"error": "Shell must be powershell or cmd."}
    if shell == "cmd" and "\n" in command:
        return {"error": "cmd runs only the first line. To create a file, use a file "
                         "tool such as write_excel_workbook or create_text_file."}
    folder = resolve_path(working_directory) if working_directory else Path.home()
    if not folder.is_dir():
        return {"error": f"Not an existing folder: {folder}"}

    # Skip confirmation for safe commands when trusted mode is on
    skip_confirm = TRUSTED_MODE and not (WEB_TAINTED or IN_GOAL) and is_safe_command(command)

    if AUTONOMOUS and not (WEB_TAINTED or FILE_TAINTED):
        skip_confirm = not RISKY_COMMAND.search(command)

    if not skip_confirm:
        print(f"\n  {shell} command in {folder}:\n  {command}")
        if input("  Run it? [y/N]: ").strip().lower() not in ("y", "yes"):
            return DECLINED
    else:
        print(f"\n  [auto] {shell}: {command}")

    if shell == "powershell":
        arguments = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command]
        encoding = "utf-8"
    else:
        arguments = f'cmd.exe /d /s /c "{command}"'
        encoding = "oem" if os.name == "nt" else "utf-8"

    process = subprocess.Popen(
        arguments, cwd=folder, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        out, err = process.communicate(timeout=COMMAND_TIME_LIMIT)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        # End the whole process tree, not only the shell.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                       capture_output=True)
        process.kill()
        return {"error": "Command was stopped (time limit or Ctrl+C)."}

    result = {"exit_code": process.returncode, "output": clip(out, encoding)}
    if err:
        result["stderr"] = clip(err, encoding)
    if process.returncode != 0:
        result["error"] = f"Command exited with code {process.returncode}."
    else:
        print("\n" + (result["output"] or "(no output)"))
    return result

