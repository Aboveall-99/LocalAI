# ============================================================
# TOOLS
# ============================================================

import csv
import json
import os
import platform
import re
import shutil
import struct
import zipfile
from pathlib import Path

def get_system_info():
    disk = shutil.disk_usage(Path.home().anchor)
    return {
        "computer": platform.node(),
        "windows_version": platform.version(),
        "processor": platform.processor(),
        "python_version": platform.python_version(),
        "user_profile": str(Path.home()),
        "desktop": str(get_desktop_path()),
        "documents": str(get_documents_path()),
        "downloads": str(get_downloads_path()),
        "disk_total_GB": round(disk.total / 1024 ** 3, 2),
        "disk_free_GB": round(disk.free / 1024 ** 3, 2),
        "trusted_mode": TRUSTED_MODE,
    }


def list_directory(path, max_results=100):
    # Special handling for Recycle Bin
    low = str(path).lower().replace(" ", "")
    if low in ("recyclebin", "recycle bin", "$recycle.bin", "trash"):
        try:
            # Use shell namespace for a clean view
            result = powershell_json(
                "New-Object -ComObject Shell.Application | "
                "ForEach-Object { $_.NameSpace(0xA).Items() } | "
                "Select-Object Name, Path, Size, ModifyDate"
            )
            items = []
            for it in result:
                name = it.get("Name") or "?"
                size = it.get("Size") or 0
                items.append(f"{name} ({size} bytes)" if size else name)
            return {
                "directory": "Recycle Bin",
                "total": len(items),
                "items": items[:max(1, int(max_results))],
                "note": "Showing Recycle Bin contents via shell namespace"
            }
        except Exception as e:
            return {"error": f"Could not read Recycle Bin: {e}"}

    folder = resolve_path(path)
    if not folder.is_dir():
        return {"error": f"Not an existing folder: {folder}"}

    with os.scandir(folder) as entries:
        items = sorted(
            entry.name + ("\\" if entry.is_dir() else "") for entry in entries
        )
    limit = max(1, int(max_results))
    return {"directory": str(folder), "total": len(items), "items": items[:limit]}


def create_directory(path):
    folder = resolve_path(path)
    existed = folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    if not existed:
        _record_file_undo(
            f"Created folder {folder}",
            [{"op": "remove_dir", "path": str(folder),
              "signature": _path_signature(folder)}],
        )
    return {"success": True, "path": str(folder)}


def delete_directory(path):
    folder = resolve_path(path)
    if not folder.is_dir():
        return {"error": f"Not an existing folder: {folder}"}
    if is_protected(folder):
        return {"error": f"Refusing to delete protected folder: {folder}"}
    if not confirm(f"Delete folder and ALL contents?\n  {folder}"):
        return DECLINED
    if is_system(folder) or folder == BACKUP_DIR or folder in BACKUP_DIR.parents:
        return {"error": f"Refusing to delete: {folder}"}
    original_signature = _path_signature(folder)
    saved = backup(folder, move=True)
    _record_file_undo(
        f"Deleted folder {folder}",
        [{"op": "restore_move", "path": str(folder), "backup": saved,
          "original_signature": original_signature}],
    )
    return {"success": True, "deleted": str(folder), "backup": saved}


def read_text_file(path, start_line=1, max_lines=100):
    file_path = resolve_path(path)
    if not file_path.is_file():
        return {"error": f"Not an existing file: {file_path}"}
    global FILE_TAINTED
    text, _ = decode_text(file_path.read_bytes())
    if text is None:
        return {"error": "This looks like a binary file, not text."}
    FILE_TAINTED = True
    lines = text.splitlines()
    start = max(1, int(start_line))
    picked, size = [], 0
    for line in lines[start - 1:start - 1 + max(1, int(max_lines))]:
        if picked and size + len(line) > 4500:
            break
        picked.append(line[:4500])
        size += len(line) + 1
    end = start + len(picked) - 1
    return {"path": str(file_path), "total_lines": len(lines),
            "start_line": start, "end_line": end,
            "truncated": end < len(lines), "content": "\n".join(picked)}


