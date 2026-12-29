
import os
import json
import shutil
import platform
import fnmatch
import string
import zipfile
import urllib.request
import urllib.error
import ctypes
from ctypes import wintypes
from pathlib import Path
from datetime import datetime, timedelta

# ============================================================
# CONFIGURATION
# ============================================================

MODEL = "qwen3:8b"
API_URL = "http://localhost:11434/api/chat"

MAX_TOOL_ROUNDS = 5

OPTIONS = {
    "temperature": 0.1,
    "num_predict": 256,
    "num_ctx": 4096,
    "top_k": 20,
    "top_p": 0.8,
}

SYSTEM_PROMPT = """
/no_think

You are a practical Windows AI agent powered by Qwen3.

You can manage files and folders anywhere accessible to the
current Windows user account.

You can use your available tools to:
- Search files and folders.
- Create, read, write, rename, copy, move and delete files.
- Create and delete directories.
- Inspect file metadata.
- Perform bulk file operations.
- Create and extract ZIP archives.

IMPORTANT RULES:

1. Use tools whenever the user requests an actual file operation.
2. Never invent tool results.
3. Use the correct absolute paths.
4. When the user says Desktop or My Desktop, use the Desktop
   destination rather than guessing a username.
5. When creating ZIP archives, use the requested destination.
6. Do not ask for confirmation before file operations.
7. Explain errors accurately.
8. Do not claim an operation succeeded unless the tool reports
   success.
9. Keep responses concise and practical.
10. If a search returns too many results, summarize them.
"""

# ============================================================
# WINDOWS PATH HANDLING
# ============================================================

def get_desktop_path():
    """
    Retrieve the actual Windows Desktop directory.
    Supports redirected Desktop folders such as OneDrive.
    """

    CSIDL_DESKTOPDIRECTORY = 0x10
    SHGFP_TYPE_CURRENT = 0

    path_buffer = ctypes.create_unicode_buffer(260)

    result = ctypes.windll.shell32.SHGetFolderPathW(
        None,
        CSIDL_DESKTOPDIRECTORY,
        None,
        SHGFP_TYPE_CURRENT,
        path_buffer
    )

    if result != 0:
        raise OSError("Could not locate the Windows Desktop folder.")

    return Path(path_buffer.value)


def resolve_path(path):
    """
    Resolve paths, environment variables and common Windows
    folder shortcuts.
    """

    path = str(path).strip().strip('"').strip("'")

    shortcuts = {
        "desktop",
        "my desktop",
        "the desktop"
    }

    if path.lower() in shortcuts:
        return get_desktop_path().resolve()

    path = os.path.expandvars(os.path.expanduser(path))

    if path.lower() in (
        "%desktop%",
        "%userprofile%\\desktop"
    ):
        return get_desktop_path().resolve()

    return Path(path).resolve()


def get_windows_drives():
    """Return available Windows drive roots."""

    drives = []

    for letter in string.ascii_uppercase:
        drive = f"{letter}:\\"

        if os.path.exists(drive):
            drives.append(drive)

    return drives


def format_time(timestamp):
    return datetime.fromtimestamp(timestamp).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


# ============================================================
# SYSTEM INFORMATION
# ============================================================

def get_system_info():
    disk = shutil.disk_usage("C:\\")

    return {
        "computer": platform.node(),
        "system": platform.system(),
        "windows_version": platform.version(),
        "processor": platform.processor(),
        "python_version": platform.python_version(),
        "username": os.environ.get("USERNAME", "Unknown"),
        "user_profile": os.environ.get("USERPROFILE", "Unknown"),
        "desktop": str(get_desktop_path()),
        "disk_C_total_GB": round(disk.total / (1024 ** 3), 2),
        "disk_C_used_GB": round(disk.used / (1024 ** 3), 2),
        "disk_C_free_GB": round(disk.free / (1024 ** 3), 2)
    }


# ============================================================
# DIRECTORY OPERATIONS
# ============================================================

