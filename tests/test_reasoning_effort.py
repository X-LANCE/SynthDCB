"""Verify the optional agent effort without sending requests to a provider."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.cli import evaluate_dataset as cli
from src.evaluation.agent_factory import create_agent
from src.evaluation.execution import batch
from src.utils.llm import LLM_CONFIGS, call_llm_api


def make_case():
    case = batch.DatasetCase("style_task", Path("tasks/style_task"), Path("world"), Path("domain"))
    case.__dict__["_task"] = {
        "task_id": case.task_id,
        "instruction": "Default instruction",
        "meta": {"task_family": "control", "task_subtype": "single"},
        "instruction_variants": [
            ["template", "direct", "Template 1"],
            ["llm", "direct", "Direct"],
            ["llm", "conversational", "Conversation 1"],
            ["template", "direct", "Template 2"],
            ["llm", "polite", "Polite"],
            ["llm", "conversational", "Conversation 2"],
        ],
    }
    case.__dict__["_target"] = {"expected_reports": [], "expected_memory_mutations": []}
    return case


class ReasoningEffortTests(unittest.TestCase):
    def test_agent_and_completion_requests(self):
        raw = {"model": "unit", "output_text": "ok",
               "choices": [{"message": {"content": "ok"}}]}
        for protocol in ("chat", "responses"):
            for effort in (None, "none", "high"):
                stage = {"server": "openai", "api_protocol": protocol, "model": "unit"}
                with self.subTest(protocol=protocol, effort=effort), patch.dict(
                    LLM_CONFIGS, {"eval": stage, "default": stage}
                ), patch("src.utils.llm.llm_caller.requests.post") as post:
                    post.return_value.json.return_value = raw
                    call_llm_api("system", "test", reasoning_effort=effort)
                    requests = [post.call_args.kwargs["json"]]
                    client = Mock()
                    create = client.responses.create if protocol == "responses" else client.chat.completions.create
                    create.return_value.model_dump.return_value = raw
                    for strategy in ("react", "toolcall"):
                        agent = create_agent(client=client, agent_strategy=strategy,
                                             reasoning_effort=effort, record_requests=True)
                        agent.io.call({}, turn_index=1, strategy=strategy, tool_count=0)
                        requests.append(create.call_args.kwargs)
                        self.assertEqual(agent.audit_records[0]["wire"][0]["request"], requests[-1])
                    for request in requests:
                        if effort is None:
                            self.assertNotIn("reasoning_effort", request)
                            self.assertNotIn("reasoning", request)
                        elif protocol == "chat":
                            self.assertEqual(request["reasoning_effort"], effort)
                            self.assertNotIn("reasoning", request)
                        else:
                            self.assertEqual(request["reasoning"], {"effort": effort})
                            self.assertNotIn("reasoning_effort", request)

    def test_cli_and_checkpoint(self):
        with TemporaryDirectory() as folder, patch.object(cli, "resolve_dataset_input", return_value=[make_case()]), \
                patch.object(batch, "create_openai_client", return_value=object()), \
                patch.object(batch, "_prepare_dataset") as deploy, redirect_stdout(StringIO()):
            deploy.return_value.prepare_case.side_effect = ValueError("offline")
            args = ["run", "--model", "unit", "--task_path", "offline", "--samples_per_task", "1",
                    "--result_path", folder]
            self.assertIsNone(cli.parse_args(args).reasoning_effort)
            for flag in ("--reasoning_effort", "--reasoning-effort"):
                self.assertEqual(cli._run(cli.parse_args(args + [flag, "high"])), 2)
            config = json.loads((Path(folder) / "models/unit/config.json").read_text())
            self.assertEqual(config["agent"]["reasoning_effort"], "high")
            for judge in ("memory_judge", "report_judge"):
                self.assertNotIn("reasoning_effort", config[judge])
            with self.assertRaisesRegex(ValueError, "reasoning effort"):
                cli._run(cli.parse_args(args))
