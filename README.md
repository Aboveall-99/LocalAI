<p align="center">
  <img src="assets/banner.svg" alt="Parrylex, a local AI agent for Windows" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white" alt="Python 3.11">
  <img src="https://img.shields.io/badge/Platform-Windows-0078D6" alt="Windows">
  <img src="https://img.shields.io/badge/LLM-Qwen3%208B-7c3aed" alt="Qwen3 8B">
  <img src="https://img.shields.io/badge/Runtime-Ollama-111111" alt="Ollama">
</p>

Parrylex is a tool-calling AI agent that runs its language model **on your own PC**. You type or speak a request, the model picks a tool, and Python carries it out, with your approval for risky actions.

## ✨ Features

| Area | What it can do |
|---|---|
| 📁 Files | Search, read, create, move, delete, ZIP and measure folder sizes; inspect and edit PDFs, Excel workbooks and Word documents |
| 💻 Shell | Run PowerShell and CMD commands after confirmation |
| 🚀 Apps | Discover Start-menu apps and shortcuts, then list, open and close applications |
| 📊 Resources | Check CPU, RAM, disk and VRAM, and end processes |
| ⚙️ System | Volume, brightness, lock, sleep and shutdown |
| 🖱️ Desktop | Inspect accessible controls, invoke them directly, or use keyboard/mouse fallback |
| 🌐 Web | Search, read pages and open links |
| 🌐 Browser | Navigate and inspect pages in an isolated Playwright Chromium session |
| 🔎 File index | Search local text from Desktop, Documents and Downloads |
| 🖼️ OCR | Fall back to screen text when UI Automation finds no controls |
| 🧠 Memory | Pinned working context, timestamped facts, and searchable session history |
| 🎙️ Voice | Push-to-talk input and spoken replies |
| 🎯 Goals | Plan multi-step tasks, checkpoint progress and resume interrupted goals |
| ↩️ Undo | Reverse supported file changes when their targets have not changed |
| 🧪 CLI | Run one-shot prompts, goals, indexing, status and routing evaluations |

## 🏗️ How it works

```mermaid
flowchart LR
    U([You: text or voice]) --> A[Parrylex agent]
    A <--> M[(Qwen3 on Ollama)]
    A --> S{Risky or guarded?}
    S -- yes --> C[Ask y/N]
    S -- no --> T[Run tool]
    C -- approved --> T
    T --> A
    A --> R([Reply])
```

**Engineering choices**

- **Intent-based tool selection** sends a focused set of tools for the current request, with a small fallback set for uncommon requests.
- **Direct file copying** avoids loading large files into the model context; text-writing tools reject common binary formats, and a valid transparent PNG placeholder is supported.
- **Resilient web search** queries several providers together, prefers topic-appropriate authoritative domains when available, retries transient failures, and keeps broader results as a fallback.
- **Windows UI Automation** exposes named controls and actions; coordinate-based input remains a fallback for inaccessible apps.
- **Cached app discovery** combines Start-menu apps and shortcuts to reduce repeated lookup time.
- **Streaming responses** show text as it is generated.
- **Context control** trims older history and tool output.
- **Plan checks** keep work scoped to the current goal, require named file tools, honor requested Desktop destinations, verify file-system postconditions, use `file_metadata` for named-file existence checks, and resume at safe checkpoints after time limits or transient model interruptions.

## ⚡ Quick start

