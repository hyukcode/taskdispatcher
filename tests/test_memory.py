import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tasker.config import Config, load_config
from tasker.memory import summarize_output
from tasker.models import SubTask, TaskRun, task_run_from_dict, task_run_to_dict
from tasker.llm import LLMError
from tasker.session import SessionStore
from tasker.models import Session


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config()
        self.run = TaskRun(SubTask('a', '分析', '分析代码'), status='success', output='原文' * 5000)

    @patch('tasker.memory.check_key', return_value=(True, ''))
    @patch('tasker.memory.chat', return_value='结论、文件路径和测试证据')
    def test_summary_survives_reload_without_losing_original(self, chat, key):
        original = self.run.output
        summarize_output(self.run, self.cfg)
        with tempfile.TemporaryDirectory() as directory:
            store = SessionStore(base_dir=directory)
            store.save(Session(session_id='example', task_runs={'a': task_run_to_dict(self.run)}))
            restored = task_run_from_dict(store.load('example').task_runs['a'])
        summarize_output(restored, self.cfg)
        self.assertEqual(restored.output, original)
        self.assertEqual(restored.output_summary, '结论、文件路径和测试证据')
        chat.assert_called_once()

    @patch('tasker.memory.check_key', return_value=(True, ''))
    @patch('tasker.memory.chat', side_effect=LLMError('offline'))
    def test_failure_falls_back_and_is_not_retried(self, chat, key):
        summarize_output(self.run, self.cfg)
        summarize_output(self.run, self.cfg)
        self.assertEqual(self.run.output_summary, '')
        self.assertEqual(len(self.run.output), 10000)
        chat.assert_called_once()

    @patch('tasker.memory.chat')
    def test_short_disabled_and_failed_outputs_skip_model(self, chat):
        self.cfg.runtime.summarize_outputs = False
        summarize_output(self.run, self.cfg)
        self.cfg.runtime.summarize_outputs = True
        self.run.status = 'failed'
        summarize_output(self.run, self.cfg)
        self.run.status = 'success'
        self.run.output = 'short'
        summarize_output(self.run, self.cfg)
        chat.assert_not_called()

    def test_downstream_prompt_uses_saved_summary(self):
        from tasker.graph_executor import GraphExecutor
        from tasker.models import CompiledGraph, GraphEdge
        downstream = SubTask('b', '实现', '完成实现')
        self.run.output_summary = '检查文件 src/example.py，测试已通过'
        graph = CompiledGraph(nodes=[self.run.task, downstream], edges=[GraphEdge('a', 'b')], entry='a')
        with tempfile.TemporaryDirectory() as directory:
            executor = GraphExecutor(self.cfg, graph, None, workdir=directory,
                                     resume_runs={'a': task_run_to_dict(self.run)})
            executor._restore_successful_runs()
            prompt = executor._prompt_for(downstream)
        self.assertIn(self.run.output_summary, prompt)
        self.assertNotIn('原文', prompt)

    def test_legacy_snapshot_and_config(self):
        restored = task_run_from_dict({'task': {'id': 'a', 'title': 't', 'description': 'd'}, 'output': 'old'})
        self.assertEqual(restored.output_summary, '')
        self.assertFalse(restored.summary_attempted)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            path.write_text('{"runtime": {"summarize_outputs": false}}')
            self.assertFalse(load_config(path).runtime.summarize_outputs)

    @patch('tasker.memory.check_key', return_value=(True, ''))
    @patch('tasker.memory.chat', return_value='s' * 5000)
    def test_request_and_summary_are_bounded(self, chat, key):
        self.run.output = 'x' * 100000
        summarize_output(self.run, self.cfg)
        self.assertEqual(len(self.run.output_summary), 1500)
        self.assertLess(len(chat.call_args.args[1][0]['content']), 33000)
        self.assertLessEqual(chat.call_args.args[0].timeout, 30)


if __name__ == '__main__':
    unittest.main()
