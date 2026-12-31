# Skills: scripts you confirmed as correct, saved for reuse.
SKILL_DIR = Path.home() / "ParrylexSkills"
SKILL_ATTEMPTS = 4          # the first try and three retries


def load_skills():
    try:
        return json.loads((SKILL_DIR / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def skill_key(task):
    return " ".join(re.findall(r"[a-z0-9]+", task.lower()))


def find_skill(task):
    """A saved skill with nearly the same wording and exactly the same numbers."""
    key = skill_key(task)
    for skill in load_skills():
        saved = skill_key(skill["task"])
        if (re.findall(r"\d+", key) == re.findall(r"\d+", saved)
                and difflib.SequenceMatcher(None, key, saved).ratio() >= 0.9):
            return skill
    return None


def use_skill(task):
    """Run a saved skill. False means there is none to run."""
    skill = find_skill(task)
    if not skill:
        return False
    script = SKILL_DIR / skill["file"]
    if not script.is_file():
        return False
    if hashlib.sha256(script.read_bytes()).hexdigest() != skill["sha256"]:
        print(f"  Skill file changed since you approved it: {script}")
        return False
    print(f"  Using saved skill: {skill['task']}")
    result = execute_script(script)
    return result.get("exit_code") == 0


def save_skill(task, script):
    SKILL_DIR.mkdir(exist_ok=True)
    data = Path(script).read_bytes()
    name = Path(script).name
    (SKILL_DIR / name).write_bytes(data)
    skills = [s for s in load_skills() if skill_key(s["task"]) != skill_key(task)]
    skills.append({"task": task, "file": name,
                   "sha256": hashlib.sha256(data).hexdigest()})
    temp = SKILL_DIR / "index.tmp"
    temp.write_text(json.dumps(skills, indent=2), encoding="utf-8")
    os.replace(temp, SKILL_DIR / "index.json")


def write_script(task, problems):
    prompt = ("Write one short Python 3 script for this task. Use the standard library "
              "only, never ask for input, and print the answer. Reply with code only.\n"
              f"Task: {task}")
    if problems:
        prompt += "\nYour last script was wrong.\n" + problems
    payload = {"model": MODEL, "messages": [{"role": "user", "content": prompt}],
               "stream": False, "think": False, "keep_alive": KEEP_ALIVE,
               "options": OPTIONS}
    with post(payload) as response:
        reply = json.loads(response.read())["message"]["content"]
    block = re.search(r"```(?:python|py)?\s*\n(.*?)```", reply, re.DOTALL)
    return (block.group(1) if block else reply).strip()


def learn_skill(task):
    """True when handled here; False to let the normal tools try instead."""
    if use_skill(task):
        return True
    problems = ""
    for attempt in range(1, SKILL_ATTEMPTS + 1):
        print(f"\n  Attempt {attempt} of {SKILL_ATTEMPTS}: writing a script...")
        code = write_script(task, problems)
        result = run_code(code)
        if result == DECLINED:
            print("  Stopped.")
            return True
        wrong = result.get("error")
        if not wrong:
            answer = input("  Is this what you wanted? [y, or say what is wrong]: ").strip()
            if answer.lower() in ("y", "yes"):
                save_skill(task, result["script"])
                print("  Saved as a skill.")
                return True
            wrong = answer or "The output was not what the user wanted."
        problems = f"Script:\n{code[:2000]}\nProblem: {wrong[-600:]}"
    print("  No script worked. Trying the other tools.")
    return False


def print_skills():
    for skill in load_skills():
        print(f"  {skill['task']}  ({skill['file']})")
    print(f"  Folder: {SKILL_DIR}")