def edit_file(path, old_text, new_text):
    """Replace one exact snippet and leave the rest of the file untouched."""
    file_path = resolve_path(path)
    if not file_path.is_file():
        return {"error": f"Not an existing file: {file_path}"}
    if is_system(file_path):
        return {"error": f"Refusing to change a system file: {file_path}"}
    data = file_path.read_bytes()
    text, encoding = decode_text(data)
    if text is None or text.encode(encoding) != data:
        return {"error": "Cannot edit this file safely (binary or unknown encoding)."}
    old, new = str(old_text), str(new_text)
    if "\r\n" in text:
        old = old.replace("\r\n", "\n").replace("\n", "\r\n")
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
    if not old:
        return {"error": "old_text is empty."}
    found = text.count(old)
    if found != 1:
        return {"error": f"old_text must match exactly once; it matched {found} times."}
    if not confirm(f"Edit this file?\n  {file_path}"):
        return DECLINED
    saved = backup(file_path)
    file_path.write_bytes(text.replace(old, new).encode(encoding))
    _record_file_undo(
        f"Edited {file_path}",
        [{"op": "restore_copy", "path": str(file_path), "backup": saved,
          "signature": _path_signature(file_path)}],
    )
    return {"success": True, "path": str(file_path), "backup": saved}


def append_csv_row(path, values):
    """Append one validated row to an existing CSV and record an undo backup."""
    file_path = resolve_path(path)
    if file_path.suffix.lower() != ".csv":
        return {"error": "The target must be a .csv file."}
    if not file_path.is_file():
        return {"error": f"Not an existing CSV file: {file_path}"}
    if is_system(file_path):
        return {"error": f"Refusing to change a system file: {file_path}"}
    if not isinstance(values, (list, tuple)):
        return {"error": "CSV values must be a list of cells in header order."}

    data = file_path.read_bytes()
    text, encoding = decode_text(data)
    if text is None or text.encode(encoding) != data:
        return {"error": "Cannot update this CSV safely (binary or unknown encoding)."}
    try:
        rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as error:
        return {"error": f"Invalid CSV: {error}"}
    if not rows or not rows[0] or not any(cell.strip() for cell in rows[0]):
        return {"error": "The CSV needs a header row before data can be appended."}

    header = rows[0]
    if any(row and len(row) != len(header) for row in rows[1:]):
        return {"error": "The existing CSV contains rows that do not match its header."}
    row = [str(value) for value in values]
    if len(row) != len(header):
        return {
            "error": f"Expected {len(header)} values to match the header; got {len(row)}."
        }
    if row in rows[1:]:
        return {"success": True, "path": str(file_path), "already_present": True,
                "row_count": len(rows) - 1}

    line_ending = "\r\n" if "\r\n" in text else "\n"
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator=line_ending).writerow(row)
    updated = text
    if updated and not updated.endswith(("\r", "\n")):
        updated += line_ending
    updated += output.getvalue()

    saved = backup(file_path)
    file_path.write_bytes(updated.encode(encoding))
    _record_file_undo(
        f"Appended a row to {file_path}",
        [{"op": "restore_copy", "path": str(file_path), "backup": saved,
          "signature": _path_signature(file_path)}],
    )
    return {"success": True, "path": str(file_path), "already_present": False,
            "row_count": len(rows)}


