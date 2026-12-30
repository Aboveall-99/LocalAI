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
| 📁 Files | Search, read, create, move, delete, ZIP and measure folder sizes |
| 💻 Shell | Run PowerShell and CMD commands after confirmation |
| 🚀 Apps | List, open and close applications |
| 📊 Resources | Check CPU, RAM, disk and VRAM, and end processes |
| ⚙️ System | Volume, brightness, lock, sleep and shutdown |
| 🖱️ Desktop | Type, press keys, click, scroll and take screenshots |
| 🌐 Web | Search, read pages and open links |
| 🧠 Memory | Saved facts, preferences, paths and session summaries |
| 🎙️ Voice | Push-to-talk input and spoken replies |
| 🎯 Goals | Plan a multi-step task, approve it, then run it |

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

- **Per-request tool selection** sends the model only relevant tools when your wording matches a group.
- **Streaming responses** show text as it is generated.
- **Context control** trims older history and tool output.
- **Plan checks** reject some common planning mistakes before you see the plan.

## ⚡ Quick start

You need Windows, Python 3.11 and [Ollama](https://ollama.com).

```powershell
git clone https://github.com/Aboveall-99/LocalAI.git
cd LocalAI
python -m venv agent-env
.\agent-env\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull qwen3:8b
```

The code is set to a custom model, `qwen3-8b-tuned`. Unless you have that model, edit `agent.py`:

```python
MODEL = "qwen3:8b"
```

Then run it:

```powershell
python agent.py
```

## 💬 Try these

```text
what is using the most RAM?
what are the folder sizes in Documents?
search the web for Panam Palmer
/goal In Desktop\GoalTest, create folders named Text and Images, then move *.txt into Text and *.png into Images
```

## 🎛️ Commands

| Command | Purpose |
|---|---|
| `/voice` | Toggle voice mode, then press Enter on an empty line to talk |
| `/goal <task>` | Plan and run a multi-step task |
| `/memory` | List saved memories |
| `/edit <n> <value>` / `/delete <n>` | Change or remove a memory |
| `/compact` | Condense saved memories |
| `/trusted` | Toggle skipping confirmation for simple read-only commands |
| `/status` / `/tools` | Show agent state or available tools |
| `/clear` | Clear the conversation and web-content flag |
| `/exit` | Save a session summary and quit |

## 🔒 Safety and privacy

> [!WARNING]
> Parrylex can change files and run commands on your PC. Read every confirmation, and don't run it as administrator. A small model can choose the wrong file or command.

- After web content is read, and during goals, changes need approval.
- Web pages on local and private network addresses are blocked.
- Move the mouse to the top-left corner to stop desktop automation.
- The language model and speech recognition run locally. Web searches and page requests go online, and models download on first use.
- Memory is saved **unencrypted** in your user folder. Don't store passwords.

## 🗺️ Roadmap

- [x] All 10 build stages, from file tools to supervised goals
- [ ] Automated tests in the repository
- [ ] Split `agent.py` into modules
- [ ] Settings file instead of editing code

## ⚠️ Limitations

Windows only. The model can be wrong or claim success too early, and it cannot see the screen, so clicks need positions you provide.

## 👤 Author

**Stanley Parry**, Software Engineering student at GCTU · [GitHub](https://github.com/Aboveall-99)
