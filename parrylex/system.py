# ============================================================
# STAGE 5: WINDOWS SYSTEM CONTROL
# ============================================================

import ctypes
import time

def press_key(code, times=1):
    for _ in range(times):
        ctypes.windll.user32.keybd_event(code, 0, 0, 0)
        ctypes.windll.user32.keybd_event(code, 0, 2, 0)   # key release
        time.sleep(0.01)


def set_volume(action, level=None):
    """Uses the keyboard volume keys; each press is about 2 percent."""
    action = str(action).lower()
    if action == "set":
        if level is None:
            return {"error": "Give a level from 0 to 100."}
        level = max(0, min(int(level), 100))
        press_key(0xAE, 50)              # all the way down
        press_key(0xAF, round(level / 2))
        return {"success": True, "volume_about": round(level / 2) * 2}
    if action in ("up", "down"):
        step = 10 if level is None else max(2, min(int(level), 100))
        press_key(0xAF if action == "up" else 0xAE, round(step / 2))
        return {"success": True, "changed_by_about": step, "direction": action}
    if action == "mute":
        press_key(0xAD)
        return {"success": True, "note": "Mute was toggled (on or off)."}
    return {"error": "Action must be set, up, down or mute."}


def set_brightness(level=None):
    """Read or set brightness. Usually works on laptop screens only."""
    try:
        if level is not None:
            level = max(0, min(int(level), 100))
            powershell_json(
                "Get-CimInstance -Namespace root/WMI -ClassName "
                "WmiMonitorBrightnessMethods -ErrorAction Stop | Invoke-CimMethod "
                "-MethodName WmiSetBrightness -Arguments "
                f"@{{Timeout=1; Brightness={level}}} -ErrorAction Stop")
            return {"success": True, "brightness": level}
        current = powershell_json(
            "(Get-CimInstance -Namespace root/WMI -ClassName "
            "WmiMonitorBrightness -ErrorAction Stop).CurrentBrightness")
        return {"brightness": current}
    except RuntimeError:
        return {"error": "This screen does not allow software brightness control."}


def power_action(action):
    action = str(action).lower().replace(" ", "").replace("_", "")
    if action == "lock":
        ok = ctypes.windll.user32.LockWorkStation()
        return {"success": True} if ok else {"error": "Could not lock."}
    if action == "cancel":
        done = subprocess.run(["shutdown", "/a"], capture_output=True)
        if done.returncode != 0:
            return {"error": "There was no pending shutdown to cancel."}
        return {"success": True, "message": "Shutdown cancelled."}
    if action not in ("sleep", "restart", "shutdown"):
        return {"error": "Action must be lock, sleep, restart, shutdown or cancel."}

    # Always asks, even when CONFIRM_DESTRUCTIVE is off.
    if input(f"\n  {action.upper()} this PC? Save your work. [y/N]: ") \
            .strip().lower() not in ("y", "yes"):
        return DECLINED
    if action == "sleep":
        ok = ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
        return {"success": True} if ok else {"error": "Windows could not sleep."}

    flag = "/r" if action == "restart" else "/s"
    done = subprocess.run(["shutdown", flag, "/t", "60"], capture_output=True)
    if done.returncode != 0:
        return {"error": "Windows rejected the request."}
    return {"success": True,
            "message": f"{action} in 60 seconds. Say 'cancel shutdown' to stop it."}