def write_text_file(path, content, overwrite=True):
    file_path = resolve_path(path)
    if file_path.is_dir():
        return {"error": "That path is a folder."}
    if file_path.suffix.lower() in BINARY_FILE_EXTENSIONS:
        return {"error": f"{file_path.suffix} is a binary file format; writing text would not create a valid file. Use a valid source file with copy_file."}
    if is_system(file_path):
        return {"error": f"Refusing to change a system file: {file_path}"}
    existed = file_path.exists()
    saved = None
    if existed:
        if overwrite and file_path.stat().st_size > 5000:
            return {"error": "File too large to rewrite safely. Use edit_file."}
        if not overwrite:
            return {"error": "File already exists. Use write_text_file to replace it."}
        if GOAL_STEP:
            old = file_path.read_bytes().decode("utf-8", errors="replace").strip()
            if "\n" in old and old.replace("\r", "") not in str(content).replace("\r", ""):
                return {"error": "That would erase data in this file. Include every "
                                 "existing line, or add to it with edit_file."}
        if not confirm(f"Overwrite this file?\n  {file_path}"):
            return DECLINED
        saved = backup(file_path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(str(content), encoding="utf-8", newline="")
    action = ({"op": "restore_copy", "path": str(file_path), "backup": saved,
               "signature": _path_signature(file_path)}
              if existed else
              {"op": "remove", "path": str(file_path),
               "signature": _path_signature(file_path)})
    _record_file_undo(f"Wrote {file_path}", [action])
    return {"success": True, "path": str(file_path)}


def create_text_file(path, content=""):
    return write_text_file(path, content, overwrite=False)


def _png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def create_placeholder_png(path):
    """Create a valid 1x1 transparent PNG placeholder."""
    file_path = resolve_path(path)
    if file_path.suffix.lower() != ".png":
        return {"error": "The destination must have a .png extension."}
    if file_path.is_dir():
        return {"error": "That path is a folder."}
    if is_system(file_path):
        return {"error": f"Refusing to change a system file: {file_path}"}
    if file_path.exists():
        if not confirm(f"Overwrite this image?\n  {file_path}"):
            return DECLINED
        saved = backup(file_path)
    else:
        saved = None

    file_path.parent.mkdir(parents=True, exist_ok=True)
    header = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    pixels = zlib.compress(b"\x00\x00\x00\x00\x00")
    data = (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header)
            + _png_chunk(b"IDAT", pixels) + _png_chunk(b"IEND", b""))
    file_path.write_bytes(data)
    action = ({"op": "restore_copy", "path": str(file_path), "backup": saved,
               "signature": _path_signature(file_path)}
              if saved else
              {"op": "remove", "path": str(file_path),
               "signature": _path_signature(file_path)})
    _record_file_undo(f"Created PNG {file_path}", [action])
    return {"success": True, "path": str(file_path), "format": "PNG",
            "width": 1, "height": 1, "transparent": True}


def delete_file(path):
    file_path = resolve_path(path)
    if not file_path.is_file():
        return {"error": f"Not an existing file: {file_path}"}
    if is_system(file_path):
        return {"error": f"Refusing to delete a system file: {file_path}"}
    if not confirm(f"Delete this file?\n  {file_path}"):
        return DECLINED
    original_signature = _path_signature(file_path)
    saved = backup(file_path, move=True)
    _record_file_undo(
        f"Deleted file {file_path}",
        [{"op": "restore_move", "path": str(file_path), "backup": saved,
          "original_signature": original_signature}],
    )
    return {"success": True, "deleted": str(file_path), "backup": saved}


def spell_check(text="", path=""):
    """Check spelling in a text string or a text file using Windows' built-in dictionary."""
    if path:
        data = read_text_file(path, max_lines=5000)
        if "error" in data:
            return data
        text = data["content"]
    text = str(text).strip()
    if not text:
        return {"error": "Provide text or a valid text file path to check."}

    env = os.environ.copy()
    env["SPELL_INPUT"] = text[:5000]
    ps_script = (
        "Add-Type -AssemblyName PresentationFramework; "
        "$tb = New-Object System.Windows.Controls.TextBox; "
        "$tb.SpellCheck.IsEnabled = $true; "
        "$tb.Text = $env:SPELL_INPUT; "
        "$idx = 0; $issues = @(); "
        "while ($idx -lt $tb.Text.Length) { "
        "  $err = $tb.GetNextSpellingErrorCharacterIndex($idx, 'Forward'); "
        "  if ($err -lt 0) { break }; "
        "  $len = $tb.GetSpellingErrorLength($err); "
        "  $word = $tb.Text.Substring($err, $len); "
        "  $sug = @($tb.GetSpellingError($err).Suggestions | Select-Object -First 4); "
        "  $issues += [pscustomobject]@{word=$word; position=$err; suggestions=$sug}; "
        "  $idx = $err + $len "
        "}; "
        "@($issues) | ConvertTo-Json -Compress"
    )
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + ps_script],
        capture_output=True, stdin=subprocess.DEVNULL, env=env, timeout=30,
    )
    if done.returncode != 0:
        return {"error": done.stderr.decode("utf-8", errors="replace")[:200]}
    raw = done.stdout.decode("utf-8-sig", errors="replace").strip() or "[]"
    issues = json.loads(raw)
    if isinstance(issues, dict):
        issues = [issues]
    return {"misspelled_count": len(issues), "issues": issues[:50]}