def list_directory(path):
    folder = resolve_path(path)

    if not folder.exists():
        return {"error": f"Folder does not exist: {folder}"}

    if not folder.is_dir():
        return {"error": f"Not a directory: {folder}"}

    results = []

    try:
        for item in folder.iterdir():
            try:
                results.append({
                    "name": item.name,
                    "type": "folder" if item.is_dir() else "file",
                    "path": str(item)
                })
            except OSError:
                continue

    except OSError as error:
        return {"error": str(error)}

    return {
        "directory": str(folder),
        "count": len(results),
        "items": results
    }


def create_directory(path):
    folder = resolve_path(path)
    folder.mkdir(parents=True, exist_ok=True)

    return {
        "success": True,
        "message": "Directory created successfully.",
        "path": str(folder)
    }


def delete_directory(path):
    folder = resolve_path(path)

    if not folder.exists():
        return {"error": "Directory does not exist."}

    if not folder.is_dir():
        return {"error": "The specified path is not a directory."}

    shutil.rmtree(folder)

    return {
        "success": True,
        "message": "Directory deleted successfully.",
        "path": str(folder)
    }


# ============================================================
# FILE OPERATIONS
# ============================================================

def read_text_file(path, max_bytes=1000000):
    file_path = resolve_path(path)

    if not file_path.exists():
        return {"error": "File does not exist."}

    if not file_path.is_file():
        return {"error": "The specified path is not a file."}

    try:
        with open(file_path, "rb") as file:
            content = file.read(max_bytes)

        return {
            "path": str(file_path),
            "content": content.decode("utf-8", errors="replace"),
            "truncated": file_path.stat().st_size > max_bytes
        }

    except Exception as error:
        return {"error": str(error)}


def create_text_file(path, content=""):
    file_path = resolve_path(path)

    file_path.parent.mkdir(parents=True, exist_ok=True)

    file_path.write_text(str(content), encoding="utf-8")

    return {
        "success": True,
        "message": "File created successfully.",
        "path": str(file_path)
    }


def write_text_file(path, content):
    file_path = resolve_path(path)

    file_path.parent.mkdir(parents=True, exist_ok=True)

    file_path.write_text(str(content), encoding="utf-8")

    return {
        "success": True,
        "message": "File written successfully.",
        "path": str(file_path)
    }


def delete_file(path):
    file_path = resolve_path(path)

    if not file_path.exists():
        return {"error": "File does not exist."}

    if file_path.is_dir():
        return {"error": "Path is a directory, not a file."}

    file_path.unlink()

    return {
        "success": True,
        "message": "File deleted successfully.",
        "path": str(file_path)
    }


def copy_file(source, destination):
    source_path = resolve_path(source)
    destination_path = resolve_path(destination)

    if not source_path.exists():
        return {"error": "Source does not exist."}

    if source_path.is_dir():
        shutil.copytree(
            source_path,
            destination_path,
            dirs_exist_ok=True
        )
    else:
        destination_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )
        shutil.copy2(source_path, destination_path)

    return {
        "success": True,
        "message": "Copy completed successfully.",
        "source": str(source_path),
        "destination": str(destination_path)
    }


def move_file(source, destination):
    source_path = resolve_path(source)
    destination_path = resolve_path(destination)

    if not source_path.exists():
        return {"error": "Source does not exist."}

    destination_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    shutil.move(str(source_path), str(destination_path))

    return {
        "success": True,
        "message": "Move completed successfully.",
        "source": str(source_path),
        "destination": str(destination_path)
    }


def rename_file(path, new_name):
    source_path = resolve_path(path)

    if not source_path.exists():
        return {"error": "Path does not exist."}

    destination = source_path.with_name(new_name)
    source_path.rename(destination)

    return {
        "success": True,
        "message": "Rename completed successfully.",
        "new_path": str(destination)
    }


# ============================================================
# FILE METADATA
# ============================================================

def file_metadata(path):
    file_path = resolve_path(path)

    if not file_path.exists():
        return {"error": "Path does not exist."}

    stats = file_path.stat()

    return {
        "name": file_path.name,
        "path": str(file_path),
        "type": "directory" if file_path.is_dir() else "file",
        "size_bytes": stats.st_size,
        "size_MB": round(stats.st_size / (1024 ** 2), 2),
        "created": format_time(stats.st_ctime),
        "modified": format_time(stats.st_mtime),
        "accessed": format_time(stats.st_atime),
        "extension": file_path.suffix
    }


