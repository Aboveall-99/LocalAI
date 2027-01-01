# ============================================================
# PATHS
# ============================================================

import ctypes
import json
import os
import shutil
import time
from pathlib import Path

def get_known_folder_path(csidl, name):
    """Return a Windows known folder, including redirected locations."""
    buffer = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buffer) != 0:
        raise OSError(f"Could not locate the {name} folder.")
    return Path(buffer.value)


def get_desktop_path():
    return get_known_folder_path(0x10, "Desktop")


def get_documents_path():
    return get_known_folder_path(0x05, "Documents")


def get_downloads_path():
    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_uint32),
            ("Data2", ctypes.c_uint16),
            ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    folder_id = GUID(
        0x374DE290, 0x123F, 0x4565,
        (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B),
    )
    path = ctypes.c_wchar_p()
    shell32 = ctypes.windll.shell32
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(GUID), ctypes.c_uint32, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    result = shell32.SHGetKnownFolderPath(
        ctypes.byref(folder_id), 0, None, ctypes.byref(path)
    )
    if result != 0:
        raise OSError("Could not locate the Downloads folder.")
    try:
        return Path(path.value)
    finally:
        ole32 = ctypes.windll.ole32
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None
        ole32.CoTaskMemFree(ctypes.cast(path, ctypes.c_void_p))


def resolve_path(path):
    """Expand variables and shortcuts such as Desktop\\report.txt.
    Also supports 'recycle bin', 'recyclebin', '$recycle.bin'."""
    text = str(path).strip().strip('"').strip("'")
    if not text:
        raise ValueError("Path is empty.")

    low = text.lower().replace(" ", "").replace("\\", "").replace("/", "")
    if low in ("recyclebin", "$recycle.bin", "recyclebinfolder", "trash"):
        # Return the real Recycle Bin path for the current user
        sid = None
        try:
            import winreg
            # Simpler: use the well-known shell folder
            return Path(os.path.expandvars(r"%SystemDrive%\$Recycle.Bin"))
        except Exception:
            return Path(r"C:\$Recycle.Bin")

    text = os.path.expandvars(os.path.expanduser(text))
    parts = text.replace("\\", "/").split("/")
    head = parts[0].lower().strip("%")
    for prefix in ("my ", "the "):
        head = head.removeprefix(prefix)

    if head in ("desktop", "documents", "downloads"):
        base = {
            "desktop": get_desktop_path,
            "documents": get_documents_path,
            "downloads": get_downloads_path,
        }[head]()
        return base.joinpath(*parts[1:]).resolve()

    return Path(text).resolve()


def is_protected(path):
    """Block deleting or moving drive roots, system and profile folders."""
    protected = [Path.home(), get_desktop_path()]
    for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        if os.environ.get(name):
            protected.append(Path(os.environ[name]))

    if path == Path(path.anchor):
        return True
    return any(path == p.resolve() or path in p.resolve().parents for p in protected)


def backup(path, move=False):
    """Keep a recoverable copy (or move the original there) before changing it."""
    folder = BACKUP_DIR / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    target = folder / path.name
    if move:
        shutil.move(str(path), str(target))
    elif path.is_dir():
        shutil.copytree(path, target)
    else:
        shutil.copy2(path, target)
    (folder / "original_path.txt.info").write_text(str(path), encoding="utf-8")
    return str(target)


def _path_signature(path):
    """Fingerprint a path so undo refuses to remove later user changes."""
    path = Path(path)
    digest = hashlib.sha256()
    if path.is_file():
        stats = path.stat()
        digest.update(f"file:{stats.st_size}:{stats.st_mtime_ns}".encode())
        if stats.st_size <= 64 * 1024 * 1024:
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        return digest.hexdigest()
    if path.is_dir():
        for current, folders, files in os.walk(path, followlinks=False):
            folders.sort()
            files.sort()
            for name in folders + files:
                item = Path(current) / name
                try:
                    stats = item.lstat()
                    relative = item.relative_to(path)
                    digest.update(
                        f"{relative}:{stats.st_mode}:{stats.st_size}:"
                        f"{stats.st_mtime_ns}".encode()
                    )
                except OSError:
                    raise
        stats = path.stat()
        digest.update(f"dir:{stats.st_mtime_ns}".encode())
        return digest.hexdigest()
    raise FileNotFoundError(path)


