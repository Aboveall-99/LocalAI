# ============================================================
# STAGE 3: APPLICATION MANAGEMENT
# ============================================================

import json
import os
import re
import subprocess
import time

# Closing these could end your desktop or the agent's own window.
KEEP_OPEN = {"explorer", "windowsterminal", "powershell", "pwsh", "cmd",
             "conhost", "applicationframehost"}
APP_CACHE_SECONDS = 300
APP_CACHE = {"expires": 0.0, "apps": []}


def powershell_json(script):
    """Run a fixed script (never model text) and read its JSON output."""
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
         f"@({script}) | ConvertTo-Json -Compress"],
        capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.decode("utf-8", errors="replace")[:300])
    data = json.loads(done.stdout.decode("utf-8-sig", errors="replace") or "[]")
    return data if isinstance(data, list) else [data]


def installed_apps(refresh=False):
    """Cache Start-menu apps and shortcuts so repeated launches are quick."""
    if not refresh and time.monotonic() < APP_CACHE["expires"]:
        return [dict(app) for app in APP_CACHE["apps"]]

    apps = powershell_json("Get-StartApps | Select-Object Name, AppID")
    shortcut_script = r"""
        $roots = @(
            "$env:ProgramData\Microsoft\Windows\Start Menu\Programs",
            "$env:APPDATA\Microsoft\Windows\Start Menu\Programs"
        )
        $shell = New-Object -ComObject WScript.Shell
        Get-ChildItem -LiteralPath $roots -Filter '*.lnk' -File -Recurse `
            -ErrorAction SilentlyContinue | ForEach-Object {
                $link = $shell.CreateShortcut($_.FullName)
                if ($link.TargetPath) {
                    [pscustomobject]@{
                        Name = $_.BaseName
                        AppID = $_.FullName
                        Kind = 'shortcut'
                        TargetPath = $link.TargetPath
                    }
                }
            }
    """
    shortcuts = powershell_json(shortcut_script)
    catalog, seen = [], set()
    for app in apps:
        name = str(app.get("Name", "")).strip()
        app_id = str(app.get("AppID", "")).strip()
        key = squash(name)
        if name and app_id and key not in seen:
            catalog.append({"Name": name, "AppID": app_id, "Kind": "start"})
            seen.add(key)
    for app in shortcuts:
        name = str(app.get("Name", "")).strip()
        app_id = str(app.get("AppID", "")).strip()
        key = squash(name)
        if name and app_id and key not in seen:
            catalog.append({
                "Name": name,
                "AppID": app_id,
                "Kind": "shortcut",
                "TargetPath": str(app.get("TargetPath", "")),
            })
            seen.add(key)

    APP_CACHE["apps"] = catalog
    APP_CACHE["expires"] = time.monotonic() + APP_CACHE_SECONDS
    return [dict(app) for app in catalog]


def open_windows():
    return powershell_json(
        "Get-Process | Where-Object { $_.MainWindowTitle } | "
        "Select-Object Id, ProcessName, MainWindowTitle")


def list_apps(running_only=True, name="", refresh=False):
    wanted = str(name).lower()
    if str(running_only).lower() != "false":
        apps = [f"{w['ProcessName']}: {w['MainWindowTitle']}" for w in open_windows()]
    else:
        apps = sorted(a["Name"] for a in installed_apps(refresh=refresh))
    apps = [a for a in apps if wanted in a.lower()]
    return {"total": len(apps), "apps": apps[:150]}


def squash(text):
    """Ignore case, spaces and punctuation when matching app names."""
    return re.sub(r"[^a-z0-9+#]", "", str(text).lower())


def exact_app(name, apps):
    wanted = squash(name)
    found = [a for a in apps if wanted and squash(a["Name"]) == wanted]
    return found[0] if found else None


def launch_app_entry(app):
    if app.get("Kind") == "shortcut":
        os.startfile(app["AppID"])
    else:
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + app["AppID"]])
    return {"success": True, "launch_requested": app["Name"],
            "source": app.get("Kind", "start")}


def open_app(name):
    wanted = str(name).strip().lower()
    if not wanted:
        return {"error": "App name is empty."}
    if wanted in ("start", "start menu"):
        press_key(0x5B)                       # Windows key
        return {"success": True, "message": "Start menu key pressed."}
    if "\\" in wanted or "/" in wanted:
        return open_path(name)
    apps = installed_apps()
    exact = exact_app(wanted, apps)
    matches = [exact] if exact else [
        app for app in apps if wanted in app["Name"].lower()
    ]
    matches = list({squash(app["Name"]): app for app in matches}.values())
    if not matches:
        key = squash(name)
        for m in load_memory():
            if key and m["type"] == "path" and key in squash(m["key"]):
                saved = Path(m["value"])
                if saved.is_file():
                    return open_path(str(saved))
                for exe in saved.glob("*.exe"):
                    if squash(exe.stem) == key:
                        return open_path(str(exe))
        suggestions = difflib.get_close_matches(
            squash(name), [squash(app["Name"]) for app in apps], n=5, cutoff=0.55
        )
        labels = {squash(app["Name"]): app["Name"] for app in apps}
        result = {"error": f"No installed app exactly matches '{name}'."}
        if suggestions:
            result["suggestions"] = [labels[suggestion] for suggestion in suggestions]
        return result
    if len({a["Name"] for a in matches}) > 1:
        return {"error": "Several apps match. Ask the user which one.",
                "matches": [a["Name"] for a in matches[:10]]}
    return launch_app_entry(matches[0])


def close_app(name):
    wanted = str(name).strip().lower().removesuffix(".exe")
    if not wanted:
        return {"error": "App name is empty."}
    windows = [w for w in open_windows()
               if w["ProcessName"].lower() not in KEEP_OPEN and w["Id"] != os.getpid()]
    matches = ([w for w in windows if wanted in w["ProcessName"].lower()]
               or [w for w in windows if wanted in w["MainWindowTitle"].lower()])
    if not matches:
        return {"error": f"No closable window matches '{name}'."}

    listing = "\n  ".join(f"{w['ProcessName']}: {w['MainWindowTitle']}" for w in matches)
    print(f"\n  {listing}")
    if input("  Close these? [y/N]: ").strip().lower() not in ("y", "yes"):
        return DECLINED

    # A polite close: the app can still ask you to save your work.
    ids = ",".join(str(int(w["Id"])) for w in matches)
    sent = powershell_json(
        f"Get-Process -Id {ids} -ErrorAction SilentlyContinue | "
        "ForEach-Object { $_.CloseMainWindow() }")
    return {"success": any(sent), "close_requests_sent": sum(map(bool, sent)),
            "note": "An app may stay open if it is asking to save."}

