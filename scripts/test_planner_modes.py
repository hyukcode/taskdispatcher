"""运行：python3 -m unittest discover -s scripts -p test_planner_modes.py"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tasker import planner
from tasker.config import Config, load_config
from tasker.llm import LLMError

VALID = json.dumps({"tasks": [{"id": "t1", "description": "实现搜索", "acceptance": "测试通过"}]})


class PlannerModesTest(unittest.TestCase):
    def run_plan(self, replies, mode="single"):
        cfg = Config()
        cfg.dispatch.planning_mode = mode
        with patch.object(planner, "_auto_match_template", return_value=None), patch.object(
            planner, "chat", side_effect=replies
        ) as chat:
            plan = planner.plan_with_llm("实现搜索", cfg, lambda e: None)
        return plan, chat

    def test_default_single_call(self):
        plan, chat = self.run_plan([VALID])
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(len(plan.tasks), 1)

    def test_repair_invalid_json_and_dependencies(self):
        for invalid in ("not json", '{"tasks": []}', json.dumps({"tasks": [
            {"id": "t1", "description": "test", "depends_on": ["missing"]}]})):
            with self.subTest(invalid=invalid):
                plan, chat = self.run_plan([invalid, VALID])
                self.assertEqual(chat.call_count, 2)
                self.assertEqual(len(plan.tasks), 1)
                self.assertIn("本地校验失败", chat.call_args.args[1][-1]["content"])

    def test_repair_is_bounded(self):
        with self.assertRaisesRegex(LLMError, "修正后"):
            self.run_plan(['{"tasks": []}'] * 2)

    def test_request_error_is_not_repaired(self):
        with patch.object(planner, "chat", side_effect=LLMError("network")) as chat:
            with self.assertRaisesRegex(LLMError, "network"):
                planner.plan_with_single_pass("test", Config(), lambda e: None)
            self.assertEqual(chat.call_count, 1)

    def test_react_retains_three_calls(self):
        _, chat = self.run_plan([VALID] * 3, "react")
        self.assertEqual(chat.call_count, 3)

    def test_configuration(self):
        self.assertEqual(Config().dispatch.planning_mode, "single")
        self.assertEqual(load_config(overrides={"dispatch": {"planning_mode": "react"}}).dispatch.planning_mode, "react")
        with self.assertRaisesRegex(ValueError, "planning_mode"):
            load_config(overrides={"dispatch": {"planning_mode": "invalid"}})

    def test_template_still_uses_one_call(self):
        template = {"suggested_tasks": [{"id": "t1", "title": "test", "description": "test"}]}
        with patch.object(planner, "chat", return_value=VALID) as chat:
            plan = planner.plan_with_llm("test", Config(), lambda e: None, template=template)
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(plan.tasks[0].description, "test")