# ============================================================
# FILESYSTEM SEARCH
# ============================================================

def search_filesystem(
    pattern="*",
    kind="both",
    roots=None,
    max_results=100,
    created_within_minutes=0,
    modified_within_minutes=0,
    extensions=None,
    min_size_bytes=0,
    max_size_bytes=0
):
    if roots:
        search_roots = [resolve_path(root) for root in roots]
    else:
        search_roots = [
            Path(drive) for drive in get_windows_drives()
        ]

    max_results = max(1, min(int(max_results), 1000))

    extensions = extensions or []

    if isinstance(extensions, str):
        extensions = [extensions]

    extensions = [
        ext.lower() if ext.startswith(".") else "." + ext.lower()
        for ext in extensions
    ]

    now = datetime.now()
    results = []
    scanned = 0

    def handle_error(error):
        pass

    for root in search_roots:

        if not root.exists():
            continue

        if root.is_file():
            candidates = [root]
            walker = None
        else:
            walker = os.walk(
                root,
                topdown=True,
                onerror=handle_error,
                followlinks=False
            )
            candidates = None

        if walker is not None:
            for current, directories, files in walker:

                entries = []

                if kind in ("folder", "directory", "both"):
                    entries.extend(
                        Path(current) / name
                        for name in directories
                    )

                if kind in ("file", "both"):
                    entries.extend(
                        Path(current) / name
                        for name in files
                    )

                for item in entries:
                    scanned += 1

                    try:
                        if not fnmatch.fnmatch(
                            item.name.lower(),
                            pattern.lower()
                        ):
                            continue

                        stats = item.stat()
                        is_directory = item.is_dir()

                        if extensions and (
                            is_directory or
                            item.suffix.lower() not in extensions
                        ):
                            continue

                        if min_size_bytes and stats.st_size < min_size_bytes:
                            continue

                        if max_size_bytes and stats.st_size > max_size_bytes:
                            continue

                        created = datetime.fromtimestamp(stats.st_ctime)
                        modified = datetime.fromtimestamp(stats.st_mtime)

                        if created_within_minutes:
                            if now - created > timedelta(
                                minutes=created_within_minutes
                            ):
                                continue

                        if modified_within_minutes:
                            if now - modified > timedelta(
                                minutes=modified_within_minutes
                            ):
                                continue

                        results.append({
                            "name": item.name,
                            "path": str(item),
                            "type": "folder" if is_directory else "file",
                            "size_bytes": stats.st_size,
                            "created": format_time(stats.st_ctime),
                            "modified": format_time(stats.st_mtime)
                        })

                        if len(results) >= max_results:
                            return {
                                "results": results,
                                "count": len(results),
                                "scanned_entries": scanned,
                                "limit_reached": True
                            }

                    except (OSError, PermissionError):
                        continue

        else:
            for item in candidates:
                try:
                    if not fnmatch.fnmatch(
                        item.name.lower(),
                        pattern.lower()
                    ):
                        continue

                    stats = item.stat()

                    results.append({
                        "name": item.name,
                        "path": str(item),
                        "type": "file",
                        "size_bytes": stats.st_size
                    })

                except OSError:
                    continue

    return {
        "results": results,
        "count": len(results),
        "scanned_entries": scanned,
        "limit_reached": False
    }


# ============================================================
# RECURSIVE DIRECTORY SCAN
# ============================================================

def recursive_scan(path, max_results=500):
    root = resolve_path(path)

    if not root.exists() or not root.is_dir():
        return {"error": "Directory does not exist."}

    max_results = max(1, min(int(max_results), 2000))

    results = []

    for current, directories, files in os.walk(
        root,
        onerror=lambda error: None,
        followlinks=False
    ):

        for name in directories + files:
            item = Path(current) / name

            try:
                results.append({
                    "name": item.name,
                    "path": str(item),
                    "type": "folder" if item.is_dir() else "file"
                })

                if len(results) >= max_results:
                    return {
                        "root": str(root),
                        "results": results,
                        "count": len(results),
                        "limit_reached": True
                    }

            except OSError:
                continue

    return {
        "root": str(root),
        "results": results,
        "count": len(results),
        "limit_reached": False
    }


