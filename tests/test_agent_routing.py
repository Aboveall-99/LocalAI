import contextlib
import io
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import agent


def selected_tools(request):
    messages = [
        {"role": "system", "content": ""},
        {"role": "user", "content": request},
    ]
    return {
        item["function"]["name"]
        for item in agent.select_tools(messages)
    }


class ToolRoutingTests(unittest.TestCase):
    def test_web_search_does_not_load_filesystem_tools(self):
        tools = selected_tools("Search the web for the current Python release")

        self.assertIn("web_search", tools)
        self.assertNotIn("search_filesystem", tools)

    def test_desktop_text_entry_exposes_ui_automation(self):
        tools = selected_tools("Write a message in Notepad")

        self.assertTrue({"inspect_controls", "act_on_control", "type_text"} <= tools)

    def test_simple_inspection_and_memory_requests_get_one_tool(self):
        inspect_tools = selected_tools(
            "Inspect the visible controls in Visual Studio Code."
        )
        memory_tools = selected_tools(
            "Remember that my temporary test preference is concise answers."
        )

        self.assertEqual(inspect_tools, {"inspect_controls"})
        self.assertEqual(memory_tools, {"remember_fact"})

    def test_absolute_app_path_uses_direct_path_tool(self):
        tools = selected_tools(r'Open "C:\games\Stardew Valley\StardewValley.exe"')

        self.assertIn("open_path", tools)
        self.assertTrue({"open_app", "list_apps", "search_filesystem"}.isdisjoint(tools))

    def test_copy_request_uses_copy_tool_without_reading_file_into_context(self):
        tools = selected_tools(
            r"Read C:\LocalAI\agent.py and copy its contents to a new Desktop file"
        )

        self.assertIn("copy_file", tools)
        self.assertNotIn("read_text_file", tools)
        self.assertNotIn("create_text_file", tools)

    def test_system_control_routes_are_separate(self):
        brightness_tools = selected_tools("Change brightness to 60")
        power_tools = selected_tools("Restart the computer")

        self.assertIn("set_brightness", brightness_tools)
        self.assertNotIn("set_volume", brightness_tools)
        self.assertIn("power_action", power_tools)
        self.assertNotIn("get_system_info", power_tools)

    def test_combined_cpu_ram_gpu_request_exposes_both_metric_tools(self):
        tools = selected_tools("Show my CPU, RAM, and GPU usage")

        self.assertTrue({"system_usage", "gpu_usage"} <= tools)

    def test_text_writer_rejects_fake_png_files(self):
        result = agent.write_text_file("Parrylex-Test.png", "[PNG Placeholder]")

        self.assertIn("error", result)
        self.assertIn("binary file format", result["error"])

    def test_placeholder_png_is_a_valid_one_pixel_image(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.png"
            result = agent.create_placeholder_png(str(path))

            self.assertTrue(result["success"])
            data = path.read_bytes()

        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(struct.unpack(">II", data[16:24]), (1, 1))
        position, chunks, pixels = 8, [], b""
        while position < len(data):
            length = struct.unpack(">I", data[position:position + 4])[0]
            kind = data[position + 4:position + 8]
            payload = data[position + 8:position + 8 + length]
            checksum = struct.unpack(
                ">I", data[position + 8 + length:position + 12 + length]
            )[0]
            self.assertEqual(zlib.crc32(kind + payload) & 0xFFFFFFFF, checksum)
            chunks.append(kind)
            if kind == b"IDAT":
                pixels += payload
            position += 12 + length
        self.assertEqual(chunks, [b"IHDR", b"IDAT", b"IEND"])
        self.assertEqual(zlib.decompress(pixels), b"\x00\x00\x00\x00\x00")

    def test_empty_inspection_response_uses_read_only_fallback(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content":
             "Inspect the visible controls in Visual Studio Code."},
        ]
        with patch.object(agent, "ask_qwen", return_value={
                "role": "assistant", "content": ""}):
            with patch.object(agent, "execute_tool", return_value={
                    "window": "Visual Studio Code", "controls": []}) as execute:
                with contextlib.redirect_stdout(io.StringIO()):
                    agent.process_message(messages)

        execute.assert_called_once_with(
            "inspect_controls", {"window": "Visual Studio Code"}
        )

    def test_empty_memory_response_saves_explicit_preference(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content":
             "Remember that my temporary test preference is concise answers."},
        ]
        with patch.object(agent, "execute_tool", return_value={
                "success": True, "saved": {}}) as execute:
            with contextlib.redirect_stdout(io.StringIO()):
                handled = agent.recover_empty_request(messages)

        self.assertTrue(handled)
        self.assertEqual(execute.call_args.args[0], "remember_fact")
        self.assertEqual(execute.call_args.args[1]["type"], "preference")
        self.assertEqual(execute.call_args.args[1]["key"], "answer_style")

    def test_empty_png_response_creates_a_placeholder_at_requested_path(self):
        messages = [
            {"role": "user", "content":
             "Create a valid PNG image named sample.png in my "
             "Desktop’s Parrylex-Test-Run2 folder"},
        ]
        with patch.object(agent, "execute_tool", return_value={
                "success": True,
                "path": r"C:\Users\test\Desktop\Parrylex-Test-Run2\sample.png",
        }) as execute:
            with contextlib.redirect_stdout(io.StringIO()):
                handled = agent.recover_empty_request(messages)

        self.assertTrue(handled)
        self.assertEqual(execute.call_args.args[0], "create_placeholder_png")
        self.assertEqual(
            execute.call_args.args[1]["path"],
            str(Path("Desktop") / "Parrylex-Test-Run2" / "sample.png"),
        )

    def test_json_text_tool_call_is_suppressed_and_recovered(self):
        raw_call = json.dumps({
            "name": "remember_fact",
            "arguments": {
                "type": "preference",
                "key": "answer_style",
                "value": "concise",
            },
        })
        chunks = [
            {"message": {"content": raw_call[:24]}, "done": False},
            {"message": {"content": raw_call[24:]}, "done": True},
        ]

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def __iter__(self):
                return iter(json.dumps(chunk).encode() + b"\n" for chunk in chunks)

        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": "Remember I prefer concise answers."},
        ]
        output = io.StringIO()
        with patch.object(agent, "post", return_value=Stream()):
            with contextlib.redirect_stdout(output):
                reply = agent.ask_qwen(messages)

        self.assertEqual(reply["content"], "")
        self.assertEqual(
            reply["tool_calls"][0]["function"]["name"], "remember_fact"
        )
        self.assertNotIn(raw_call, output.getvalue())

    def test_empty_response_retry_adds_a_nudge(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": "Inspect the controls in Visual Studio Code"},
        ]
        seen = []

        def fake_ask(current_messages):
            seen.append(list(current_messages))
            return ({"role": "assistant", "content": ""} if len(seen) == 1
                    else {"role": "assistant", "content": "I can help with that."})

        with patch.object(agent, "ask_qwen", side_effect=fake_ask):
            with contextlib.redirect_stdout(io.StringIO()):
                agent.process_message(messages)

        self.assertEqual(len(seen), 2)
        self.assertTrue(any(
            "last response was empty" in item["content"]
            for item in seen[1] if item["role"] == "system"
        ))

    def test_goal_retries_a_step_without_a_tool_for_verification(self):
        messages = [{"role": "system", "content": ""}]
        calls = 0

        def fake_process(current_messages):
            nonlocal calls
            calls += 1
            if calls == 1:
                current_messages.append({
                    "role": "assistant",
                    "content": "The file already contains the requested text.",
                })
            else:
                current_messages.extend([
                    {"role": "tool", "content": '{"content":"verified"}'},
                    {"role": "assistant", "content": "The file contents are verified."},
                ])

        output = io.StringIO()
        with patch.object(agent, "make_plan", return_value=["Verify the file contents"]):
            with patch.object(agent, "process_message", side_effect=fake_process):
                with patch.object(agent, "AUTONOMOUS", True):
                    with contextlib.redirect_stdout(output):
                        agent.run_goal("Verify the file contents", messages)

        self.assertEqual(calls, 2)
        self.assertIn("All steps ran", output.getvalue())


if __name__ == "__main__":
    unittest.main()