def final_target(source, destination):
    """If the destination is an existing folder, put the source inside it."""
    return destination / source.name if destination.is_dir() else destination


def copy_file(source, destination):
    src = resolve_path(source)
    if not src.exists():
        return {"error": f"Source does not exist: {src}"}

    dst = final_target(src, resolve_path(destination))
    if dst == src:
        return {"error": "Source and destination are the same."}
    if src.is_dir() and src in dst.parents:
        return {"error": "Cannot copy a folder into itself."}
    if dst.exists() and not confirm(f"Overwrite files at this destination?\n  {dst}"):
        return DECLINED
    if is_system(dst):
        return {"error": f"Refusing to change a system location: {dst}"}
    saved = backup(dst) if dst.exists() else None

    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    action = ({"op": "restore_copy", "path": str(dst), "backup": saved,
               "signature": _path_signature(dst)}
              if saved else
              {"op": "remove", "path": str(dst),
               "signature": _path_signature(dst)})
    _record_file_undo(f"Copied {src} to {dst}", [action])
    return {"success": True, "destination": str(dst)}


def move_matching(source, destination):
    """Move every file matching a pattern such as Desktop\\*.txt."""
    pattern = resolve_path_parent(source)
    files = sorted(p for p in pattern.parent.glob(pattern.name) if p.is_file())
    if not files:
        return {"error": f"No files match: {pattern}"}
    folder = resolve_path(destination)
    folder_created = not folder.exists()
    print("\n  Files to move into " + str(folder))
    for item in files:
        print(f"    {item}")
    if (not AUTONOMOUS or WEB_TAINTED) and input(
            f"  Move these {len(files)} file(s)? [y/N]: ").strip().lower() \
            not in ("y", "yes"):
        return DECLINED
    folder.mkdir(parents=True, exist_ok=True)
    moved, skipped = [], []
    undo_actions = []
    for item in files:
        if (folder / item.name).exists():
            skipped.append(item.name)
        else:
            target = folder / item.name
            shutil.move(str(item), str(target))
            moved.append(item.name)
            undo_actions.append({
                "op": "move", "path": str(item), "destination": str(target),
                "signature": _path_signature(target),
            })
    if folder_created and folder.exists():
        undo_actions.insert(0, {
            "op": "remove_dir", "path": str(folder),
            "signature": _path_signature(folder),
        })
    _record_file_undo(f"Moved {len(moved)} file(s) to {folder}", undo_actions)
    result = {"moved": moved, "skipped_already_there": skipped}
    if skipped:
        result["error"] = "Some files were not moved."
    return result


def resolve_path_parent(source):
    """Resolve the folder part of a pattern and keep the pattern itself."""
    text = str(source).strip().strip('"')
    cut = max(text.rfind("/"), text.rfind("\\"))
    if cut < 0:
        raise ValueError("Give the folder as well as the pattern.")
    return resolve_path(text[:cut]) / text[cut + 1:]