You need Windows, Python 3.11 and [Ollama](https://ollama.com).

```powershell
git clone https://github.com/Aboveall-99/LocalAI.git
cd LocalAI
python -m venv agent-env
.\agent-env\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium
ollama pull qwen3:8b
```

Playwright uses a new isolated browser context; it does not reuse cookies or the
profile from your regular browser. Browser navigation blocks local/private
network destinations. Browser interactions require confirmation. If Tesseract OCR is
installed and on `PATH`, the `ocr_screen` tool and control-inspection fallback
become available; Tesseract is optional.

The code is set to a custom model, `qwen3-8b-tuned`. Unless you have that model, edit `agent.py`:

```python
MODEL = "qwen3:8b"
```

PDF and Office support uses `pypdf`, `openpyxl` and `python-docx`, installed by
`requirements.txt`. Parrylex can create page-count-checked PDFs from text,
inspect/merge PDFs and extract selected pages; read and update `.xlsx` workbooks;
read and write plain-text `.docx` documents; and convert PDF/DOCX to TXT, TXT to
DOCX, and XLSX/CSV in either direction. Creating PDFs from text and
DOC/DOCX-to-PDF conversion use installed Microsoft Word or LibreOffice;
PDF-to-DOCX conversion uses Microsoft Word's PDF import. These suites are not
bundled or installed by Parrylex. Scanned-PDF OCR and legacy `.xls` are not
supported. Conversions can use a bare source filename when it uniquely matches
a saved, existing file; ambiguous matches require a full path. Document writes
are backed up for undo.

Then run it:

```powershell
python agent.py
```

The interactive mode remains the default. For one-shot use, run:

```powershell
python agent.py ask "What is using the most RAM?"
python agent.py goal "Create a folder named GoalTest on my Desktop"
python agent.py resume
python agent.py status
python agent.py tools
python agent.py index refresh
python agent.py index search "meeting notes"
python agent.py undo
python agent.py eval
```

Indexing is local and limited by default to text files up to 1 MB, 20,000 files,
and 120 seconds per refresh. Only Desktop, Documents and Downloads are scanned
unless explicit roots are supplied with `index refresh <folder> ...`. The
SQLite index is stored under `%LOCALAPPDATA%\Parrylex`; clear it with
`python agent.py index clear`. Saved goals and undo records use the same local
application-data directory.

`eval` checks deterministic tool routing against both direct and paraphrased
natural-language requests without calling the model. Use
`python agent.py eval --model` to ask the local model for tool calls and compare
them to the same cases; predicted calls are inspected but never executed. Add
cases to `eval_cases.json` with `prompt`, `expected_tools`, and optional
`excluded_tools` fields.

## 💬 Try these

```text
what is using the most RAM?
what are the folder sizes in Documents?
search the web for Panam Palmer
inspect the controls in Visual Studio Code
/goal In Desktop\GoalTest, create folders named Text and Images, then move *.txt into Text and *.png into Images
```

## 🎛️ Commands

| Command | Purpose |
|---|---|
| `/voice` | Toggle voice mode, then press Enter on an empty line to talk |
| `/goal <task>` | Plan and run a multi-step task |
| `/goal resume` | Resume the latest paused or interrupted goal |
| `/goals` | List recent saved goals |
| `/undo` | Undo the latest supported file operation |
| `/memory` | List saved memories |
| `/edit <n> <value>` / `/delete <n>` | Change or remove a memory |
| `/compact` | Condense saved memories |
| `/trusted` | Toggle skipping confirmation for simple read-only commands |
| `/status` / `/tools` | Show agent state or available tools |
| `/clear` | Clear the conversation and web-content flag |
| `/exit` | Save a session summary and quit |

Memory is stored locally in `%LOCALAPPDATA%\Parrylex\state.sqlite3`. Pinned
profile facts and the active goal are kept in a small always-injected block;
other facts and session summaries are retrieved only when relevant. FTS5 handles
exact terms and a local FastEmbed model adds semantic search. The embedding model
downloads on first use, then runs locally. Durable facts are extracted
asynchronously from user messages; raw chat turns are not stored as long-term
facts. Existing `~/.qwen_agent_memory.json` and `~/.qwen_agent_sessions.json`
files are imported once and left in place.

## 🔒 Safety and privacy

> [!WARNING]
> Parrylex can change files and run commands on your PC. Read every confirmation, and don't run it as administrator. A small model can choose the wrong file or command.

- After web content is read, and during goals, changes need approval.
- Web pages on local and private network addresses are blocked.
- Undo covers supported file changes only; it will refuse to overwrite a target
  that changed afterward. It cannot reverse shell commands, app actions, or
  emptying the Recycle Bin.
- Move the mouse to the top-left corner to stop desktop automation.
- The language model and speech recognition run locally. Web searches and page requests go online, and models download on first use.
- Memory is saved **unencrypted** in the local SQLite database above. Don't store
  passwords.

## 🗺️ Roadmap

- [x] All 10 build stages, from file tools to supervised goals
- [x] Automated tests for routing, persistence, indexing and undo
- [ ] Split `agent.py` into modules
- [ ] Settings file instead of editing code

## ⚠️ Limitations

Windows only. UI Automation depends on the target app exposing accessible controls; coordinate-based input and screenshots remain available when it does not.

## 👤 Author

**Stanley Parry**, Software Engineering student at GCTU · [GitHub](https://github.com/Aboveall-99)
