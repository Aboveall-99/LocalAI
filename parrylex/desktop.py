# ============================================================
# STAGE 6: DESKTOP AUTOMATION
# The model cannot see the screen: the user names the window and position.
# Emergency stop: slam the mouse into the top-left corner of the screen.
# ============================================================

import ctypes
import json
import re
import subprocess
import sys
import time

def automation():
    try:
        import pyautogui
    except ImportError:
        raise RuntimeError("Run: python -m pip install pyautogui pillow")
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.1
    return pyautogui


def act_in_window(window, description, action):
    """Confirm, bring the window forward, check it is in front, then act."""
    gui = automation()
    wanted = str(window).strip().lower()
    matches = [w for w in gui.getAllWindows() if wanted and wanted in w.title.lower()]
    if not matches:
        return {"error": f"No open window title contains '{window}'."}
    if len(matches) > 1:
        return {"error": "Several windows match. Ask which one.",
                "windows": [w.title for w in matches[:10]]}
    target = matches[0]

    # Always asks, even when CONFIRM_DESTRUCTIVE is off.
    print(f"\n  {description}\n  Window: {target.title}")
    if input("  Do it? [y/N]: ").strip().lower() not in ("y", "yes"):
        return DECLINED

    try:
        if target.isMinimized:
            target.restore()
        target.activate()
    except Exception:
        pass                      # the check below decides
    time.sleep(0.7)
    front = gui.getActiveWindow()
    if front is None or front.title != target.title:
        return {"error": "Could not bring that window to the front. Nothing was sent."}

    try:
        action(gui)
    except gui.FailSafeException:
        return {"error": "Emergency stop used. Do not retry."}
    return {"success": True, "window": target.title,
            "note": "Input was sent. The screen result was not checked."}


def type_text(window, text):
    text = " ".join(str(text).split())      # line breaks become spaces
    text = text.translate(str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"',
                                         "\u201d": '"', "\u2014": "-", "\u2013": "-",
                                         "\u2026": "..."}))
    if not text or len(text) > 3000:
        return {"error": "Text must be 1 to 3000 characters. Shorten it."}
    if not all(" " <= c <= "~" for c in text):
        return {"error": "Only plain English characters can be typed."}
    return act_in_window(window, f"Type: {text}",
                         lambda gui: gui.write(text, interval=0.02))

def press_keys(window, keys):
    """keys such as 'enter' or 'ctrl+s'."""
    names = [k.strip() for k in str(keys).lower().split("+") if k.strip()]
    valid = automation().KEYBOARD_KEYS
    if not names or any(k not in valid for k in names):
        return {"error": f"Unknown key in '{keys}'."}
    return act_in_window(window, f"Press: {'+'.join(names)}",
                         lambda gui: gui.hotkey(*names))


def click_at(window, x, y, button="left", clicks=1):
    x, y, clicks = int(x), int(y), max(1, min(int(clicks), 2))
    button = str(button).lower()
    if button not in ("left", "right", "middle"):
        return {"error": "Button must be left, right or middle."}
    if not automation().onScreen(x, y):
        return {"error": "That position is off the screen."}
    return act_in_window(window, f"{button} click x{clicks} at ({x}, {y})",
                         lambda gui: gui.click(x, y, clicks=clicks, button=button))