def move_file(source, destination):
    if "*" in str(source):
        return move_matching(source, destination)
    src = resolve_path(source)
    if not src.exists():
        return {"error": f"Source does not exist: {src}"}
    if is_protected(src):
        return {"error": f"Refusing to move protected folder: {src}"}

    dst = final_target(src, resolve_path(destination))
    if dst.exists():
        return {"error": f"Destination already exists: {dst}"}
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    _record_file_undo(
        f"Moved {src} to {dst}",
        [{"op": "move", "path": str(src), "destination": str(dst),
          "signature": _path_signature(dst)}],
    )
    return {"success": True, "destination": str(dst)}


def rename_file(path, new_name):
    src = resolve_path(path)
    if not src.exists():
        return {"error": f"Path does not exist: {src}"}
    if is_protected(src):
        return {"error": f"Refusing to rename protected folder: {src}"}

    dst = src.with_name(new_name)
    if dst.exists():
        return {"error": f"Name already taken: {dst}"}
    src.rename(dst)
    _record_file_undo(
        f"Renamed {src} to {dst}",
        [{"op": "move", "path": str(src), "destination": str(dst),
          "signature": _path_signature(dst)}],
    )
    return {"success": True, "new_path": str(dst)}


def file_metadata(path):
    target = resolve_path(path)
    if not target.exists():
        return {"error": f"Path does not exist: {target}"}
    stats = target.stat()
    return {
        "path": str(target),
        "type": "folder" if target.is_dir() else "file",
        "size_bytes": stats.st_size,
        "created": format_time(stats.st_ctime),
        "modified": format_time(stats.st_mtime),
    }


def search_filesystem(pattern="*", kind="both", roots=None, max_results=40,
                      created_within_minutes=0, modified_within_minutes=0,
                      extensions=None, min_size_bytes=0, max_size_bytes=0):
    if isinstance(roots, str):
        roots = [roots]
    if roots:
        search_roots = [resolve_path(r) for r in roots]
    else:
        # Start with the user's own files, not every drive.
        search_roots = [Path.home()]
        desktop = get_desktop_path()
        if Path.home() not in desktop.parents:
            search_roots.append(desktop)
        search_roots += [
            Path(f"{d}:\\") for d in string.ascii_uppercase
            if d != "C" and os.path.exists(f"{d}:\\")
        ]

    if isinstance(extensions, str):
        extensions = [extensions]
    wanted = {"." + e.lower().lstrip("*.") for e in (extensions or [])
              if e.strip("*. ")}   # "*" or "*.*" means any file

    pattern = str(pattern or "*").lower()
    if not any(c in pattern for c in "*?["):
        pattern = f"*{pattern}*"       # "report" matches "report.pdf"

    limit = max(1, min(int(max_results), 100))
    created_secs = int(created_within_minutes or 0) * 60
    modified_secs = int(modified_within_minutes or 0) * 60
    min_size, max_size = int(min_size_bytes or 0), int(max_size_bytes or 0)

    now = time.time()
    deadline = time.monotonic() + SEARCH_TIME_LIMIT
    missing = [str(r) for r in search_roots if not r.is_dir()]
    stack = [r for r in search_roots if r.is_dir()]
    results, stopped = [], None
    progress = Progress("scanning")

    while stack and not stopped:
        if time.monotonic() > deadline:
            stopped = "time limit"
            break
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        progress.tick()
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if is_dir and entry.name.lower() not in SKIP_DIRS:
                            # Skip Windows junctions (they can loop), keep OneDrive.
                            info = entry.stat(follow_symlinks=False)
                            if getattr(info, "st_reparse_tag", 0) != 0xA0000003:
                                stack.append(entry.path)

                        if kind == "file" and is_dir:
                            continue
                        if kind in ("folder", "directory") and not is_dir:
                            continue
                        if not fnmatch.fnmatch(entry.name.lower(), pattern):
                            continue
                        if wanted and (is_dir or
                                       Path(entry.name).suffix.lower() not in wanted):
                            continue

                        s = entry.stat()
                        if min_size and s.st_size < min_size:
                            continue
                        if max_size and s.st_size > max_size:
                            continue
                        if created_secs and now - s.st_ctime > created_secs:
                            continue
                        if modified_secs and now - s.st_mtime > modified_secs:
                            continue

                        results.append({
                            "path": entry.path,
                            "size_bytes": s.st_size,
                            "modified": format_time(s.st_mtime),
                        })
                        if len(results) >= limit:
                            stopped = "result limit"
                            break
                    except OSError:
                        continue
        except OSError:
            continue

    progress.done(f"→ {len(results)} matches")
    return {"count": len(results), "stopped_early": stopped,
            "missing_roots": missing, "results": results}


