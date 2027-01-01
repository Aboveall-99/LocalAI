# Skills: scripts you confirmed as correct, saved for reuse.

import ast
import difflib
import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
SKILL_DIR = Path.home() / "ParrylexSkills"
SAME_ANSWER_LIMIT = 5       # then ask whether your answer might be wrong
EXPLAIN_WORDS = re.compile(r"\b(prove|proves|proof|explain|explains|why)\b|show that",
                           re.IGNORECASE)
CHECK_ATTEMPTS = 3          # the first check and two retries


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


def save_skill(task, script, verified=False):
    SKILL_DIR.mkdir(exist_ok=True)
    data = Path(script).read_bytes()
    name = Path(script).name
    (SKILL_DIR / name).write_bytes(data)
    skills = [s for s in load_skills() if skill_key(s["task"]) != skill_key(task)]
    skills.append({"task": task, "file": name,
                   "sha256": hashlib.sha256(data).hexdigest(),
                   "verified": verified})
    temp = SKILL_DIR / "index.tmp"
    temp.write_text(json.dumps(skills, indent=2), encoding="utf-8")
    os.replace(temp, SKILL_DIR / "index.json")


def write_script(task, problems, temperature=None):
    prompt = ("Write one short Python 3 script for this task. Use the standard library "
              "only, never ask for input. For calculations print only the result; for "
              "explanations print full sentences. Reply with code only.\n"
              f"Task: {task}")
    if EXPLAIN_WORDS.search(task):
        prompt += ("\nThis needs an explanation: the script must print the reasoning step "
                   "by step in full sentences, with a small demonstration. Never print "
                   "only a number.")
    if problems:
        prompt += "\nYour last script was wrong.\n" + problems
    payload = {"model": MODEL, "messages": [{"role": "user", "content": prompt}],
               "stream": False, "think": False, "keep_alive": KEEP_ALIVE,
               "options": OPTIONS if temperature is None
               else {**OPTIONS, "temperature": temperature}}
    with post(payload) as response:
        reply = json.loads(response.read())["message"]["content"]
    block = re.search(r"```(?:python|py)?\s*\n(.*?)```", reply, re.DOTALL)
    return (block.group(1) if block else reply).strip()


def same_answer(first, second):
    def clean(text):
        return re.sub(r"[\s,\[\]()'\"]+", " ", text.lower()).strip(" .")
    return clean(first) == clean(second)


def is_explanation(text):
    return len(text.split()) > 15 and bool(re.search(r"[a-zA-Z]{4,}", text))


def quiet_run(code):
    """Run without output. Scripts that are not plain calculations still ask first."""
    CODE_DIR.mkdir(exist_ok=True)
    script = CODE_DIR / f"script-{datetime.now():%Y%m%d-%H%M%S-%f}.py"
    script.write_text(code, encoding="utf-8")
    if not is_harmless(code):
        print(f"\n\n{code}\n")
        if input("  Run this script? [y/N]: ").strip().lower() not in ("y", "yes"):
            return DECLINED
    result = execute_script(script, show=False)
    result["script"] = str(script)
    return result


def check_answer(task, code, answer):
    """Solve it again another way: "match", "differs" or "unchecked"."""
    if (not is_harmless(code) or re.search(r"\brandom\b", code)
            or is_explanation(answer) or EXPLAIN_WORDS.search(task)):
        return "unchecked", ""
    other = ""
    for number in range(1, CHECK_ATTEMPTS + 1):
        check = write_script(task + "\nUse a different method from the obvious one "
                             "(check number " + str(number) + "). Only math, cmath and "
                             "itertools may be imported.", "")
        if not is_harmless(check):
            continue
        result = quiet_run(check)
        if result == DECLINED or result.get("error"):
            continue
        other = result["output"]
        if same_answer(answer, other):
            return "match", other
    return ("differs", other) if other else ("unchecked", "")


def yes(question):
    return input(question).strip().lower() in ("y", "yes")


def keep(task, script, verified):
    save_skill(task, script, verified)
    print("  Saved as a skill (" + ("verified" if verified else "not verified") + ").")
    return True


METHODS = ("Use an explicit loop.", "Use a mathematical formula if one exists.",
           "Use built-in functions and comprehensions.", "Use itertools.",
           "Use recursion or work backwards.")