def _record_file_undo(summary, actions):
    if not actions:
        return None
    if _UNDO_BATCH is not None:
        _UNDO_BATCH.extend(actions)
        return None
    return local_state.record_file_undo(summary, actions)


def _undo_path(path):
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _copy_path(source, destination):
    source, destination = Path(source), Path(destination)
    if source.is_dir():
        shutil.copytree(source, destination)
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _check_undo_action(action):
    operation = action["op"]
    path = Path(action["path"])
    if operation in ("remove", "remove_dir"):
        if path.exists() and _path_signature(path) != action.get("signature"):
            raise RuntimeError(f"Undo target changed since the operation: {path}")
    elif operation == "restore_copy":
        if not Path(action["backup"]).exists():
            raise FileNotFoundError(f"Undo backup is missing: {action['backup']}")
        if (path.exists()
                and _path_signature(path) not in (
                    action.get("signature"),
                    _path_signature(action["backup"]),
                )):
            raise RuntimeError(f"Undo target changed since the operation: {path}")
    elif operation == "restore_move":
        backup_exists, path_exists = Path(action["backup"]).exists(), path.exists()
        restored = (path_exists and not backup_exists
                    and _path_signature(path) == action.get("original_signature"))
        if not restored and (path_exists or not backup_exists):
            raise RuntimeError(f"Cannot restore deleted path: {path}")
    elif operation == "move":
        destination = Path(action["destination"])
        already_moved_back = (
            path.exists() and not destination.exists()
            and _path_signature(path) == action.get("signature")
        )
        if not already_moved_back and (not destination.exists() or path.exists()):
            raise RuntimeError(f"Cannot move {destination} back to {path}.")
        if (not already_moved_back
                and _path_signature(destination) != action.get("signature")):
            raise RuntimeError(f"Moved path changed since the operation: {destination}")
    else:
        raise ValueError(f"Unknown undo action: {operation}")


def _undo_action_already_done(action):
    operation = action["op"]
    path = Path(action["path"])
    if operation in ("remove", "remove_dir"):
        return not path.exists()
    if operation == "restore_copy":
        return (path.exists()
                and _path_signature(path) == _path_signature(action["backup"]))
    if operation == "restore_move":
        return (path.exists() and not Path(action["backup"]).exists()
                and _path_signature(path) == action.get("original_signature"))
    if operation == "move":
        destination = Path(action["destination"])
        return (path.exists() and not destination.exists()
                and _path_signature(path) == action.get("signature"))
    return False


def undo_file_operation():
    record = local_state.get_latest_file_undo()
    if not record:
        return {"error": "There is no pending file operation to undo."}
    if not confirm(f"Undo {record['summary']}?"):
        return DECLINED
    actions = list(reversed(record["actions"]))
    try:
        for action in actions:
            _check_undo_action(action)
        for action in actions:
            if _undo_action_already_done(action):
                continue
            operation = action["op"]
            path = Path(action["path"])
            if operation in ("remove", "remove_dir"):
                _undo_path(path)
            elif operation == "restore_copy":
                _undo_path(path)
                _copy_path(action["backup"], path)
            elif operation == "restore_move":
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(action["backup"], str(path))
            elif operation == "move":
                destination = Path(action["destination"])
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(destination), str(path))
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        return {"error": f"Undo could not be completed: {error}"}
    local_state.mark_file_undo_done(record["id"])
    return {"success": True, "undone": record["summary"]}


def is_system(path):
    """True inside Windows or program folders."""
    roots = [os.environ.get(n) for n in
             ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")]
    return any(r and (path == Path(r).resolve() or Path(r).resolve() in path.parents)
               for r in roots)


def decode_text(data):
    """Return (text, encoding), or (None, None) for binary data."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        encoding = "utf-16"
    elif b"\x00" in data:
        return None, None
    else:
        encoding = "utf-8-sig" if data[:3] == b"\xef\xbb\xbf" else "utf-8"
    return data.decode(encoding, errors="replace"), encoding


def confirm(question):
    if AUTONOMOUS or not CONFIRM_DESTRUCTIVE:
        return True
    return input(f"\n  {question} [y/N]: ").strip().lower() in ("y", "yes")


DECLINED = {"error": "The user declined this action."}


def format_time(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")

