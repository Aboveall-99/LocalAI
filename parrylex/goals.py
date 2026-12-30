# ============================================================
# STAGE 10: ADVANCED AUTONOMY  (/goal)
# Plan first, run after approval, ask before every change, stop on failure.
# ============================================================

IN_GOAL = False
MAX_PLAN_STEPS = 8
GOAL_TIME_LIMIT = 600      # seconds


def plan_problem(goal, steps):
    """Catch the two mistakes a small model makes most: lost patterns, extras."""
    plan = " ".join(steps).lower()
    for pattern in re.findall(r"\*\.\w+", goal.lower()):
        if pattern not in plan:
            return f"The plan left out {pattern}. Use that exact pattern in a step."
    wants_files = re.search(r"\b(files?|dummy|write|notes?|put|add)\b", goal, re.IGNORECASE)
    if not wants_files and re.search(r"\bcreate (a |an )?(new )?(text |image |dummy )?file",
                                     plan):
        return "The user did not ask for new files. Remove those steps."
    return ""


PLAN_REQUESTED = False       # set when the model asks for a plan

CHANGE_WORDS = (r"create|make|move|copy|rename|delete|remove|zip|extract|"
                r"organi[sz]e|sort|put|write")
ACTION_WORDS = CHANGE_WORDS + r"|open|type|close|search|find|save|take|read"


def needs_plan(text):
    """True for requests that are clearly several actions in a row."""
    low = text.lower().strip()
    if low.startswith("/") or re.match(
            r"(how|what|why|when|where|who|explain|should|is|are|does|did)\b", low):
        return False
    changes = re.findall(rf"\b(?:{CHANGE_WORDS})\b", low)
    actions = re.findall(rf"\b(?:{ACTION_WORDS})\b", low)
    joined = re.search(r"\b(and|then)\b|,", low)
    return bool(joined and (len(changes) >= 2
                            or (len(actions) >= 2 and re.search(r"\bthen\b", low))))


def plan_task():
    """Lets the model hand a multi-step request to the planner."""
    global PLAN_REQUESTED
    if IN_GOAL:
        return {"success": True, "message": "A plan is already running."}
    PLAN_REQUESTED = True
    return {"success": True, "message": "A plan will be shown to the user."}


def make_plan(goal):
    """Ask the model for a short list of steps. Nothing is run here."""
    tools = ", ".join(sorted(FUNCTIONS))
    ask = [
        build_system_prompt(recent_user_text=goal),
        {"role": "user", "content":
         f"Plan only this goal: {goal}\nTools available: {tools}\n"
         f"Reply only with JSON: {{\"steps\": [\"...\"]}} using at most "
         f"{MAX_PLAN_STEPS} short steps. Each step is a full sentence with the exact "
         "folder and file names, never just a tool name. Keep everything inside "
         "the folder the goal names. Use only actions needed for this goal; do not "
         "repeat work from earlier conversation, assume setup tasks, or invent files. "
         "Create folders and files before using them. When creating a text file with "
         "initial content, create it with that content in one step; do not add a "
         "separate write step. Every step must call a needed tool. Omit generic "
         "ensure/confirm/final steps; include verification only when a read-only tool "
         "can perform it. Keep patterns such as *.txt exactly, as one move step each."},
    ]
    for attempt in range(2):
        with post({"model": MODEL, "messages": ask, "stream": False, "think": False,
                   "format": "json", "keep_alive": KEEP_ALIVE,
                   "options": OPTIONS}) as response:
            reply = json.loads(response.read())["message"]["content"]
        steps = json.loads(reply)["steps"]
        steps = [str(step).strip() for step in steps if str(step).strip()]
        if any(step.lower() in FUNCTIONS for step in steps):
            problem = "Each step must be a full sentence with exact paths."
        elif len(steps) > MAX_PLAN_STEPS:
            problem = "The plan is too long."
        else:
            problem = plan_problem(goal, steps)
        if not problem:
            return steps
        ask += [{"role": "assistant", "content": reply},
                {"role": "user", "content": problem + " Reply with corrected JSON."}]
    raise ValueError(f"{problem} Try /goal again with simpler wording.")