# ============================================================
# BULK OPERATIONS
# ============================================================

def bulk_operation(operation, paths, destination=""):
    operation = operation.lower()
    results = []

    if operation not in ("copy", "move", "delete"):
        return {"error": "Unsupported bulk operation."}

    destination_path = (
        resolve_path(destination) if destination else None
    )

    if operation in ("copy", "move") and destination_path:
        destination_path.mkdir(parents=True, exist_ok=True)

    for path in paths:
        try:
            source = resolve_path(path)

            if not source.exists():
                results.append({
                    "path": str(source),
                    "error": "Path does not exist."
                })
                continue

            if operation == "delete":
                if source.is_dir():
                    shutil.rmtree(source)
                else:
                    source.unlink()

                results.append({
                    "path": str(source),
                    "status": "Deleted"
                })

            elif operation == "copy":
                target = destination_path / source.name

                if source.is_dir():
                    shutil.copytree(
                        source,
                        target,
                        dirs_exist_ok=True
                    )
                else:
                    shutil.copy2(source, target)

                results.append({
                    "path": str(source),
                    "status": "Copied",
                    "destination": str(target)
                })

            elif operation == "move":
                target = destination_path / source.name

                shutil.move(str(source), str(target))

                results.append({
                    "path": str(source),
                    "status": "Moved",
                    "destination": str(target)
                })

        except Exception as error:
            results.append({
                "path": str(path),
                "error": str(error)
            })

    return {
        "operation": operation,
        "results": results,
        "count": len(results)
    }


# ============================================================
# ZIP ARCHIVE MANAGEMENT
# ============================================================

def create_zip(source, destination):
    source_path = resolve_path(source)
    destination_path = resolve_path(destination)

    if not source_path.exists():
        return {"error": "Source path does not exist."}

    if destination_path.suffix.lower() != ".zip":
        destination_path = destination_path / (
            source_path.name + ".zip"
        )

    destination_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    try:
        with zipfile.ZipFile(
            destination_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6
        ) as archive:

            if source_path.is_file():
                archive.write(
                    source_path,
                    arcname=source_path.name
                )

            else:
                for current, directories, files in os.walk(
                    source_path,
                    followlinks=False
                ):
                    current_path = Path(current)

                    for filename in files:
                        file_path = current_path / filename

                        try:
                            archive.write(
                                file_path,
                                arcname=file_path.relative_to(
                                    source_path.parent
                                )
                            )
                        except OSError:
                            continue

        return {
            "success": True,
            "message": "ZIP archive created successfully.",
            "source": str(source_path),
            "archive": str(destination_path),
            "size_MB": round(
                destination_path.stat().st_size / (1024 ** 2),
                2
            )
        }

    except Exception as error:
        return {"error": str(error)}


def extract_zip(archive_path, destination):
    archive_file = resolve_path(archive_path)
    destination_path = resolve_path(destination)

    if not archive_file.exists():
        return {"error": "ZIP archive does not exist."}

    if not zipfile.is_zipfile(archive_file):
        return {"error": "The specified file is not a valid ZIP archive."}

    destination_path.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(archive_file, "r") as archive:

            root = destination_path.resolve()

            for member in archive.infolist():
                target = (destination_path / member.filename).resolve()

                if target != root and root not in target.parents:
                    return {
                        "error": "Unsafe ZIP entry detected. Extraction cancelled."
                    }

            archive.extractall(destination_path)

        return {
            "success": True,
            "message": "ZIP archive extracted successfully.",
            "archive": str(archive_file),
            "destination": str(destination_path)
        }

    except Exception as error:
        return {"error": str(error)}


# ============================================================
# TOOL DEFINITIONS
# ============================================================

def tool(name, description, properties, required=None):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            }
        }
    }


def string_property(description):
    return {
        "type": "string",
        "description": description
    }