def scroll_window(window, direction, amount=500):
    direction = str(direction).lower()
    if direction not in ("up", "down"):
        return {"error": "Direction must be up or down."}
    amount = min(abs(int(amount)), 2000)
    amount = amount if direction == "up" else -amount

    def action(gui):
        box = gui.getActiveWindow()
        gui.moveTo(box.left + box.width // 2, box.top + box.height // 2)
        gui.scroll(amount)

    return act_in_window(window, f"Scroll {direction} ({abs(amount)})", action)


def mouse_position():
    gui = automation()
    print("\n  Point at the target. Reading the position in 4 seconds...")
    time.sleep(4)
    point = gui.position()
    return {"x": point[0], "y": point[1]}


def take_screenshot():
    gui = automation()
    path = get_desktop_path() / f"screenshot_{datetime.now():%Y%m%d_%H%M%S}.png"
    gui.screenshot().save(path)
    return {"success": True, "saved": str(path)}


def _ps_encoded(value):
    return base64.b64encode(str(value).encode("utf-8")).decode("ascii")


def inspect_controls(window, start_index=0, max_results=25, ocr_fallback=True):
    """Inspect named controls in a window through Windows UI Automation."""
    runtime = sys.modules.get("agent") or sys.modules.get("__main__")
    powershell_json_fn = (
        getattr(runtime, "powershell_json", powershell_json)
        if runtime else powershell_json
    )
    ocr_screen_fn = getattr(runtime, "ocr_screen", ocr_screen) if runtime else ocr_screen
    window = str(window).strip()
    if not window:
        return {"error": "Give a window title to inspect."}
    title = _ps_encoded(window)
    start = max(0, int(start_index))
    limit = max(1, min(int(max_results), 40))
    script = r"""
        Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop
        $title = [Text.Encoding]::UTF8.GetString(
            [Convert]::FromBase64String('__TITLE__'))
        $root = [System.Windows.Automation.AutomationElement]::RootElement
        $top = @($root.FindAll(
            [System.Windows.Automation.TreeScope]::Children,
            [System.Windows.Automation.Condition]::TrueCondition))
        $matchedWindows = @($top | Where-Object {
            $_.Current.Name -and $_.Current.Name.IndexOf(
                $title, [StringComparison]::OrdinalIgnoreCase) -ge 0
        })
        if ($matchedWindows.Count -ne 1) {
            $names = @($matchedWindows | ForEach-Object { $_.Current.Name })
            $result = [pscustomobject]@{
                error = if ($matchedWindows.Count) {
                    'Several windows match; use a more specific title.'
                } else {
                    'No window title matched.'
                }
                windows = $names
            }
        } else {
            $all = @($matchedWindows[0].FindAll(
                [System.Windows.Automation.TreeScope]::Descendants,
                [System.Windows.Automation.Condition]::TrueCondition))
            $named = @($all | Where-Object {
                ($_.Current.Name -or $_.Current.AutomationId) -and
                -not $_.Current.IsOffscreen
            })
            $controls = @($named | Select-Object -Skip __START__ -First __LIMIT__ | ForEach-Object {
                $current = $_.Current
                $rect = $current.BoundingRectangle
                $name = [string]$current.Name
                $nameTruncated = $name.Length -gt 120
                if ($nameTruncated) { $name = $name.Substring(0, 120) }
                $x = $null
                $y = $null
                $width = $null
                $height = $null
                if (-not [double]::IsNaN($rect.X) -and
                    -not [double]::IsInfinity($rect.X)) { $x = [int]$rect.X }
                if (-not [double]::IsNaN($rect.Y) -and
                    -not [double]::IsInfinity($rect.Y)) { $y = [int]$rect.Y }
                if (-not [double]::IsNaN($rect.Width) -and
                    -not [double]::IsInfinity($rect.Width)) { $width = [int]$rect.Width }
                if (-not [double]::IsNaN($rect.Height) -and
                    -not [double]::IsInfinity($rect.Height)) { $height = [int]$rect.Height }
                [pscustomobject]@{
                    name = $name
                    name_truncated = $nameTruncated
                    automation_id = $current.AutomationId
                    type = $current.ControlType.ProgrammaticName
                    enabled = $current.IsEnabled
                    offscreen = $current.IsOffscreen
                    x = $x
                    y = $y
                    width = $width
                    height = $height
                }
            })
            $result = [pscustomobject]@{
                window = $matchedWindows[0].Current.Name
                total = $named.Count
                start_index = __START__
                next_start_index = if ($named.Count -gt (__START__ + __LIMIT__)) {
                    __START__ + __LIMIT__
                } else {
                    $null
                }
                controls = $controls
            }
        }
        $result
    """.replace("__TITLE__", title).replace(
        "__START__", str(start)
    ).replace("__LIMIT__", str(limit))
    try:
        results = powershell_json_fn(script)
    except (OSError, RuntimeError) as error:
        if not ocr_fallback:
            raise
        fallback = ocr_screen_fn(window)
        if "error" in fallback:
            return {"error": str(error), "ocr_fallback": fallback}
        return {
            "window": window, "controls": [], "ocr_fallback": True,
            "screen_text": fallback["text"],
            "warning": "UI Automation failed; OCR text is approximate and read-only.",
        }
    if len(results) == 1:
        result = results[0]
        if (ocr_fallback and result.get("window")
                and not result.get("controls")):
            fallback = ocr_screen_fn(window)
            result["ocr_fallback"] = fallback
            if "text" in fallback:
                result["screen_text"] = fallback["text"]
                result["warning"] = (
                    "No accessible controls were reported; screen text is "
                    "approximate OCR and cannot be used as a control selector."
                )
        return result
    return {"error": "Unexpected UI Automation response.", "results": results}


def act_on_control(window, control, action, value=""):
    """Act on one uniquely matched accessible control in a window."""
    window, control = str(window).strip(), str(control).strip()
    if not window or not control:
        return {"error": "Give a window title and a control name or automation id."}
    action = str(action).strip().lower()
    supported = {"invoke", "select", "toggle", "expand", "collapse",
                 "focus", "set_value"}
    if action not in supported:
        return {"error": "Action must be invoke, select, toggle, expand, collapse, focus or set_value."}
    value = str(value)
    if len(value) > 2000:
        return {"error": "Value is too long (maximum 2000 characters)."}

    title, selector, encoded_value = (
        _ps_encoded(window), _ps_encoded(control), _ps_encoded(value)
    )
    script = r"""
        Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop
        $title = [Text.Encoding]::UTF8.GetString(
            [Convert]::FromBase64String('__TITLE__'))
        $selector = [Text.Encoding]::UTF8.GetString(
            [Convert]::FromBase64String('__CONTROL__'))
        $value = [Text.Encoding]::UTF8.GetString(
            [Convert]::FromBase64String('__VALUE__'))
        $actionName = '__ACTION__'
        $root = [System.Windows.Automation.AutomationElement]::RootElement
        $top = @($root.FindAll(
            [System.Windows.Automation.TreeScope]::Children,
            [System.Windows.Automation.Condition]::TrueCondition))
        $matchedWindows = @($top | Where-Object {
            $_.Current.Name -and $_.Current.Name.IndexOf(
                $title, [StringComparison]::OrdinalIgnoreCase) -ge 0
        })
        $result = $null
        if ($matchedWindows.Count -ne 1) {
            $names = @($matchedWindows | ForEach-Object { $_.Current.Name })
            $result = [pscustomobject]@{
                error = if ($matchedWindows.Count) {
                    'Several windows match; use a more specific title.'
                } else {
                    'No window title matched.'
                }
                windows = $names
            }
        } else {
            $all = @($matchedWindows[0].FindAll(
                [System.Windows.Automation.TreeScope]::Descendants,
                [System.Windows.Automation.Condition]::TrueCondition))
            $matchedControls = @($all | Where-Object {
                [string]::Equals($_.Current.Name, $selector,
                    [StringComparison]::OrdinalIgnoreCase) -or
                [string]::Equals($_.Current.AutomationId, $selector,
                    [StringComparison]::OrdinalIgnoreCase)
            })
            if ($matchedControls.Count -ne 1) {
                $candidates = @($matchedControls | Select-Object -First 10 | ForEach-Object {
                    [pscustomobject]@{
                        name = $_.Current.Name
                        automation_id = $_.Current.AutomationId
                        type = $_.Current.ControlType.ProgrammaticName
                    }
                })
                $result = [pscustomobject]@{
                    error = if ($matchedControls.Count) {
                        'Several controls match exactly; use an automation id to disambiguate.'
                    } else {
                        'No exact accessible control name or automation id matched.'
                    }
                    candidates = $candidates
                }
            } else {
                $element = $matchedControls[0]
                if (-not $element.Current.IsEnabled) {
                    $result = [pscustomobject]@{
                        error = 'The matched control is disabled.'
                    }
                } elseif ($actionName -eq 'set_value') {
                    $pattern = $element.GetCurrentPattern(
                        [System.Windows.Automation.ValuePattern]::Pattern)
                    if ($pattern.Current.IsReadOnly) {
                        $result = [pscustomobject]@{
                            error = 'The matched control is read-only.'
                        }
                    } else {
                        $pattern.SetValue($value)
                        if ($pattern.Current.Value -ne $value) {
                            $result = [pscustomobject]@{
                                error = 'The value did not verify after setting.'
                            }
                        }
                    }
                } else {
                    switch ($actionName) {
                        'invoke' {
                            $element.GetCurrentPattern(
                                [System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                        }
                        'select' {
                            $element.GetCurrentPattern(
                                [System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                        }
                        'toggle' {
                            $element.GetCurrentPattern(
                                [System.Windows.Automation.TogglePattern]::Pattern).Toggle()
                        }
                        'expand' {
                            $element.GetCurrentPattern(
                                [System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
                        }
                        'collapse' {
                            $element.GetCurrentPattern(
                                [System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse()
                        }
                        'focus' {
                            $element.SetFocus()
                        }
                    }
                }
                if (-not $result) {
                    $result = [pscustomobject]@{
                        success = $true
                        window = $matchedWindows[0].Current.Name
                        control = $element.Current.Name
                        automation_id = $element.Current.AutomationId
                        action = $actionName
                        verified_value = if ($actionName -eq 'set_value') {
                            $value
                        } else {
                            $null
                        }
                    }
                }
            }
        }
        $result
    """.replace("__TITLE__", title).replace(
        "__CONTROL__", selector
    ).replace("__VALUE__", encoded_value).replace("__ACTION__", action)
    results = powershell_json(script)
    if len(results) == 1:
        return results[0]
    return {"error": "Unexpected UI Automation response.", "results": results}


