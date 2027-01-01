# ============================================================
# FOLDERS, SIZES AND RECYCLE BIN
# ============================================================

import os
import shutil

RUNS_CODE = {".exe", ".bat", ".cmd", ".ps1", ".msi", ".lnk", ".vbs", ".js",
             ".com", ".scr", ".reg", ".hta", ".jar", ".py"}


def open_path(path):
    """Open a folder or file the way double-clicking it would."""
    target = resolve_path(path)
    if not target.exists():
        return {"error": f"Path does not exist: {target}"}
    if target.is_file() and target.suffix.lower() in RUNS_CODE:
        if input(f"\n  Run this program or script?\n  {target}\n  [y/N]: ") \
                .strip().lower() not in ("y", "yes"):
            return DECLINED
    os.startfile(target)
    return {
        "success": True,
        "opened": str(target),
        "kind": "folder" if target.is_dir() else "file",
        "launch_requested": target.is_file() and target.suffix.lower() in RUNS_CODE,
    }


def folder_sizes(path):
    """Total size of each item in a folder, including everything inside."""
    root = resolve_path(path)
    if not root.is_dir():
        return {"error": f"Not an existing folder: {root}"}
    deadline = time.monotonic() + LARGEST_TIME_LIMIT
    sizes, complete = [], True
    progress = Progress("measuring folders")

    with os.scandir(root) as entries:
        children = list(entries)
    for child in children:
        total, stack = 0, []
        try:
            info = child.stat(follow_symlinks=False)
            if child.is_dir(follow_symlinks=False):
                if getattr(info, "st_reparse_tag", 0) != 0xA0000003:
                    stack = [child.path]
            else:
                total = info.st_size
        except OSError:
            complete = False
        while stack:
            if time.monotonic() > deadline:
                complete = False
                break
            try:
                with os.scandir(stack.pop()) as inner:
                    for entry in inner:
                        progress.tick()
                        info = entry.stat(follow_symlinks=False)
                        if entry.is_dir(follow_symlinks=False):
                            if getattr(info, "st_reparse_tag", 0) != 0xA0000003:
                                stack.append(entry.path)
                        else:
                            total += info.st_size
            except OSError:
                complete = False
        sizes.append((total, child.name))
    progress.done()

    sizes.sort(reverse=True)
    return {"folder": str(root), "complete": complete,
            "total_GB": round(sum(n for n, _ in sizes) / 1024 ** 3, 2),
            "items": [{"name": name, "size_MB": round(n / 1024 ** 2, 1)}
                      for n, name in sizes[:30]]}


def empty_recycle_bin():
    """Permanently delete everything in the Recycle Bin."""
    if input("\n  Permanently delete EVERYTHING in the Recycle Bin? [y/N]: ") \
            .strip().lower() not in ("y", "yes"):
        return DECLINED
    left = powershell_json(
        "Clear-RecycleBin -Force -ErrorAction SilentlyContinue; "
        "(New-Object -ComObject Shell.Application).NameSpace(10).Items().Count")
    if left and left[-1] == 0:
        return {"success": True, "message": "The Recycle Bin is empty."}
    return {"error": "Some items may still be in the Recycle Bin."}