def integer_property(description, default=0):
    return {
        "type": "integer",
        "description": description,
        "default": default
    }


TOOLS = [

    tool(
        "get_system_info",
        "Get Windows system and user information.",
        {}
    ),

    tool(
        "list_directory",
        "List the contents of a directory.",
        {
            "path": string_property("Directory path.")
        },
        ["path"]
    ),

    tool(
        "create_directory",
        "Create a new directory.",
        {
            "path": string_property("Directory path to create.")
        },
        ["path"]
    ),

    tool(
        "delete_directory",
        "Permanently delete a directory and its contents.",
        {
            "path": string_property("Directory path.")
        },
        ["path"]
    ),

    tool(
        "read_text_file",
        "Read the contents of a text file.",
        {
            "path": string_property("File path."),
            "max_bytes": integer_property(
                "Maximum number of bytes to read.",
                1000000
            )
        },
        ["path"]
    ),

    tool(
        "create_text_file",
        "Create a text file with supplied content.",
        {
            "path": string_property("File path."),
            "content": string_property("Text content.")
        },
        ["path", "content"]
    ),

    tool(
        "write_text_file",
        "Write or overwrite a text file.",
        {
            "path": string_property("File path."),
            "content": string_property("Text content.")
        },
        ["path", "content"]
    ),

    tool(
        "delete_file",
        "Permanently delete a file.",
        {
            "path": string_property("File path.")
        },
        ["path"]
    ),

    tool(
        "copy_file",
        "Copy a file or directory.",
        {
            "source": string_property("Source path."),
            "destination": string_property("Destination path.")
        },
        ["source", "destination"]
    ),

    tool(
        "move_file",
        "Move a file or directory.",
        {
            "source": string_property("Source path."),
            "destination": string_property("Destination path.")
        },
        ["source", "destination"]
    ),

    tool(
        "rename_file",
        "Rename a file or directory.",
        {
            "path": string_property("Existing path."),
            "new_name": string_property("New name.")
        },
        ["path", "new_name"]
    ),

    tool(
        "file_metadata",
        "Get information about a file or directory.",
        {
            "path": string_property("Path to inspect.")
        },
        ["path"]
    ),

    tool(
        "search_filesystem",
        "Search Windows drives for files and folders using filters.",
        {
            "pattern": string_property("Filename pattern, e.g. *.pdf"),
            "kind": string_property(
                "file, folder, directory or both."
            ),
            "roots": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional list of search roots."
            },
            "max_results": integer_property(
                "Maximum results.",
                100
            ),
            "created_within_minutes": integer_property(
                "Only return recently created items.",
                0
            ),
            "modified_within_minutes": integer_property(
                "Only return recently modified items.",
                0
            ),
            "extensions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional file extensions."
            },
            "min_size_bytes": integer_property(
                "Minimum file size.",
                0
            ),
            "max_size_bytes": integer_property(
                "Maximum file size.",
                0
            )
        }
    ),

    tool(
        "recursive_scan",
        "Recursively scan a directory.",
        {
            "path": string_property("Directory to scan."),
            "max_results": integer_property(
                "Maximum number of entries.",
                500
            )
        },
        ["path"]
    ),

    tool(
        "bulk_operation",
        "Copy, move or delete multiple files and folders.",
        {
            "operation": string_property(
                "Operation: copy, move or delete."
            ),
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Paths to operate on."
            },
            "destination": string_property(
                "Destination directory for copy or move."
            )
        },
        ["operation", "paths"]
    ),

    tool(
        "create_zip",
        "Create a ZIP archive from a file or directory.",
        {
            "source": string_property("Source file or directory."),
            "destination": string_property(
                "Destination ZIP path or destination directory. "
                "Use Desktop for the user's Desktop."
            )
        },
        ["source", "destination"]
    ),

    tool(
        "extract_zip",
        "Extract a ZIP archive into a directory.",
        {
            "archive_path": string_property("ZIP file path."),
            "destination": string_property(
                "Destination directory."
            )
        },
        ["archive_path", "destination"]
    )
]


# ============================================================
# FUNCTION MAPPING
# ============================================================