def code_shape(code):
    """The script's structure, ignoring comments, spacing, docstrings and names."""
    tree = ast.parse(code)
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.setdefault(node.id, f"v{len(names)}")
        elif isinstance(node, ast.arg):
            names.setdefault(node.arg, f"v{len(names)}")
        elif isinstance(node, ast.FunctionDef):
            names.setdefault(node.name, f"v{len(names)}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            node.id = names.get(node.id, node.id)
        elif isinstance(node, ast.arg):
            node.arg = names[node.arg]
        elif isinstance(node, ast.FunctionDef):
            node.name = names[node.name]
        body = getattr(node, "body", None)
        if (isinstance(node, (ast.Module, ast.FunctionDef)) and body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            node.body = body[1:]
    return ast.dump(tree)


AUTO_ATTEMPTS = 10
MATH_REQUEST = re.compile(
    r"\b(sum|product|average|factorial|primes?|fibonacci|collatz|divisor|gcd|lcm|"
    r"palindrom\w*|permutations?|combinations?|how many|count the|calculate|compute)\b",
    re.IGNORECASE)
NOT_MATH = re.compile(
    r"\b(files?|folders?|desktop|downloads?|documents?|script|code|program|explain|why|"
    r"prove|remember|search|web|my)\b|[\\/]", re.IGNORECASE)


def hardcoded(code, output):
    """True when the script just states its answer instead of working it out."""
    answer = output.strip()
    if len(answer) < 2:
        return False
    return any(isinstance(node, ast.Constant) and str(node.value).strip() == answer
               for node in ast.walk(ast.parse(code)))


def auto_solve(text):
    """Quietly solve a calculation by script. False leaves it to the normal agent."""
    if (text.startswith("/") or not re.search(r"\d", text)
            or not MATH_REQUEST.search(text) or NOT_MATH.search(text)):
        return False
    try:
        return bool(agree(text, AUTO_ATTEMPTS, ask=False))
    except KeyboardInterrupt:
        print("\n  Stopped.")
        return True


def agree(task, limit=None, ask=True):
    """Write different scripts until two print the same answer. Ctrl+C stops.

    Returns None when answers cannot be compared safely, so the user judges."""
    if EXPLAIN_WORDS.search(task):
        return None
    seen_code, answers, turn = set(), {}, 0
    print("  Working... (Ctrl+C to stop)", end="", flush=True)
    while limit is None or turn < limit:
        method = METHODS[turn % len(METHODS)]
        turn += 1
        code = write_script(f"{task}\n{method} Only math, cmath and itertools may "
                            "be imported.", "", temperature=0.8)
        try:
            shape = code_shape(code)
        except (SyntaxError, ValueError):
            continue
        if shape in seen_code:
            continue                              # a copy proves nothing
        if not is_harmless(code) or re.search(r"\brandom\b", code):
            print()
            return None
        seen_code.add(shape)
        result = quiet_run(code)
        if result == DECLINED:
            return None
        output = result.get("output", "").strip()
        if result.get("error") or not output or hardcoded(code, output):
            continue
        key = re.sub(r"[\s,\[\]()'\"]+", " ", output.lower()).strip(" .")
        if key in answers:
            print(f"\n  Two different scripts agree: {output}")
            if not ask:                          # automatic: answer, save nothing
                return True
            return keep(task, result["script"], True)
        answers[key] = output
    print()
    return None


def learn_skill(task):
    """Keep trying until the answer is right. Ctrl+C stops."""
    if use_skill(task):
        return True
    expected = input("  Your answer, if you know it (Enter to skip): ").strip()
    if is_explanation(expected):
        expected = ""                       # sentences never match word for word
    if not expected:
        try:
            if agree(task):
                return True
        except KeyboardInterrupt:
            print("\n  Stopped. Nothing saved.")
            return True
    problems, counts, rejected = "", {}, []
    print("  Working... (Ctrl+C to stop)", end="", flush=True)
    try:
        while True:
            code = write_script(task, problems)
            result = quiet_run(code)
            if result == DECLINED:
                print("\n  Stopped.")
                return True
            output = result.get("output", "").strip()
            if result.get("error") or not output:
                wrong = result.get("error") or "It printed nothing."
            elif expected and same_answer(output, expected):
                print(f"\n  Answer: {output}")
                return keep(task, result["script"], True)
            elif expected:
                key = " ".join(output.lower().split())
                counts[key] = counts.get(key, 0) + 1
                if counts[key] == SAME_ANSWER_LIMIT:
                    print(f"\n  I doubt your answer. I keep getting: {output[:500]}"
                          f"\n  You said: {expected[:500]}")
                    if yes("  Accept mine? [y/N]: "):
                        return keep(task, result["script"], False)
                wrong = "The output was wrong. Solve it a different way."
            elif output in rejected:
                wrong = "That answer was already rejected. Solve it a different way."
            else:
                print(f"\n  Answer: {output}")
                reply = input("  Is this right? [y, or say what is wrong]: ").strip()
                if reply.lower() in ("y", "yes"):
                    verdict, other = check_answer(task, code, output)
                    if verdict != "differs":
                        return keep(task, result["script"], verdict == "match")
                    print(f"  I doubt this answer. My check got: {other.strip()[:500]}")
                    if yes("  Save yours anyway? [y/N]: "):
                        return keep(task, result["script"], False)
                    reply = f"A second method printed {other[-300:]}"
                rejected.append(output)
                wrong = reply or "The user said the output is wrong."
            problems = f"Script:\n{code[:2000]}\nProblem: {wrong[-600:]}"
    except KeyboardInterrupt:
        print("\n  Stopped. Nothing saved.")
        return True


def print_skills():
    for skill in load_skills():
        mark = "verified" if skill.get("verified") else "not verified"
        print(f"  {skill['task']}  ({skill['file']}, {mark})")
    print(f"  Folder: {SKILL_DIR}")