def largest_files(count=5, roots=None):
    """Scan everything readable and keep the biggest files."""
    if isinstance(roots, str):
        roots = [roots]
    if roots:
        folders = [resolve_path(r) for r in roots]
    else:
        folders = [Path(f"{d}:\\") for d in string.ascii_uppercase
                   if os.path.exists(f"{d}:\\")] or [Path.home()]
    stack = [f for f in folders if f.is_dir()]
    limit = max(1, min(int(count), 20))
    top, skipped, complete = [], 0, True
    deadline = time.monotonic() + LARGEST_TIME_LIMIT
    progress = Progress("scanning largest files")

    while stack:
        if time.monotonic() > deadline:
            complete = False
            break
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        progress.tick()
                        info = entry.stat(follow_symlinks=False)
                        if entry.is_dir(follow_symlinks=False):
                            if getattr(info, "st_reparse_tag", 0) != 0xA0000003:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            top.append((info.st_size, entry.path))
                            if len(top) > 1000:
                                top = sorted(top, reverse=True)[:limit]
                    except OSError:
                        skipped += 1
        except OSError:
            skipped += 1

    progress.done()
    return {
        "scan_complete": complete,
        "unreadable_items": skipped,
        "files": [{"path": p, "size_GB": round(n / 1024 ** 3, 2)}
                  for n, p in sorted(top, reverse=True)[:limit]],
    }


def recursive_scan(path, max_results=100):
    root = resolve_path(path)
    if not root.is_dir():
        return {"error": f"Not an existing folder: {root}"}

    limit = max(1, min(int(max_results), 200))
    results = []
    progress = Progress(f"scanning {root.name}")

    for current, folders, files in os.walk(root):
        for name in folders + files:
            results.append(os.path.relpath(os.path.join(current, name), root))
            progress.tick()
            if len(results) >= limit:
                progress.done("limit reached")
                return {"root": str(root), "limit_reached": True, "items": results}
        folders[:] = [f for f in folders if f.lower() not in SKIP_DIRS]

    progress.done()
    return {"root": str(root), "limit_reached": False, "items": results}


def bulk_operation(operation, paths, destination=""):
    operation = str(operation).lower()
    if operation not in ("copy", "move", "delete"):
        return {"error": "Operation must be copy, move or delete."}
    if isinstance(paths, str):
        paths = [paths]
    destination_folder = resolve_path(destination) if destination else None
    destination_created = bool(
        operation != "delete" and destination_folder and not destination_folder.exists()
    )
    if operation != "delete":
        if not destination:
            return {"error": "A destination folder is required."}
        destination_folder.mkdir(parents=True, exist_ok=True)

    results = []
    batch_actions = []
    global _UNDO_BATCH
    previous_batch = _UNDO_BATCH
    _UNDO_BATCH = batch_actions
    try:
        for path in paths:
            try:
                if operation == "delete":
                    target = resolve_path(path)
                    action = delete_directory if target.is_dir() else delete_file
                    outcome = action(path)
                elif operation == "copy":
                    outcome = copy_file(path, destination)
                else:
                    outcome = move_file(path, destination)
            except Exception as error:
                outcome = {"error": str(error)}
            results.append({"path": str(path), **outcome})
    finally:
        _UNDO_BATCH = previous_batch
    if destination_created and destination_folder and destination_folder.exists():
        batch_actions.insert(0, {
            "op": "remove_dir", "path": str(destination_folder),
            "signature": _path_signature(destination_folder),
        })
    _record_file_undo(
        f"Bulk {operation} ({len(batch_actions)} reversible change(s))",
        batch_actions,
    )

    failed = sum("error" in r for r in results)
    return {"succeeded": len(results) - failed, "failed": failed, "results": results}