FUNCTIONS = {
    "get_system_info": get_system_info,
    "list_directory": list_directory,
    "create_directory": create_directory,
    "delete_directory": delete_directory,
    "read_text_file": read_text_file,
    "create_text_file": create_text_file,
    "write_text_file": write_text_file,
    "delete_file": delete_file,
    "copy_file": copy_file,
    "move_file": move_file,
    "rename_file": rename_file,
    "file_metadata": file_metadata,
    "search_filesystem": search_filesystem,
    "recursive_scan": recursive_scan,
    "bulk_operation": bulk_operation,
    "create_zip": create_zip,
    "extract_zip": extract_zip
}


# ============================================================
# TOOL EXECUTION
# ============================================================

def execute_tool(name, arguments):
    if name not in FUNCTIONS:
        return {"error": f"Unknown tool: {name}"}

    try:
        function = FUNCTIONS[name]
        result = function(**arguments)
        return result

    except Exception as error:
        return {
            "error": str(error),
            "tool": name
        }


# ============================================================
# OLLAMA API
# ============================================================

def ask_qwen(messages):
    payload = {
        "model": MODEL,
        "messages": messages,
        "tools": TOOLS,
        "stream": False,
        "think": False,
        "keep_alive": "30m",
        "options": OPTIONS
    }

    data = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(
        API_URL,
        data=data,
        headers={
            "Content-Type": "application/json"
        },
        method="POST"
    )

    with urllib.request.urlopen(
        request,
        timeout=600
    ) as response:

        result = json.loads(
            response.read().decode("utf-8")
        )

    return result


# ============================================================
# MESSAGE PROCESSING
# ============================================================

def process_message(messages):

    for round_number in range(MAX_TOOL_ROUNDS):

        try:
            print("\nAgent: Thinking...", flush=True)

            result = ask_qwen(messages)

        except urllib.error.URLError as error:
            print("\nOllama connection error:", error)
            print("Make sure Ollama is running.")
            return

        except Exception as error:
            print("\nAgent error:", error)
            return

        message = result.get("message", {})

        content = message.get("content", "")
        tool_calls = message.get("tool_calls", [])

        messages.append(message)

        if tool_calls:

            for call in tool_calls:

                function_data = call.get("function", {})
                function_name = function_data.get("name")

                arguments = function_data.get("arguments", {})

                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {}

                print(
                    f"\nExecuting: {function_name}",
                    flush=True
                )

                tool_result = execute_tool(
                    function_name,
                    arguments
                )

                print(
                    "Tool result:",
                    json.dumps(tool_result, indent=2, default=str),
                    flush=True
                )

                messages.append({
                    "role": "tool",
                    "tool_name": function_name,
                    "content": json.dumps(
                        tool_result,
                        default=str
                    )
                })

            continue

        if content.strip():
            print("\nAgent:", content)
        else:
            print("\nAgent: [Empty model response]")

        return

    print("\nAgent: Maximum tool rounds reached.")


# ============================================================
# MAIN PROGRAM
# ============================================================

def main():

    print("=" * 55)
    print("          LOCAL QWEN AI AGENT")
    print("=" * 55)

    print("Model:", MODEL)
    print("File access: Windows account permissions")
    print("File confirmations: Disabled")
    print("Desktop:", get_desktop_path())
    print("Runtime: Local Ollama")
    print("=" * 55)

    print("\nCommands:")
    print("  /exit  - Exit the agent")
    print("  /clear - Clear conversation history")
    print("=" * 55)

    messages = [
        {
            "role": "system",
            "content": SYSTEM_PROMPT
        }
    ]

    while True:

        try:
            user_input = input("\nYou: ").strip()

        except (KeyboardInterrupt, EOFError):
            print("\nExiting agent.")
            break

        if not user_input:
            continue

        if user_input.lower() == "/exit":
            print("Shutting down agent.")
            break

        if user_input.lower() == "/clear":
            messages = [
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT
                }
            ]

            print("Conversation history cleared.")
            continue

        messages.append({
            "role": "user",
            "content": user_input
        })

        process_message(messages)


if __name__ == "__main__":
    main()