def run_goal(goal, messages, saved_goal=None):
    global IN_GOAL
    if saved_goal:
        steps = saved_goal["steps"]
        first_step = saved_goal["next_step"]
        goal_id = saved_goal["id"]
    else:
        print("\n  Planning...")
        try:
            steps = make_plan(goal)
        except KeyboardInterrupt:
            print("  Cancelled.")
            return
        except Exception as error:
            print(f"  Could not make a plan: {error}")
            return
        first_step = 0
        goal_id = None
    if not steps:
        print("  No steps were produced. Describe the goal in more detail.")
        return
    if first_step >= len(steps):
        if goal_id:
            local_state.set_goal_status(goal_id, "completed")
        print("  This goal has no remaining steps.")
        return

    print(f"\n  {'Resuming' if saved_goal else 'Plan for'}: {goal}")
    for number, step in enumerate(steps, 1):
        marker = "  [done]" if number <= first_step else ""
        print(f"   {number}. {step}{marker}")
    if not AUTONOMOUS and input(
            "\n  Run this plan? [y/N]: ").strip().lower() not in ("y", "yes"):
        if goal_id:
            local_state.set_goal_status(goal_id, "paused", "User declined to resume.")
        print("  Plan cancelled. Nothing was changed.")
        return

    if goal_id is None:
        goal_id = local_state.create_goal(goal, steps)
    IN_GOAL = True
    done = [f"step {index + 1}: previously completed"
            for index in range(first_step)]
    started, completed = time.monotonic(), False
    try:
        for index in range(first_step, len(steps)):
            number, step = index + 1, steps[index]
            if time.monotonic() - started > GOAL_TIME_LIMIT:
                print("\n  Time limit reached. The goal can be resumed.")
                local_state.set_goal_status(goal_id, "paused", "Goal time limit reached.")
                break
            local_state.begin_goal_step(goal_id, index)
            print(f"\n  === Step {number}/{len(steps)}: {step}")
            recovery_note = (
                "This step was active when the previous run stopped. Inspect the "
                "current state before acting; do not repeat a change that already "
                "succeeded."
                if saved_goal and saved_goal["active_step"] == index else ""
            )
            messages.append({"role": "user", "content":
                             f"Goal: {goal}\nResults so far: {' | '.join(done) or 'none'}\n"
                             f"{recovery_note}\n"
                             f"Do only this step now, using tools: {step}\n"
                             "If it cannot be done, start your reply with FAILED."})
            trim_history(messages)
            start = len(messages)
            process_message(messages)

            new = messages[start:]
            tool_results = [m["content"] for m in new if m["role"] == "tool"]
            last = messages[-1]
            answer = (last.get("content", "").strip()
                      if last["role"] == "assistant" else "")
            if (not tool_results and answer and not answer.upper().startswith("FAILED")
                    and not PLAN_REQUESTED):
                print("  No tool ran; asking for an action or verification.")
                messages.append({"role": "user", "content":
                                 f"The previous response did not use a tool, so this "
                                 f"step is not verified. For this same step: {step}\n"
                                 "Use a tool to perform it, or a read-only tool to "
                                 "verify it was already completed. Do not claim "
                                 "success without a successful tool result. If it "
                                 "cannot be done, start with FAILED."})
                retry_start = len(messages)
                process_message(messages)
                retry = messages[retry_start:]
                tool_results.extend(m["content"] for m in retry if m["role"] == "tool")
                last = messages[-1]
                answer = (last.get("content", "").strip()
                          if last["role"] == "assistant" else "")
            declined = any(DECLINED["error"] in result for result in tool_results)
            broken = any('"error":' in result for result in tool_results)
            if not tool_results:
                print("  No tool ran for this step.")
            if (not tool_results or declined or broken or not answer
                    or answer.upper().startswith("FAILED")):
                reason = f"Stopped at step {number}; later steps were not run."
                local_state.set_goal_status(goal_id, "paused", reason)
                print(f"\n  {reason} Resume with /goal resume.")
                break
            local_state.complete_goal_step(goal_id, index)
            done.append(f"step {number}: {answer[:300]}")
        else:
            completed = True
            local_state.set_goal_status(goal_id, "completed")
            print("\n  All steps ran. Check the results above.")
    except KeyboardInterrupt:
        local_state.set_goal_status(goal_id, "paused", "Goal stopped by user.")
        print("\n  Goal stopped by you. Resume with /goal resume.")
    finally:
        if not completed:
            current = local_state.get_goal(goal_id)
            if current and current["status"] == "running":
                local_state.set_goal_status(goal_id, "paused", "Goal run interrupted.")
        IN_GOAL = False


def resume_latest_goal(messages):
    goal = local_state.get_latest_resumable_goal()
    if not goal:
        print("  No saved goal is available to resume.")
        return
    run_goal(goal["goal"], messages, saved_goal=goal)


def print_saved_goals(limit=10):
    goals = local_state.list_goals(limit)
    if not goals:
        print("Saved goals: (none)")
        return
    print("\n── Saved Goals ──")
    for goal in goals:
        current = goal["next_step"] + 1
        total = len(goal["steps"])
        print(f"  {goal['status']:<10} {goal['id'][:8]}  "
              f"step {min(current, total)}/{total}  {goal['goal']}")


def file_index_instance():
    return local_file_index.FileIndex(
        local_state.STATE_DB_PATH.with_name("file_index.sqlite3")
    )


def index_known_folders(roots=None, max_files=20000, time_limit=120):
    """Index Desktop, Documents and Downloads unless explicit roots are given."""
    if isinstance(roots, str):
        roots = [roots]
    if roots:
        selected = [str(resolve_path(root)) for root in roots]
    else:
        selected = [
            str(folder) for folder in
            (get_desktop_path(), get_documents_path(), get_downloads_path())
            if folder.is_dir()
        ]
    result = file_index_instance().refresh(
        selected, max_files=max_files, time_limit=time_limit
    )
    return {"roots": selected, **result}


def search_indexed_files(query, limit=10):
    global FILE_TAINTED
    result = file_index_instance().search(query, limit=limit)
    if result.get("count"):
        FILE_TAINTED = True
    return result


def indexed_file_status():
    return file_index_instance().status()


def clear_file_index():
    if not confirm("Clear the local search index? Original files will not be changed."):
        return DECLINED
    return file_index_instance().clear()


