import contextlib
import csv
import io
import json
import struct
import sys
import tempfile
import types
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import agent
from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader, PdfWriter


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
    def test_parrylex_modules_are_importable_with_agent_exports(self):
        from parrylex import browser, files, goals, memory

        self.assertTrue(all(callable(getattr(module, name, None)) for module, name in (
            (browser, "web_search"),
            (files, "write_text_file"),
            (goals, "run_goal"),
            (memory, "load_memory"),
        )))
        self.assertIs(agent.web_search, browser.web_search)
        self.assertIs(agent.write_text_file, files.write_text_file)
        self.assertIs(agent.run_goal, goals.run_goal)
        self.assertIs(agent.load_memory, memory.load_memory)
        self.assertNotIn("exec(", Path(agent.__file__).read_text(encoding="utf-8"))
    def test_web_search_does_not_load_filesystem_tools(self):
        tools = selected_tools("Search the web for the current Python release")

        self.assertIn("web_search", tools)
        self.assertNotIn("search_filesystem", tools)

    def test_time_sensitive_factual_questions_route_only_to_web_search(self):
        for request in (
            "What's the current fastest GPU on the market?",
            "What game won Game of the Year 2026?",
        ):
            with self.subTest(request=request):
                self.assertEqual(
                    selected_tools(request) - {"plan_task"}, {"web_search"}
                )

    def test_local_usage_questions_do_not_require_web_search(self):
        self.assertNotIn("web_search", selected_tools("Show my current GPU usage"))

    def test_local_csv_analysis_does_not_require_web_search(self):
        request = "Analyze C:\\data\\sales.csv and tell me the best-performing region"

        self.assertFalse(agent.requires_web_search(request))
        self.assertNotIn("web_search", selected_tools(request))

    def test_gpu_only_usage_routes_to_the_dedicated_tool(self):
        self.assertEqual(
            selected_tools("Show my current GPU usage") - {"plan_task"},
            {"gpu_usage"},
        )
        combined = selected_tools("Show my CPU, RAM, and GPU usage")
        self.assertTrue({"system_usage", "gpu_usage"} <= combined)

    def test_gpu_only_request_reads_gpu_metrics_before_model_response(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": "Show my current GPU usage"},
        ]

        def answer_after_gpu_read(current_messages):
            self.assertEqual(current_messages[-1]["tool_name"], "gpu_usage")
            self.assertIn("nvidia_card_used_total", current_messages[-1]["content"])
            return {"role": "assistant", "content": "GPU metrics are available."}

        with patch.object(agent, "execute_tool", return_value={
                "processes": [],
                "nvidia_card_used_total": "NVIDIA GeForce RTX, 1200 MiB / 8192 MiB, 8 %",
        }) as read_gpu:
            with patch.object(agent, "ask_qwen", side_effect=answer_after_gpu_read):
                with contextlib.redirect_stdout(io.StringIO()):
                    agent.process_message(messages)

        read_gpu.assert_called_once_with("gpu_usage", {"count": 5})

    def test_opening_a_website_does_not_trigger_fact_search(self):
        self.assertFalse(
            agent.requires_web_search("Open the NVIDIA driver download website")
        )

    def test_factual_question_searches_before_model_response(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": "What game won Game of the Year 2026?"},
        ]

        def answer_after_search(current_messages):
            self.assertEqual(current_messages[-1]["tool_name"], "web_search")
            self.assertIn("Example source", current_messages[-1]["content"])
            return {"role": "assistant", "content": "The result says ..."}

        with patch.object(agent, "execute_tool", return_value={
                "source": "DuckDuckGo",
                "results": [{"title": "Example source",
                             "url": "https://example.com",
                             "snippet": "Example result"}],
        }) as search:
            with patch.object(agent, "ask_qwen", side_effect=answer_after_search):
                with contextlib.redirect_stdout(io.StringIO()):
                    agent.process_message(messages)

        search.assert_called_once_with("web_search", {
            "query": "What game won Game of the Year 2026?"
        })

    def test_goal_news_step_searches_before_model_response(self):
        step = "Create first.pdf on the Desktop with random news using write_pdf_document."
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": f"Do only this step now: {step}"},
        ]

        def answer_after_search(current_messages):
            self.assertEqual(current_messages[-1]["role"], "tool")
            self.assertEqual(current_messages[-1]["tool_name"], "web_search")
            return {"role": "assistant", "content": "A sourced summary is ready."}

        with patch.object(agent, "GOAL_STEP", step):
            with patch.object(agent, "execute_tool", return_value={
                    "results": [{"title": "News source"}]}) as execute:
                with patch.object(agent, "ask_qwen",
                                  side_effect=answer_after_search):
                    with contextlib.redirect_stdout(io.StringIO()):
                        agent.process_message_inner(messages)

        execute.assert_called_once_with("web_search", {"query": step})
        self.assertEqual(messages[-1]["content"], "A sourced summary is ready.")

    def test_goal_file_paths_use_desktop_and_resolve_saved_merge_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            desktop = Path(temporary) / "Desktop"
            desktop.mkdir()
            sources = [desktop / "first.pdf", desktop / "second.pdf"]
            for path in sources:
                path.write_bytes(b"%PDF-test")
            artifacts = [
                {"kind": "file", "path": str(path)} for path in sources
            ]
            with patch.object(agent.local_state, "list_artifacts",
                              return_value=artifacts):
                with patch.object(agent._paths, "get_desktop_path",
                                  return_value=desktop):
                    with patch.object(agent, "IN_GOAL", True):
                        with patch.object(agent, "GOAL_CONTEXT",
                                          "Create the PDFs on the Desktop"):
                            with patch.object(agent, "GOAL_STEP",
                                              "Create first.pdf"):
                                pdf = agent.resolve_goal_file_paths(
                                    "write_pdf_document",
                                    {"path": "sample.pdf", "pages": ["Text"]},
                                )
                            with patch.object(agent, "GOAL_STEP",
                                              "Merge the PDFs"):
                                merged = agent.resolve_goal_file_paths(
                                    "merge_pdf_files",
                                    {
                                        "sources": ["first.pdf", "second.pdf"],
                                        "destination": "combined.pdf",
                                    },
                                )

        self.assertEqual(
            Path(pdf["path"]), (desktop / "sample.pdf").resolve()
        )
        self.assertEqual(
            [Path(source) for source in merged["sources"]], sources
        )
        self.assertEqual(
            Path(merged["destination"]), desktop / "combined.pdf"
        )

    def test_goal_step_cannot_complete_without_its_named_file_tool(self):
        messages = [
            {"role": "assistant", "tool_calls": [{
                "function": {"name": "web_search", "arguments": {"query": "news"}}
            }]},
            {"role": "tool", "tool_name": "web_search", "content": "{}"},
        ]

        problem = agent.goal_outcome_problem(
            messages,
            step="Create first.pdf using write_pdf_document.",
        )

        self.assertIn("did not call its required file tool", problem)
        self.assertIn("write_pdf_document", problem)
        self.assertIn(
            "no file-changing tool",
            agent.goal_outcome_problem(
                messages, step="Create first.pdf on the Desktop."
            ),
        )

    def test_goal_output_must_be_on_requested_desktop(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            desktop = root / "Desktop"
            desktop.mkdir()
            outside = root / "marker.txt"
            outside.write_text("marker", encoding="utf-8")
            messages = [
                {"role": "assistant", "tool_calls": [{
                    "function": {
                        "name": "create_text_file",
                        "arguments": {
                            "path": str(outside), "content": "marker",
                        },
                    }
                }]},
                {"role": "tool", "tool_name": "create_text_file",
                 "content": json.dumps({
                     "success": True, "path": str(outside),
                 })},
            ]
            with patch.object(agent._paths, "get_desktop_path",
                              return_value=desktop):
                problem = agent.goal_outcome_problem(
                    messages,
                    step="Create marker.txt using create_text_file.",
                    goal="Create marker.txt on the Desktop.",
                )

        self.assertIn("wrote outside the requested Desktop", problem)

    def test_goal_creates_and_merges_pdfs_on_requested_desktop(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            desktop = root / "Desktop"
            desktop.mkdir()
            database = root / "state.sqlite3"
            goal = (
                "Create first.pdf and second.pdf on the Desktop, then merge "
                "them into combined.pdf."
            )
            steps = [
                "Create first.pdf on the Desktop using write_pdf_document.",
                "Create second.pdf on the Desktop using write_pdf_document.",
                "Merge first.pdf and second.pdf into combined.pdf using "
                "merge_pdf_files.",
            ]

            def convert_to_pdf(_source, destination):
                writer = PdfWriter()
                writer.add_blank_page(width=200, height=200)
                writer.write(destination)

            def perform_planned_step(current_messages):
                step = agent.GOAL_STEP
                if "write_pdf_document" in step:
                    name = "write_pdf_document"
                    filename = "first.pdf" if "first.pdf" in step else "second.pdf"
                    arguments = {
                        "path": filename,
                        "pages": [f"Content for {filename}"],
                    }
                else:
                    name = "merge_pdf_files"
                    arguments = {
                        "sources": ["first.pdf", "second.pdf"],
                        "destination": "combined.pdf",
                    }
                result = agent.execute_tool(name, arguments)
                current_messages.extend([
                    {"role": "assistant", "content": "", "tool_calls": [{
                        "function": {"name": name, "arguments": arguments}
                    }]},
                    {"role": "tool", "tool_name": name,
                     "content": json.dumps(result)},
                    {"role": "assistant", "content": "The step is complete."},
                ])

            messages = [{"role": "system", "content": ""}]
            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent._paths, "get_desktop_path",
                                  return_value=desktop):
                    with patch.object(agent._files,
                                      "_convert_word_document_to_pdf",
                                      side_effect=convert_to_pdf):
                        with patch.object(agent, "make_plan",
                                          return_value=steps):
                            with patch.object(agent, "process_message",
                                              side_effect=perform_planned_step):
                                with patch.object(agent, "AUTONOMOUS", True):
                                    with contextlib.redirect_stdout(output):
                                        agent.run_goal(goal, messages)
                saved = agent.local_state.list_goals()

            expected = [
                desktop / "first.pdf",
                desktop / "second.pdf",
                desktop / "combined.pdf",
            ]
            self.assertEqual(saved[0]["status"], "completed")
            self.assertTrue(all(path.is_file() for path in expected))
            self.assertEqual(
                len(PdfReader(desktop / "combined.pdf").pages), 2
            )

    def test_goal_quiet_runner_shows_empty_response_diagnostics(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            agent.run_quietly(lambda: print(
                "  [Empty response metadata: done_reason=stop, "
                "prompt_tokens=120, response_tokens=0]"
            ))

        self.assertIn("done_reason=stop", output.getvalue())
        self.assertIn("response_tokens=0", output.getvalue())

    def test_failed_factual_search_does_not_allow_memory_answer(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": "What's the current fastest GPU?"},
        ]

        with patch.object(agent, "execute_tool", return_value={
                "error": "Search failed."
        }):
            with patch.object(agent, "ask_qwen") as ask:
                with contextlib.redirect_stdout(io.StringIO()):
                    agent.process_message(messages)

        ask.assert_not_called()
        self.assertIn("couldn't verify", messages[-1]["content"])

    def test_search_retries_and_ranks_deduplicated_multi_engine_results(self):
        calls = []

        class FakeDDGS:
            def __init__(self, timeout):
                self.timeout = timeout

            def text(self, query, **options):
                calls.append((self.timeout, query, options))
                if len(calls) == 1:
                    raise RuntimeError("temporary provider failure")
                return [
                    {
                        "title": "Generic graphics listings",
                        "href": "https://shop.example/gpu",
                        "body": "Browse graphics products",
                    },
                    {
                        "title": "RTX 5090 current price",
                        "href": "https://shop.example/rtx-5090?utm_source=search",
                        "body": "Current price: $1,999",
                    },
                    {
                        "title": "RTX 5090 current price",
                        "href": "https://www.shop.example/rtx-5090?utm_campaign=other",
                        "body": "Current price: $1,999",
                    },
                ]

        ddgs = types.ModuleType("ddgs")
        setattr(ddgs, "DDGS", FakeDDGS)
        output = io.StringIO()
        with patch.dict(sys.modules, {"ddgs": ddgs}):
            with patch.object(agent.time, "sleep") as sleep:
                with contextlib.redirect_stdout(output):
                    results, source = agent.search_ddgs(
                        "What's the current price of an RTX 5090?"
                    )

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][0], 8)
        self.assertEqual(
            calls[1][2],
            {
                "backend": agent.SEARCH_BACKENDS,
                "max_results": agent.SEARCH_FETCH_LIMIT,
            },
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["title"], "RTX 5090 current price")
        self.assertEqual(source, "DDGS multi-engine")
        sleep.assert_called_once_with(0.25)
        self.assertIn("1/2", output.getvalue())

    def test_web_search_falls_back_to_wikipedia_after_provider_failure(self):
        wikipedia_result = {
            "title": "Example article",
            "url": "https://en.wikipedia.org/wiki/Example",
            "snippet": "A factual summary",
        }
        with patch.object(agent, "WEB_TAINTED", False):
            with patch.object(agent, "search_ddgs", return_value=([], "")):
                with patch.object(agent, "search_wikipedia",
                                  return_value=[wikipedia_result]):
                    with patch.object(agent, "add_excerpts") as excerpts:
                        with contextlib.redirect_stdout(io.StringIO()):
                            result = agent.web_search("example fact")
                        self.assertTrue(agent.WEB_TAINTED)

        self.assertEqual(result["source"], "Wikipedia only")
        self.assertEqual(result["results"], [wikipedia_result])
        self.assertIn("Only Wikipedia returned results", result["warning"])
        excerpts.assert_called_once()

    def test_web_search_prefers_topic_sources_then_broadens_sparse_results(self):
        query = "What's the current price of an RTX 5090?"
        targeted = [
            {
                "title": "RTX 5090 price and availability",
                "url": "https://nvidia.com/en-us/geforce/graphics-cards/5090/",
                "snippet": "RTX 5090 pricing and availability",
            },
            {
                "title": "RTX 5090 current price",
                "url": "https://www.bestbuy.com/site/rtx-5090",
                "snippet": "Current RTX 5090 price",
            },
        ]
        broad = [
            {
                "title": "RTX 5090 current price",
                "url": "https://nvidia.com/en-us/geforce/graphics-cards/5090/"
                       "?utm_source=search",
                "snippet": "RTX 5090 pricing and availability",
            },
            {
                "title": "RTX 5090 price at Newegg",
                "url": "https://newegg.com/p/rtx-5090",
                "snippet": "Current RTX 5090 price",
            },
            {
                "title": "RTX 5090 price discussion",
                "url": "https://forum.example/rtx-5090",
                "snippet": "Current RTX 5090 price",
            },
        ]
        with patch.object(agent, "WEB_TAINTED", False):
            with patch.object(agent, "search_ddgs", side_effect=[
                    (targeted, "DDGS multi-engine"),
                    (broad, "DDGS multi-engine"),
            ]) as search:
                with patch.object(agent, "add_excerpts"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        result = agent.web_search(query)

        self.assertIn("site:nvidia.com", search.call_args_list[0].args[0])
        self.assertIn("site:bestbuy.com", search.call_args_list[0].args[0])
        self.assertEqual(search.call_args_list[0].kwargs["relevance_query"], query)
        self.assertEqual(search.call_args_list[1].args[0], query)
        self.assertIn("broad fallback", result["source"])
        self.assertIn("Broader results are included as fallback", result["warning"])
        self.assertEqual(len(result["results"]), 4)
        self.assertTrue(all(
            any(domain in result["results"][index]["url"] for domain in (
                "nvidia.com", "bestbuy.com", "newegg.com",
            ))
            for index in range(2)
        ))
        self.assertTrue(
            any("newegg.com" in item["url"] for item in result["results"])
        )

    def test_topic_source_profiles_prefer_official_technical_and_health_sites(self):
        software = agent.preferred_source_profile(
            "What is the current Python release?"
        )
        health = agent.preferred_source_profile(
            "What does the CDC recommend for flu prevention?"
        )

        self.assertEqual(software[0], "software documentation")
        self.assertIn("python.org", software[1])
        self.assertEqual(health[0], "health information")
        self.assertIn("cdc.gov", health[1])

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

    def test_combined_cpu_ram_gpu_request_reads_both_metrics_before_answer(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": "Show my CPU, RAM, and GPU usage"},
        ]
        observed = []

        def answer_after_metrics(current_messages):
            observed.extend(
                message.get("tool_name") for message in current_messages
                if message["role"] == "tool"
            )
            return {"role": "assistant", "content": "All metrics were read."}

        with patch.object(agent, "execute_tool", side_effect=[
                {"cpu_percent": 15, "ram_percent": 35},
                {"gpu": "NVIDIA, 1200 MiB / 8192 MiB, 8 %"},
        ]) as execute:
            with patch.object(agent, "ask_qwen", side_effect=answer_after_metrics):
                with contextlib.redirect_stdout(io.StringIO()):
                    agent.process_message(messages)

        self.assertEqual([call.args[0] for call in execute.call_args_list],
                         ["system_usage", "gpu_usage"])
        self.assertEqual(observed, ["system_usage", "gpu_usage"])

    def test_csv_row_tool_routes_for_existing_csv_row_requests(self):
        tools = selected_tools(
            r"Add a row to C:\data\roster.csv with Morgan Lee, Supplies, Yes"
        )

        self.assertIn("append_csv_row", tools)

    def test_natural_csv_followup_routes_to_focused_tools_using_saved_artifact(self):
        request = (
            "Could you add Morgan Lee to the roster as Supplies, Yes? Their name "
            "has a comma, so make sure the CSV still parses as three columns. "
            "Then read it back and tell me how many entries it has."
        )
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              Path(temporary) / "state.sqlite3"):
                agent.local_state.record_artifact(
                    r"C:\data\roster.csv", "file", "create_text_file"
                )
                agent.local_state.record_artifact(
                    r"C:\data\unrelated.csv", "file", "create_text_file"
                )
                tools = selected_tools(request)

        self.assertEqual(tools, {
            "append_csv_row", "read_text_file", "plan_task",
        })

    def test_csv_row_request_without_a_saved_path_can_search_for_the_file(self):
        request = "Add a row to roster.csv and read it back."
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              Path(temporary) / "state.sqlite3"):
                tools = selected_tools(request)

        self.assertIn("append_csv_row", tools)
        self.assertIn("search_filesystem", tools)
        self.assertIn("read_text_file", tools)

    def test_goal_csv_row_step_uses_only_csv_and_verification_tools(self):
        tools = {
            tool["function"]["name"]
            for tool in agent.goal_tools(
                r"Add a row to C:\data\roster.csv, then read it back."
            )
        }

        self.assertEqual(tools, {"append_csv_row", "read_text_file"})
        self.assertFalse(agent.is_csv_row_update_request(
            "Create a new CSV spreadsheet for the volunteer roster."
        ))

    def test_document_file_requests_route_to_format_specific_tools(self):
        self.assertIn(
            "write_pdf_document",
            selected_tools(
                "Create a three-page PDF about mountain goats on the Desktop."
            ),
        )
        self.assertIn(
            "read_pdf", selected_tools("Read the text from report.pdf")
        )
        self.assertIn(
            "read_excel_workbook",
            selected_tools("Show the sheets in budget.xlsx"),
        )
        self.assertIn(
            "read_excel_workbook",
            selected_tools("Read sales.xlsm"),
        )
        self.assertIn(
            "read_word_document",
            selected_tools("Read the contents of meeting.docx"),
        )
        self.assertIn(
            "convert_document",
            selected_tools("Convert budget.xlsx to budget.csv"),
        )
        self.assertIn(
            "convert_document",
            selected_tools("Convert report.docx to PDF"),
        )
        self.assertIn(
            "convert_document",
            selected_tools("Convert report.pdf to an editable Word document"),
        )

    def test_write_pdf_document_creates_and_verifies_exact_page_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "mountain-goats.pdf"
            pages = [
                "Mountain Goats\nPage one content.",
                "Habitat and diet\nPage two content.",
                "Conservation\nPage three content.",
            ]
            source_paths = []

            def fake_conversion(source, destination):
                source_paths.append(source)
                paragraphs = [
                    paragraph.text for paragraph in Document(source).paragraphs
                    if paragraph.text
                ]
                self.assertEqual(paragraphs, [
                    "Mountain Goats", "Page one content.",
                    "Habitat and diet", "Page two content.",
                    "Conservation", "Page three content.",
                ])
                writer = PdfWriter()
                for _ in pages:
                    writer.add_blank_page(width=200, height=200)
                writer.write(destination)

            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent._paths, "BACKUP_DIR", root / "backups"):
                    with patch.object(
                            agent._files, "_convert_word_document_to_pdf",
                            side_effect=fake_conversion):
                        result = agent.write_pdf_document(str(path), pages)

            self.assertTrue(result["success"])
            self.assertEqual(result["page_count"], 3)
            self.assertEqual(len(PdfReader(path).pages), 3)
            self.assertFalse(source_paths[0].exists())
            messages = [
                {"role": "assistant", "tool_calls": [{
                    "function": {
                        "name": "write_pdf_document",
                        "arguments": {"path": str(path), "pages": pages},
                    }
                }]},
                {"role": "tool", "tool_name": "write_pdf_document",
                 "content": json.dumps(result)},
            ]
            self.assertEqual(agent.goal_outcome_problem(messages), "")

            wrong_page_count = PdfWriter()
            wrong_page_count.add_blank_page(width=200, height=200)
            wrong_page_count.add_blank_page(width=200, height=200)
            wrong_page_count.write(path)
            self.assertIn(
                "unexpected page count",
                agent.goal_outcome_problem(messages),
            )

    def test_write_pdf_document_rejects_conversion_page_overflow(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "one-page.pdf"

            def fake_conversion(_source, destination):
                writer = PdfWriter()
                writer.add_blank_page(width=200, height=200)
                writer.add_blank_page(width=200, height=200)
                writer.write(destination)

            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent._paths, "BACKUP_DIR", root / "backups"):
                    with patch.object(
                            agent._files, "_convert_word_document_to_pdf",
                            side_effect=fake_conversion):
                        result = agent.write_pdf_document(
                            str(path), ["A page that overflowed."]
                        )

            self.assertIn("instead of the requested 1", result["error"])
            self.assertFalse(path.exists())

    def test_pdf_tools_read_merge_and_extract_pages(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_a, source_b = root / "a.pdf", root / "b.pdf"
            for path, count in ((source_a, 1), (source_b, 2)):
                writer = PdfWriter()
                for _ in range(count):
                    writer.add_blank_page(width=200, height=200)
                writer.write(path)
            merged, extracted = root / "merged.pdf", root / "selected.pdf"
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent._paths, "BACKUP_DIR", root / "backups"):
                    merge_result = agent.merge_pdf_files(
                        [str(source_a), str(source_b)], str(merged)
                    )
                    extract_result = agent.extract_pdf_pages(
                        str(merged), [1, 3], str(extracted)
                    )
                    invalid_pages = agent.extract_pdf_pages(
                        str(merged), [4], str(root / "invalid.pdf")
                    )
                    inspected = agent.read_pdf(str(merged))
            self.assertTrue(merge_result["success"])
            self.assertEqual(merge_result["page_count"], 3)
            self.assertEqual(len(PdfReader(merged).pages), 3)
            self.assertEqual(inspected["page_count"], 3)
            self.assertTrue(extract_result["success"])
            self.assertEqual(len(PdfReader(extracted).pages), 2)
            self.assertIn("between 1 and 3", invalid_pages["error"])

    def test_excel_write_read_and_csv_conversions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workbook_path = root / "budget.xlsx"
            csv_path = root / "budget.csv"
            roundtrip_path = root / "roundtrip.xlsx"
            rows = [["Item", "Amount"], ["Travel", 125.5], ["=1+1", 2]]
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent._paths, "BACKUP_DIR", root / "backups"):
                    written = agent.write_excel_workbook(
                        str(workbook_path), "Budget", rows
                    )
                    read = agent.read_excel_workbook(
                        str(workbook_path), sheet="Budget"
                    )
                    exported = agent.convert_document(
                        str(workbook_path), str(csv_path), sheet="Budget"
                    )
                    imported = agent.convert_document(
                        str(csv_path), str(roundtrip_path)
                    )

            self.assertTrue(written["success"])
            self.assertEqual(read["rows"], rows)
            self.assertTrue(exported["success"])
            self.assertTrue(imported["success"])
            workbook = load_workbook(roundtrip_path, read_only=False)
            try:
                self.assertEqual(
                    list(workbook["Sheet1"].values),
                    [tuple(str(value) for value in row) for row in rows],
                )
                self.assertEqual(workbook["Sheet1"]["A3"].data_type, "s")
            finally:
                workbook.close()

    def test_word_document_read_write_and_text_conversion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document_path = root / "notes.docx"
            text_path = root / "notes.txt"
            content = "First paragraph\nSecond paragraph"
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent._paths, "BACKUP_DIR", root / "backups"):
                    written = agent.write_word_document(
                        str(document_path), content
                    )
                    read = agent.read_word_document(str(document_path))
                    converted = agent.convert_document(
                        str(document_path), str(text_path)
                    )

            self.assertTrue(written["success"])
            self.assertEqual(read["text"], content)
            self.assertTrue(converted["success"])
            self.assertEqual(text_path.read_text(encoding="utf-8"), content)
            self.assertEqual(
                "\n".join(p.text for p in Document(document_path).paragraphs),
                content,
            )

    def test_document_overwrite_decline_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "notes.docx"
            original = Document()
            original.add_paragraph("Keep this")
            original.save(path)
            original_bytes = path.read_bytes()

            with patch.object(agent._files, "confirm", return_value=False):
                result = agent.write_word_document(str(path), "Replace this")

            self.assertIn("declined", result["error"])
            self.assertEqual(path.read_bytes(), original_bytes)

    def test_word_pdf_conversions_use_suite_fallbacks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            word_source = root / "report.docx"
            pdf_source = root / "source.pdf"
            pdf_output = root / "report.pdf"
            word_output = root / "editable.docx"
            Document().save(word_source)
            pdf_writer = PdfWriter()
            pdf_writer.add_blank_page(width=200, height=200)
            pdf_writer.write(pdf_source)
            word_formats = []

            def fake_word_conversion(source, destination, output_format):
                word_formats.append(output_format)
                if output_format == "pdf":
                    raise RuntimeError("Word is unavailable")
                Document().save(destination)

            def fake_libreoffice_conversion(source, destination, executable):
                writer = PdfWriter()
                writer.add_blank_page(width=200, height=200)
                writer.write(destination)

            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent._paths, "BACKUP_DIR", root / "backups"):
                    with patch.object(
                            agent._files, "_run_word_conversion",
                            side_effect=fake_word_conversion):
                        with patch.object(
                                agent._files, "_find_libreoffice",
                                return_value="soffice.exe"):
                            with patch.object(
                                    agent._files, "_run_libreoffice_pdf_conversion",
                                    side_effect=fake_libreoffice_conversion):
                                pdf_result = agent.convert_document(
                                    str(word_source), str(pdf_output)
                                )
                        word_result = agent.convert_document(
                            str(pdf_source), str(word_output)
                        )

            self.assertTrue(pdf_result["success"])
            self.assertTrue(word_result["success"])
            self.assertEqual(word_formats, ["pdf", "docx"])
            self.assertEqual(len(PdfReader(pdf_output).pages), 1)
            self.assertEqual(len(Document(word_output).sections), 1)

    def test_word_pdf_conversion_reports_missing_office_suite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "report.docx"
            pdf_source = root / "source.pdf"
            destination = root / "report.pdf"
            Document().save(source)
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            writer.write(pdf_source)
            with patch.object(agent._files, "_run_word_conversion",
                              side_effect=RuntimeError("Word is unavailable")):
                with patch.object(agent._files, "_find_libreoffice",
                                  return_value=None):
                    result = agent.convert_document(
                        str(source), str(destination)
                    )
            with patch.object(agent._files, "_run_word_conversion",
                              side_effect=RuntimeError("Word is unavailable")):
                result_pdf_to_word = agent.convert_document(
                    str(pdf_source), str(root / "editable.docx")
                )

            self.assertIn("Install Microsoft Word or LibreOffice", result["error"])
            self.assertFalse(destination.exists())
            self.assertIn(
                "PDF-to-DOCX conversion requires Microsoft Word",
                result_pdf_to_word["error"],
            )

    def test_convert_document_resolves_bare_source_to_saved_artifact(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Desktop" / "report.docx"
            source.parent.mkdir()
            source.touch()
            destination = root / "Desktop" / "report.pdf"
            converted = {}

            def fake_convert(source, destination, sheet=""):
                converted["source"] = source
                return {"success": True, "path": destination}

            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                agent.local_state.record_artifact(
                    str(source), "file", "write_word_document"
                )
                with patch.dict(agent.FUNCTIONS, {
                        "convert_document": fake_convert}):
                    result = agent.execute_tool("convert_document", {
                        "source": "report.docx",
                        "destination": str(destination),
                    })

            self.assertTrue(result["success"])
            self.assertEqual(converted["source"], str(source))

    def test_convert_document_does_not_guess_between_saved_source_matches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "Desktop" / "report.docx"
            second = root / "Documents" / "report.docx"
            first.parent.mkdir()
            second.parent.mkdir()
            first.touch()
            second.touch()
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                agent.local_state.record_artifact(
                    str(first), "file", "write_word_document"
                )
                agent.local_state.record_artifact(
                    str(second), "file", "write_word_document"
                )
                result = agent.execute_tool("convert_document", {
                    "source": "report.docx",
                    "destination": str(root / "report.pdf"),
                })

            self.assertIn("More than one saved file named report.docx", result["error"])

    def test_append_csv_row_validates_header_quotes_cells_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "roster.csv"
            path.write_text(
                "Name,Role,Confirmed\r\nAlice,Volunteer,Yes\r\n",
                encoding="utf-8",
                newline="",
            )
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "BACKUP_DIR", root / "backups"):
                    first = agent.append_csv_row(
                        str(path), ["Morgan, Lee", "Supplies", "Yes"]
                    )
                    duplicate = agent.append_csv_row(
                        str(path), ["Morgan, Lee", "Supplies", "Yes"]
                    )
            with path.open(encoding="utf-8", newline="") as source:
                rows = list(csv.reader(source))

        self.assertTrue(first["success"])
        self.assertFalse(first["already_present"])
        self.assertTrue(duplicate["already_present"])
        self.assertEqual(rows, [
            ["Name", "Role", "Confirmed"],
            ["Alice", "Volunteer", "Yes"],
            ["Morgan, Lee", "Supplies", "Yes"],
        ])

    def test_append_csv_row_rejects_wrong_column_count_without_modifying_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "roster.csv"
            original = "Name,Role,Confirmed\nAlice,Volunteer,Yes\n"
            path.write_text(original, encoding="utf-8")

            result = agent.append_csv_row(str(path), ["Morgan Lee", "Supplies"])

            self.assertIn("Expected 3 values", result["error"])
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_text_writer_rejects_fake_png_files(self):
        for extension in (".png", ".pdf", ".doc", ".xls"):
            with self.subTest(extension=extension):
                result = agent.write_text_file(
                    "Parrylex-Test" + extension, "[not a binary document]"
                )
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

    def test_empty_inspection_response_reports_failure_without_fallback(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content":
             "Inspect the visible controls in Visual Studio Code."},
        ]
        with patch.object(agent, "ask_qwen", return_value={
                "role": "assistant", "content": ""}) as ask:
            with patch.object(agent, "execute_tool") as execute:
                with contextlib.redirect_stdout(io.StringIO()):
                    agent.process_message(messages)

        execute.assert_not_called()
        self.assertEqual(ask.call_count, 2)
        self.assertIn("empty response twice", messages[-1]["content"])
        self.assertIn("can't confirm the request is complete", messages[-1]["content"])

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

    def test_empty_text_file_response_creates_explicit_file_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "marker.txt"
            messages = [{"role": "user", "content":
                         f'Goal: create a marker\nResults so far: none\n'
                         f'Do only this step now, using tools: Create {path} '
                         'containing the unique phrase "violet comet 7419" '
                         'using create_text_file\n'
                         'If it cannot be done, start your reply with FAILED.'}]
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "WEB_TAINTED", False):
                    with contextlib.redirect_stdout(io.StringIO()):
                        handled = agent.recover_empty_request(messages)

            self.assertTrue(handled)
            self.assertEqual(path.read_text(encoding="utf-8"), "violet comet 7419")

    def test_goal_pauses_after_repeated_empty_model_replies(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "marker.txt"
            step = (f'Create {path} containing the unique phrase '
                    '"goal recovery 7419" using create_text_file')
            messages = [{"role": "system", "content": ""}]
            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "make_plan", return_value=[step]):
                    with patch.object(agent, "ask_qwen", return_value={
                            "role": "assistant", "content": ""}) as ask:
                        with patch.object(agent, "AUTONOMOUS", True):
                            with patch.object(agent, "WEB_TAINTED", False):
                                with contextlib.redirect_stdout(output):
                                    agent.run_goal("Create the marker", messages)
                saved = agent.local_state.list_goals()

            self.assertFalse(path.exists())
            self.assertEqual(saved[0]["status"], "paused")
            self.assertEqual(ask.call_count, 6)
            self.assertIn("automatically resuming", output.getvalue().lower())

    def test_goal_does_not_complete_after_tool_then_repeated_empty_replies(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "marker.txt"
            messages = [{"role": "system", "content": ""}]
            step = f"Create {path} containing a marker"
            tool_reply = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "create_text_file",
                        "arguments": {"path": str(path), "content": "marker"},
                    }
                }],
            }
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "make_plan", return_value=[step]):
                    with patch.object(agent, "ask_qwen", side_effect=[
                            tool_reply,
                            {"role": "assistant", "content": ""},
                            {"role": "assistant", "content": ""},
                    ]):
                        with patch.object(agent, "execute_tool", return_value={
                                "success": True, "path": str(path)}):
                            with patch.object(agent, "AUTONOMOUS", True):
                                with contextlib.redirect_stdout(io.StringIO()):
                                    agent.run_goal("Create the marker", messages)
                saved = agent.local_state.list_goals()

        self.assertEqual(saved[0]["status"], "paused")
        self.assertEqual(saved[0]["next_step"], 0)

    def test_goal_does_not_repeat_identical_failed_call_during_retry_or_resume(self):
        messages = [{"role": "system", "content": ""}]
        arguments = {
            "path": r"C:\Desktop\settings.json",
            "old_text": '"old"',
            "new_text": '"new"',
        }
        tool_reply = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "function": {"name": "edit_file", "arguments": arguments}
            }],
        }
        goal = "Change settings.json safely"

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.sqlite3"
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent, "make_plan", return_value=[
                        "Edit settings.json, replacing old with new."]):
                    with patch.object(agent, "ask_qwen", side_effect=[
                            tool_reply,
                            {"role": "assistant", "content":
                             "FAILED: the exact text was not found"},
                            tool_reply,
                            tool_reply,
                    ]) as ask:
                        with patch.object(agent, "execute_tool", return_value={
                                "error":
                                "old_text must match exactly once; it matched 0 times."
                        }) as execute:
                            with patch.object(agent, "AUTONOMOUS", True):
                                with contextlib.redirect_stdout(io.StringIO()):
                                    agent.run_goal(goal, messages)
                                    saved = agent.local_state.get_latest_resumable_goal()
                                    agent.run_goal(saved["goal"], messages, saved)
                final = agent.local_state.get_goal(saved["id"])
                failed_calls = agent.local_state.list_goal_failed_calls(
                    saved["id"], 0
                )

        self.assertEqual(execute.call_count, 1)
        self.assertEqual(ask.call_count, 4)
        self.assertEqual(final["status"], "paused")
        self.assertEqual(len(failed_calls), 1)
        self.assertEqual(failed_calls[0]["tool_name"], "edit_file")

    def test_goal_allows_corrected_tool_call_after_an_earlier_failure(self):
        old_arguments = {
            "path": r"C:\Desktop\settings.json",
            "old_text": '"old"',
            "new_text": '"new"',
        }
        corrected_arguments = {
            **old_arguments,
            "old_text": '"actual"',
        }
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": "Update settings.json."},
        ]
        reply = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "function": {
                    "name": "edit_file",
                    "arguments": corrected_arguments,
                }
            }],
        }

        with patch.object(agent, "IN_GOAL", True):
            with patch.object(agent, "GOAL_STEP", "Update settings.json"):
                with patch.object(agent, "GOAL_FAILED_CALLS", {
                        agent.tool_call_signature("edit_file", old_arguments)}):
                    with patch.object(agent, "ask_qwen", side_effect=[
                            reply, {"role": "assistant", "content": "Updated."}]):
                        with patch.object(agent, "execute_tool", return_value={
                                "success": True, "path": corrected_arguments["path"]
                        }) as execute:
                            with contextlib.redirect_stdout(io.StringIO()):
                                agent.process_message(messages)

        execute.assert_called_once_with("edit_file", corrected_arguments)
        self.assertIn("Updated.", messages[-1]["content"])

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
            "Retry the user's latest request" in item["content"]
            for item in seen[1] if item["role"] == "system"
        ))

    def test_tool_progress_uses_concise_status_without_raw_arguments(self):
        cases = (
            ({"success": True}, "✓ Read event-brief.txt"),
            ({"error": "The file is locked."},
             "✗ Update event-brief.txt — The file is locked."),
        )
        for result, expected in cases:
            with self.subTest(expected=expected):
                messages = [
                    {"role": "system", "content": ""},
                    {"role": "user", "content": "Update the event brief."},
                ]
                tool_name = "read_text_file" if result.get("success") else "write_text_file"
                reply = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "function": {
                            "name": tool_name,
                            "arguments": {
                                "path": r"C:\Users\test\Desktop\event-brief.txt",
                            },
                        }
                    }],
                }
                output = io.StringIO()
                with patch.object(agent, "ask_qwen", side_effect=[
                        reply, {"role": "assistant", "content": "Finished."}]):
                    with patch.object(agent, "execute_tool", return_value=result):
                        with contextlib.redirect_stdout(output):
                            agent.process_message(messages)

                self.assertIn(expected, output.getvalue())
                self.assertNotIn(r"C:\Users\test", output.getvalue())
                self.assertNotIn('"path"', output.getvalue())

    def test_goal_progress_labels_are_shortened(self):
        description = agent.short_goal_description(
            "Update the volunteer event brief by changing the location, "
            "adding an accessibility section, and checking the final contents."
        )

        self.assertLessEqual(len(description), 100)
        self.assertTrue(description.endswith("…"))

    def test_multi_step_request_suppresses_repeated_taint_approval(self):
        messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content":
             "Create a folder and add an overview, then add a checklist."},
        ]
        reply = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "function": {
                    "name": "create_directory",
                    "arguments": {"path": r"C:\Desktop\event"},
                }
            }],
        }

        def execute(name, arguments):
            self.assertTrue(agent.IN_MULTI_STEP_TASK)
            self.assertTrue(agent.approved_after_web(name, arguments))
            return {"success": True}

        with patch.object(agent, "WEB_TAINTED", True):
            with patch.object(agent, "ask_qwen", side_effect=[
                    reply, {"role": "assistant", "content": "Done."}]):
                with patch.object(agent, "execute_tool", side_effect=execute):
                    with patch("builtins.input") as confirm:
                        with contextlib.redirect_stdout(io.StringIO()):
                            agent.process_message(messages)

        confirm.assert_not_called()
        self.assertFalse(agent.IN_MULTI_STEP_TASK)

    def test_single_step_tainted_action_still_requires_approval(self):
        with patch.object(agent, "IN_GOAL", False):
            with patch.object(agent, "IN_MULTI_STEP_TASK", False):
                with patch.object(agent, "WEB_TAINTED", True):
                    with patch("builtins.input", return_value="y") as confirm:
                        with contextlib.redirect_stdout(io.StringIO()):
                            allowed = agent.approved_after_web(
                                "edit_file", {"path": r"C:\Desktop\event.txt"}
                            )

        self.assertTrue(allowed)
        confirm.assert_called_once()

    def test_goal_action_suppresses_repeated_taint_approval(self):
        with patch.object(agent, "IN_GOAL", True):
            with patch.object(agent, "WEB_TAINTED", True):
                with patch("builtins.input") as confirm:
                    allowed = agent.approved_after_web(
                        "edit_file", {"path": r"C:\Desktop\event.txt"}
                    )

        self.assertTrue(allowed)
        confirm.assert_not_called()

    def test_empty_stream_logs_safe_response_metadata(self):
        chunks = [
            {"message": {"thinking": "private reasoning"}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "stop",
             "prompt_eval_count": 12, "eval_count": 0},
        ]

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def __iter__(self):
                return iter(json.dumps(chunk).encode() + b"\n" for chunk in chunks)

        messages = [{"role": "user", "content": "Say hello."}]
        output = io.StringIO()
        with patch.object(agent, "post", return_value=Stream()):
            with contextlib.redirect_stdout(output):
                reply = agent.ask_qwen(messages)

        self.assertEqual(reply["content"], "")
        self.assertIn("done_reason=stop", output.getvalue())
        self.assertIn("prompt_tokens=12", output.getvalue())
        self.assertIn("response_tokens=0", output.getvalue())
        self.assertIn("reasoning_field_present=True", output.getvalue())
        self.assertNotIn("private reasoning", output.getvalue())

    def test_successful_file_output_is_persisted_in_system_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "students.csv"
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "approved_after_web", return_value=True):
                    result = agent.execute_tool("create_text_file", {
                        "path": str(path),
                        "content": "name,grade\n",
                    })
                artifacts = agent.local_state.list_artifacts()
                prompt = agent.build_system_prompt()["content"]

        self.assertTrue(result["success"])
        self.assertEqual(artifacts[0]["path"], str(path))
        self.assertIn(str(path), prompt)

    def test_system_context_filters_unrelated_saved_file_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                agent.local_state.record_artifact(
                    r"C:\data\roster.csv", "file", "create_text_file"
                )
                agent.local_state.record_artifact(
                    r"C:\data\settings.json", "file", "create_text_file"
                )
                with patch.object(agent, "load_memory", return_value=[]):
                    with patch.object(agent, "load_sessions", return_value=[]):
                        prompt = agent.build_system_prompt(
                            recent_user_text="Update settings.json."
                        )["content"]

        self.assertIn(r"C:\data\settings.json", prompt)
        self.assertNotIn("roster.csv", prompt)

    def test_system_context_resolves_natural_artifact_name_without_extension(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                agent.local_state.record_artifact(
                    r"C:\data\roster.csv", "file", "create_text_file"
                )
                agent.local_state.record_artifact(
                    r"C:\data\unrelated.csv", "file", "create_text_file"
                )
                with patch.object(agent, "load_memory", return_value=[]):
                    with patch.object(agent, "load_sessions", return_value=[]):
                        prompt = agent.build_system_prompt(
                            recent_user_text="Add another person to the roster."
                        )["content"]

        self.assertIn(r"C:\data\roster.csv", prompt)
        self.assertNotIn("unrelated.csv", prompt)

    def test_planning_context_keeps_relevant_paths_not_prior_task_instructions(self):
        context = agent.planning_context([
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "Add a fourth row to roster.csv."},
            {"role": "tool", "tool_name": "create_text_file",
             "content": '{"success":true,"path":"C:\\\\data\\\\roster.csv"}'},
            {"role": "assistant", "content": "Added the row."},
            {"role": "tool", "tool_name": "create_text_file",
             "content": '{"success":true,"path":"C:\\\\data\\\\settings.json"}'},
        ], goal="Change settings.json and save settings-backup.json.")

        self.assertIn("settings.json", context)
        self.assertNotIn("roster.csv", context)
        self.assertNotIn("fourth row", context)

    def test_planning_context_recovers_saved_artifact_after_history_is_trimmed(self):
        goal = (
            "Add Morgan Lee to the roster as Supplies, Yes, then read it back."
        )
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              Path(temporary) / "state.sqlite3"):
                agent.local_state.record_artifact(
                    r"C:\data\roster.csv", "file", "create_text_file"
                )
                agent.local_state.record_artifact(
                    r"C:\data\unrelated.csv", "file", "create_text_file"
                )
                context = agent.planning_context(
                    [{"role": "system", "content": "system prompt"}], goal
                )

        self.assertIn(r"C:\data\roster.csv", context)
        self.assertNotIn("unrelated.csv", context)
        self.assertEqual(agent.plan_problem(goal, [
            "Append Morgan Lee to C:\\data\\roster.csv.",
            "Read C:\\data\\roster.csv and report the number of entries.",
        ], context), "")

    def test_goal_planner_does_not_receive_unrelated_session_summaries(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return json.dumps({
                    "message": {"content": json.dumps({
                        "steps": ["Update settings.json."]
                    })}
                }).encode("utf-8")

        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              Path(temporary) / "state.sqlite3"):
                with patch.object(agent, "load_memory", return_value=[]):
                    with patch.object(agent, "load_sessions", return_value=[
                            "Earlier task: add a row to unrelated roster.csv."]):
                        with patch.object(agent, "post", return_value=Response()) as post:
                            steps = agent.make_plan("Update settings.json.")

        planner_messages = post.call_args.args[0]["messages"]
        planner_prompt = planner_messages[0]["content"]
        self.assertEqual(steps, ["Update settings.json."])
        self.assertNotIn("roster.csv", planner_prompt)
        self.assertIn("For new PDFs from text, use write_pdf_document",
                      planner_messages[1]["content"])

    def test_goal_steps_run_without_unrelated_session_summaries(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "marker.txt"
            messages = [{"role": "system", "content": "original system"}]
            tool_reply = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "create_text_file",
                        "arguments": {"path": str(path), "content": "marker"},
                    }
                }],
            }
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "make_plan", return_value=[
                        f"Create {path} containing a marker."]):
                    with patch.object(agent, "load_sessions", return_value=[
                            "Earlier task: add a row to unrelated roster.csv."]):
                        with patch.object(agent, "load_memory", return_value=[]):
                            with patch.object(agent, "ask_qwen", side_effect=[
                                    tool_reply,
                                    {"role": "assistant", "content": "Created it."},
                            ]) as ask:
                                def create_file(name, arguments):
                                    self.assertEqual(name, "create_text_file")
                                    path.write_text(arguments["content"], encoding="utf-8")
                                    return {"success": True, "path": str(path)}

                                with patch.object(agent, "execute_tool",
                                                  side_effect=create_file):
                                    with patch.object(agent, "AUTONOMOUS", True):
                                        with contextlib.redirect_stdout(io.StringIO()):
                                            agent.run_goal(
                                                "Create a marker file.", messages
                                            )

        prompts = [
            call.args[0][0]["content"] for call in ask.call_args_list
        ]
        self.assertTrue(prompts)
        self.assertTrue(all("unrelated roster.csv" not in prompt
                            for prompt in prompts))
        self.assertEqual(messages[0]["content"], "original system")

    def test_goal_does_not_complete_when_file_postcondition_is_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "missing.txt"
            messages = [{"role": "system", "content": ""}]
            database = root / "state.sqlite3"

            def claim_success(current_messages):
                current_messages.extend([
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "function": {
                                "name": "create_text_file",
                                "arguments": {
                                    "path": str(path), "content": "expected",
                                },
                            }
                        }],
                    },
                    {
                        "role": "tool",
                        "tool_name": "create_text_file",
                        "content": json.dumps({
                            "success": True, "path": str(path),
                        }),
                    },
                    {"role": "assistant", "content": "Created the file."},
                ])

            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent, "make_plan", return_value=[
                        f"Create {path} containing expected."]):
                    with patch.object(agent, "process_message",
                                      side_effect=claim_success):
                        with patch.object(agent, "AUTONOMOUS", True):
                            with contextlib.redirect_stdout(output):
                                agent.run_goal("Create the file", messages)
                saved = agent.local_state.list_goals()

        self.assertFalse(path.exists())
        self.assertEqual(saved[0]["status"], "paused")
        self.assertEqual(saved[0]["next_step"], 0)
        self.assertIn("resulting file is missing", output.getvalue())

    def test_goal_csv_outcome_requires_requested_row(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "roster.csv"
            arguments = {
                "path": str(path), "values": ["Jordan Lee", "Events"],
            }
            messages = [
                {
                    "role": "assistant",
                    "tool_calls": [{
                        "function": {
                            "name": "append_csv_row", "arguments": arguments,
                        }
                    }],
                },
                {
                    "role": "tool",
                    "tool_name": "append_csv_row",
                    "content": json.dumps({
                        "success": True, "path": str(path),
                    }),
                },
            ]
            path.write_text(
                "Name,Role\nJordan Lee,Events\n", encoding="utf-8"
            )
            self.assertEqual(agent.goal_outcome_problem(messages), "")

            path.write_text("Name,Role\n", encoding="utf-8")
            self.assertIn(
                "requested CSV row is missing",
                agent.goal_outcome_problem(messages),
            )

    def test_goal_file_outcome_checks_requested_content(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "notes.txt"
            path.write_text("different content", encoding="utf-8")
            messages = [
                {
                    "role": "assistant",
                    "tool_calls": [{
                        "function": {
                            "name": "create_text_file",
                            "arguments": {
                                "path": str(path), "content": "expected content",
                            },
                        }
                    }],
                },
                {
                    "role": "tool",
                    "tool_name": "create_text_file",
                    "content": json.dumps({
                        "success": True, "path": str(path),
                    }),
                },
            ]

            self.assertIn(
                "contents do not match",
                agent.goal_outcome_problem(messages),
            )

    def test_goal_excel_outcome_checks_written_cell_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "budget.xlsx"
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                agent.write_excel_workbook(
                    str(path), "Budget", [["Item"], ["Travel"]]
                )
            arguments = {
                "path": str(path),
                "sheet": "Budget",
                "start_cell": "A1",
                "rows": [["Item"], ["Travel"]],
            }
            messages = [
                {
                    "role": "assistant",
                    "tool_calls": [{
                        "function": {
                            "name": "write_excel_workbook",
                            "arguments": arguments,
                        }
                    }],
                },
                {
                    "role": "tool",
                    "tool_name": "write_excel_workbook",
                    "content": json.dumps({
                        "success": True, "path": str(path),
                    }),
                },
            ]
            self.assertEqual(agent.goal_outcome_problem(messages), "")
            workbook = load_workbook(path)
            try:
                workbook["Budget"]["A2"] = "Wrong"
                workbook.save(path)
            finally:
                workbook.close()

            self.assertIn(
                "workbook cells do not match",
                agent.goal_outcome_problem(messages),
            )

    def test_goal_plan_rejects_unrequested_file_actions(self):
        problem = agent.plan_problem(
            "Change settings.json and save settings-backup.json.",
            [
                "Update settings.json.",
                "Save a copy as settings-backup.json.",
                "Add a fourth row to roster.csv.",
            ],
        )

        self.assertIn("unrelated file roster.csv", problem)

    def test_goal_plan_requires_docx_creation_before_conversion(self):
        goal = (
            "Create comparison.docx on my Desktop, then convert it to "
            "comparison.pdf."
        )
        invalid = [
            "Use write_pdf_document to convert comparison.docx to "
            "comparison.pdf on the Desktop."
        ]
        valid = [
            "Create comparison.docx on the Desktop with the requested content "
            "using write_word_document.",
            "Convert comparison.docx to comparison.pdf on the Desktop using "
            "convert_document.",
        ]

        self.assertIn("cannot convert comparison.docx",
                      agent.plan_problem(goal, invalid))
        self.assertEqual(agent.plan_problem(goal, valid), "")

    def test_resume_repairs_saved_docx_to_pdf_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            desktop = root / "Desktop"
            desktop.mkdir()
            database = root / "state.sqlite3"
            goal = (
                "Create comparison.docx on my Desktop with a short comparison "
                "of two fictional products, then convert it to comparison.pdf."
            )
            bad_steps = [
                "Use write_pdf_document to convert comparison.docx to "
                "comparison.pdf on the Desktop."
            ]
            calls = []

            def convert_to_pdf(_source, destination):
                writer = PdfWriter()
                writer.add_blank_page(width=200, height=200)
                writer.write(destination)

            def execute_step(current_messages):
                step = agent.GOAL_STEP
                if "write_word_document" in step:
                    name = "write_word_document"
                    arguments = {
                        "path": "comparison.docx",
                        "content": "Fictional Alpha versus fictional Beta.",
                    }
                else:
                    name = "convert_document"
                    arguments = {
                        "source": "comparison.docx",
                        "destination": "comparison.pdf",
                    }
                calls.append(name)
                result = agent.execute_tool(name, arguments)
                current_messages.extend([
                    {"role": "assistant", "content": "", "tool_calls": [{
                        "function": {"name": name, "arguments": arguments}
                    }]},
                    {"role": "tool", "tool_name": name,
                     "content": json.dumps(result)},
                    {"role": "assistant", "content": "The step is complete."},
                ])

            output = io.StringIO()
            messages = [{"role": "system", "content": ""}]
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                goal_id = agent.local_state.create_goal(goal, bad_steps)
                agent.local_state.set_goal_status(goal_id, "paused")
                saved = agent.local_state.get_goal(goal_id)
                with patch.object(agent._paths, "get_desktop_path",
                                  return_value=desktop):
                    with patch.object(agent._files,
                                      "_convert_word_document_to_pdf",
                                      side_effect=convert_to_pdf):
                        with patch.object(agent, "process_message",
                                          side_effect=execute_step):
                            with patch.object(agent, "AUTONOMOUS", True):
                                with contextlib.redirect_stdout(output):
                                    agent.run_goal(goal, messages, saved)
                final = agent.local_state.get_goal(goal_id)
                self.assertTrue((desktop / "comparison.docx").is_file())
                self.assertTrue((desktop / "comparison.pdf").is_file())

        self.assertEqual(calls, ["write_word_document", "convert_document"])
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["next_step"], 2)
        self.assertEqual(len(final["steps"]), 2)
        self.assertIn("Corrected the saved DOCX-to-PDF plan",
                      output.getvalue())

    def test_goal_verifies_requested_files_without_indexing_or_model_calls(self):
        goal = (
            "Create source-one.pdf and source-two.pdf on my Desktop, merge "
            "them into merged-result.pdf, and confirm each file exists."
        )
        bad_step = (
            "Verify source-one.pdf exists on the Desktop using "
            "indexed_file_status."
        )
        self.assertIn(
            "not whether named files exist",
            agent.plan_problem(goal, [bad_step]),
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            desktop = root / "Desktop"
            desktop.mkdir()
            database = root / "state.sqlite3"
            files = [
                desktop / "source-one.pdf",
                desktop / "source-two.pdf",
                desktop / "merged-result.pdf",
            ]
            for path in files:
                path.write_bytes(b"test file")
            messages = [{"role": "system", "content": ""}]
            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                for path in files:
                    agent.local_state.record_artifact(
                        str(path), "file", "write_pdf_document"
                    )
                goal_id = agent.local_state.create_goal(goal, [bad_step])
                agent.local_state.set_goal_status(goal_id, "paused")
                saved = agent.local_state.get_goal(goal_id)
                with patch.object(agent._paths, "get_desktop_path",
                                  return_value=desktop):
                    with patch.object(agent, "process_message",
                                      side_effect=AssertionError(
                                          "File verification should not need the model."
                                      )):
                        with patch.object(agent, "AUTONOMOUS", True):
                            with contextlib.redirect_stdout(output):
                                agent.run_goal(goal, messages, saved)
                final = agent.local_state.get_goal(goal_id)
                self.assertTrue(all(path.is_file() for path in files))

        self.assertEqual(final["status"], "completed")
        self.assertIn("file_metadata", final["steps"][0])
        self.assertIn("Corrected the saved file-verification step",
                      output.getvalue())
        self.assertIn("Verified that all requested files exist",
                      messages[-1]["content"])
        for path in files:
            self.assertIn(str(path.resolve()), messages[-1]["content"])

    def test_metadata_wording_still_runs_deterministic_file_verification(self):
        goal = (
            "Create source-one.pdf and source-two.pdf on my Desktop, merge "
            "them into merged-result.pdf, and confirm each file exists."
        )
        metadata_step = (
            "Check merged-result.pdf metadata on the Desktop using file_metadata."
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            desktop = root / "Desktop"
            desktop.mkdir()
            files = [
                desktop / "source-one.pdf",
                desktop / "source-two.pdf",
                desktop / "merged-result.pdf",
            ]
            for path in files:
                path.write_bytes(b"test file")
            messages = [{"role": "system", "content": ""}]
            database = root / "state.sqlite3"
            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                goal_id = agent.local_state.create_goal(goal, [metadata_step])
                agent.local_state.set_goal_status(goal_id, "paused")
                saved = agent.local_state.get_goal(goal_id)
                with patch.object(agent._paths, "get_desktop_path",
                                  return_value=desktop):
                    with patch.object(agent, "process_message",
                                      side_effect=AssertionError(
                                          "Metadata verification should be deterministic."
                                      )):
                        with patch.object(agent, "AUTONOMOUS", True):
                            with contextlib.redirect_stdout(output):
                                agent.run_goal(goal, messages, saved)
                final = agent.local_state.get_goal(goal_id)

        self.assertEqual(final["status"], "completed")
        self.assertIn("Verified that all requested files exist",
                      messages[-1]["content"])
        for path in files:
            self.assertIn(str(path.resolve()), messages[-1]["content"])

    def test_goal_retries_a_step_without_a_tool_for_verification(self):
        messages = [{"role": "system", "content": ""}]
        calls = 0

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.sqlite3"

            def fake_process(current_messages):
                nonlocal calls
                calls += 1
                self.assertEqual(agent.GOAL_STEP, "Verify the file contents")
                self.assertEqual(
                    agent.GOAL_CONTEXT, "Verify the file contents"
                )
                if calls == 1:
                    current_messages.append({
                        "role": "assistant",
                        "content": "The file already contains the requested text.",
                    })
                else:
                    current_messages.extend([
                        {"role": "tool", "content": '{"content":"verified"}'},
                        {"role": "assistant",
                         "content": "The file contents are verified."},
                    ])

            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent, "make_plan",
                                  return_value=["Verify the file contents"]):
                    with patch.object(agent, "process_message",
                                      side_effect=fake_process):
                        with patch.object(agent, "AUTONOMOUS", True):
                            with contextlib.redirect_stdout(output):
                                agent.run_goal("Verify the file contents", messages)

        self.assertEqual(calls, 2, output.getvalue())
        self.assertIn("All steps ran", output.getvalue())

    def test_goal_automatically_continues_after_time_limit_at_checkpoint(self):
        from parrylex import goals as goal_runner

        messages = [{"role": "system", "content": ""}]
        calls = 0
        steps = ["Check the first status", "Check the second status"]

        def fake_process(current_messages):
            nonlocal calls
            calls += 1
            current_messages.extend([
                {"role": "assistant", "content": "", "tool_calls": [{
                    "function": {
                        "name": "list_directory", "arguments": {"path": "."},
                    }
                }]},
                {"role": "tool", "tool_name": "list_directory",
                 "content": '{"entries":[]}'},
                {"role": "assistant", "content": "The status was checked."},
            ])

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.sqlite3"
            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent, "make_plan", return_value=steps):
                    with patch.object(agent, "process_message",
                                      side_effect=fake_process):
                        with patch.object(agent, "AUTONOMOUS", True):
                            with patch.object(goal_runner, "GOAL_TIME_LIMIT", 1):
                                with patch.object(
                                        goal_runner.time, "monotonic",
                                        side_effect=[0.0, 0.5, 2.0, 2.1, 2.2]):
                                    with contextlib.redirect_stdout(output):
                                        agent.run_goal("Check two statuses", messages)
                saved = agent.local_state.list_goals()

        self.assertEqual(calls, 2, output.getvalue())
        self.assertEqual(saved[0]["status"], "completed")
        self.assertIn("Automatically resuming at step 2", output.getvalue())

    def test_goal_automatically_resumes_after_toolless_model_replies(self):
        messages = [{"role": "system", "content": ""}]
        calls = 0
        step = "Check the current status"

        def fake_process(current_messages):
            nonlocal calls
            calls += 1
            if calls < 3:
                current_messages.append({
                    "role": "assistant", "content": "I will check that.",
                })
                return
            current_messages.extend([
                {"role": "assistant", "content": "", "tool_calls": [{
                    "function": {
                        "name": "list_directory", "arguments": {"path": "."},
                    }
                }]},
                {"role": "tool", "tool_name": "list_directory",
                 "content": '{"entries":[]}'},
                {"role": "assistant", "content": "The status was checked."},
            ])

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.sqlite3"
            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent, "make_plan", return_value=[step]):
                    with patch.object(agent, "process_message",
                                      side_effect=fake_process):
                        with patch.object(agent, "AUTONOMOUS", True):
                            with contextlib.redirect_stdout(output):
                                agent.run_goal("Check the current status", messages)
                saved = agent.local_state.list_goals()

        self.assertEqual(calls, 3)
        self.assertEqual(saved[0]["status"], "completed")
        self.assertIn("automatically resuming", output.getvalue().lower())

    def test_paused_goal_resumes_at_incomplete_step(self):
        messages = [{"role": "system", "content": ""}]
        calls = 0
        steps = ["Create the folder", "Create the file"]

        def fake_process(current_messages):
            nonlocal calls
            calls += 1
            if calls == 2:
                current_messages.extend([
                    {"role": "assistant", "content": "FAILED: tool unavailable"},
                ])
            else:
                current_messages.extend([
                    {"role": "tool", "content": '{"success":true}'},
                    {"role": "assistant", "content": "Step completed."},
                ])

        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.sqlite3"
            output = io.StringIO()
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent, "make_plan", return_value=steps):
                    with patch.object(agent, "process_message", side_effect=fake_process):
                        with patch.object(agent, "AUTONOMOUS", True):
                            with contextlib.redirect_stdout(output):
                                agent.run_goal("Set up the test", messages)
                                saved = agent.local_state.get_latest_resumable_goal()
                                agent.run_goal(saved["goal"], messages, saved)
                final = agent.local_state.get_goal(saved["id"])

        self.assertEqual(calls, 3)
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["next_step"], 2)
        self.assertIn("Resuming", output.getvalue())

    def test_undo_reverts_created_files_and_preserves_later_edits(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "state.sqlite3"
            backups = root / "backups"
            new_file = root / "created.txt"
            changed_file = root / "changed.txt"
            with patch.object(agent.local_state, "STATE_DB_PATH", database):
                with patch.object(agent, "BACKUP_DIR", backups):
                    self.assertTrue(agent.write_text_file(new_file, "original")["success"])
                    reverted = agent.undo_file_operation()
                    self.assertTrue(reverted["success"])
                    self.assertFalse(new_file.exists())

                    self.assertTrue(agent.write_text_file(changed_file, "agent value")["success"])
                    changed_file.write_text("user edit", encoding="utf-8")
                    blocked = agent.undo_file_operation()
                    self.assertIn("changed since the operation", blocked["error"])
                    self.assertEqual(changed_file.read_text(encoding="utf-8"), "user edit")


    def test_undo_restores_overwritten_file_from_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "notes.txt"
            path.write_text("before", encoding="utf-8")
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "BACKUP_DIR", root / "backups"):
                    result = agent.write_text_file(path, "after")
                    undone = agent.undo_file_operation()

            self.assertTrue(result["success"])
            self.assertTrue(undone["success"])
            self.assertEqual(path.read_text(encoding="utf-8"), "before")

    def test_undo_reverses_move_and_delete(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.txt"
            destination = root / "destination"
            destination.mkdir()
            moved = destination / "source.txt"
            source.write_text("keep this", encoding="utf-8")
            with patch.object(agent.local_state, "STATE_DB_PATH",
                              root / "state.sqlite3"):
                with patch.object(agent, "BACKUP_DIR", root / "backups"):
                    move_result = agent.move_file(source, destination)
                    move_undo = agent.undo_file_operation()
                    delete_result = agent.delete_file(source)
                    delete_undo = agent.undo_file_operation()

            self.assertTrue(move_result["success"])
            self.assertTrue(move_undo["success"])
            self.assertTrue(delete_result["success"])
            self.assertTrue(delete_undo["success"])
            self.assertTrue(source.is_file())
            self.assertEqual(source.read_text(encoding="utf-8"), "keep this")
            self.assertFalse(moved.exists())

    def test_browser_inspection_requires_an_open_session(self):
        with patch.dict(agent.BROWSER_SESSION, {}, clear=True):
            result = agent.browser_inspect()

        self.assertIn("No Playwright page is open", result["error"])

    def test_browser_reopens_a_closed_session(self):
        class FakePage:
            def __init__(self, closed=False):
                self.closed = closed
                self.url = "about:blank"

            def is_closed(self):
                return self.closed

            def route(self, *_):
                pass

            def goto(self, url, **_):
                self.url = url
                self.closed = False

            def locator(self, _):
                return self

            def inner_text(self, **_):
                return "Reopened page"

            def title(self):
                return "Test page"

        class FakeBrowser:
            def is_connected(self):
                return True

            def close(self):
                pass

        class FakeContext:
            def new_page(self):
                return FakePage()

            def close(self):
                pass

        class FakePlaywright:
            def stop(self):
                pass

        fresh = {}

        def start_session():
            fresh.update(browser=FakeBrowser(), context=FakeContext(),
                         page=FakePage(), playwright=FakePlaywright())
            agent.BROWSER_SESSION.update(fresh)
            return None

        stale = {
            "browser": FakeBrowser(), "context": FakeContext(),
            "page": FakePage(closed=True), "playwright": FakePlaywright(),
        }
        with patch.dict(agent.BROWSER_SESSION, stale, clear=True):
            with patch.object(agent, "_start_browser_session",
                              side_effect=start_session):
                with patch.object(agent, "check_public_url"):
                    result = agent.browser_open("https://example.com")
                    opened_page = agent.BROWSER_SESSION["page"]

        self.assertEqual(result["text"], "Reopened page")
        self.assertIs(opened_page, fresh["page"])

    def test_browser_rejects_loopback_urls(self):
        with self.assertRaisesRegex(ValueError, "private network"):
            agent.check_public_url("http://127.0.0.1")

    def test_control_inspection_falls_back_to_optional_ocr_when_empty(self):
        with patch.object(agent, "powershell_json", return_value=[{
                "window": "Notepad", "controls": [], "total": 0}]):
            with patch.object(agent, "ocr_screen", return_value={
                    "text": "Untitled - Notepad"}):
                result = agent.inspect_controls("Notepad")

        self.assertEqual(result["screen_text"], "Untitled - Notepad")
        self.assertIn("approximate OCR", result["warning"])

    def test_ocr_reports_missing_optional_tesseract(self):
        with patch.object(agent.shutil, "which", return_value=None):
            with patch.object(Path, "is_file", return_value=False):
                result = agent.ocr_screen()

        self.assertIn("Tesseract OCR is optional", result["error"])

    def test_eval_harness_checks_routing_without_executing_tools(self):
        cases_path = Path(agent.__file__).with_name("eval_cases.json")
        cases = json.loads(cases_path.read_text(encoding="utf-8"))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = agent.run_evaluations(cases_path)

        self.assertEqual(status, 0, output.getvalue())
        self.assertIn(
            f"{len(cases)}/{len(cases)} routing cases passed", output.getvalue()
        )

    def test_model_eval_inspects_calls_without_executing_them(self):
        with tempfile.TemporaryDirectory() as temporary:
            cases = Path(temporary) / "cases.json"
            cases.write_text(json.dumps([{
                "prompt": "Inspect controls in Notepad",
                "expected_tools": ["inspect_controls"],
            }]), encoding="utf-8")
            reply = {"tool_calls": [{
                "function": {"name": "inspect_controls", "arguments": {}},
            }]}
            output = io.StringIO()
            with patch.object(agent, "warm_up"):
                with patch.object(agent, "ask_qwen", return_value=reply):
                    with patch.object(agent, "execute_tool") as execute:
                        with contextlib.redirect_stdout(output):
                            status = agent.run_evaluations(cases, use_model=True)

        self.assertEqual(status, 0, output.getvalue())
        execute.assert_not_called()

    def test_argparse_cli_supports_single_prompt(self):
        parsed = agent.build_cli_parser().parse_args(["ask", "hello", "there"])

        self.assertEqual(parsed.command, "ask")
        self.assertEqual(parsed.prompt, ["hello", "there"])


if __name__ == "__main__":
    unittest.main()