def create_zip(source, destination):
    src = resolve_path(source)
    dst = resolve_path(destination)
    if not src.exists():
        return {"error": f"Source does not exist: {src}"}
    if dst.suffix.lower() != ".zip":
        dst = dst / (src.name + ".zip")
    if dst == src:
        return {"error": "Source and archive are the same file."}
    if dst.exists() and not confirm(f"Overwrite this archive?\n  {dst}"):
        return DECLINED
    saved = backup(dst) if dst.is_file() else None
    dst.parent.mkdir(parents=True, exist_ok=True)

    skipped = []
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
        if src.is_file():
            archive.write(src, src.name)
        else:
            for current, folders, files in os.walk(src):
                for name in files + [f for f in folders
                                     if not os.listdir(os.path.join(current, f))]:
                    item = Path(current) / name
                    if item == dst:       # never zip the archive into itself
                        continue
                    try:
                        archive.write(item, item.relative_to(src.parent))
                    except (OSError, ValueError):
                        skipped.append(str(item))

    action = ({"op": "restore_copy", "path": str(dst), "backup": saved,
               "signature": _path_signature(dst)}
              if saved else
              {"op": "remove", "path": str(dst),
               "signature": _path_signature(dst)})
    _record_file_undo(f"Created archive {dst}", [action])
    return {"success": not skipped, "archive": str(dst),
            "size_MB": round(dst.stat().st_size / 1024 ** 2, 2),
            "skipped_count": len(skipped), "skipped": skipped[:10]}


def extract_zip(archive_path, destination):
    source = resolve_path(archive_path)
    root = resolve_path(destination)
    if not source.exists():
        return {"error": f"ZIP file does not exist: {source}"}
    if not source.is_file():
        return {"error": f"ZIP path is not a file: {source}"}
    if not zipfile.is_zipfile(source):
        return {"error": f"Not a valid ZIP archive: {source}"}

    with zipfile.ZipFile(source) as archive:
        existing = 0
        saved_files = {}
        new_directories = set()
        root_existed = root.exists()
        for member in archive.infolist():
            target = (root / member.filename).resolve()
            if target != root and root not in target.parents:
                return {"error": "Unsafe ZIP entry. Extraction cancelled."}
            if target.is_file():
                existing += 1
                if str(target) not in saved_files:
                    saved_files[str(target)] = None
            if not root_existed:
                new_directories.add(str(root))
            parent = target if member.is_dir() else target.parent
            while parent == root or root in parent.parents:
                if not parent.exists():
                    new_directories.add(str(parent))
                if parent == root:
                    break
                parent = parent.parent
        if existing and not confirm(f"Overwrite {existing} existing file(s) in {root}?"):
            return DECLINED
        if is_system(root):
            return {"error": f"Refusing to change a system location: {root}"}
        for member in archive.infolist():
            target = (root / member.filename).resolve()
            if target.is_file() and str(target) in saved_files \
                    and saved_files[str(target)] is None:
                saved_files[str(target)] = backup(target)
        root.mkdir(parents=True, exist_ok=True)
        archive.extractall(root)
        directory_actions = [
            {"op": "remove_dir", "path": path,
             "signature": _path_signature(path)}
            for path in sorted(new_directories, key=lambda value: len(Path(value).parts))
            if Path(path).is_dir()
        ]
        file_actions = []
        for member in archive.infolist():
            if member.is_dir():
                continue
            target = str((root / member.filename).resolve())
            saved = saved_files.get(target)
            if saved:
                file_actions.append({
                    "op": "restore_copy", "path": target, "backup": saved,
                    "signature": _path_signature(target),
                })
            elif Path(target).is_file():
                file_actions.append({
                    "op": "remove", "path": target,
                    "signature": _path_signature(target),
                })
        _record_file_undo(
            f"Extracted {source} into {root}", directory_actions + file_actions
        )
    return {"success": True, "destination": str(root)}

