import unittest
from tasker.config import RuntimeConfig
from tasker.context import ContextManager, fair


class BudgetTests(unittest.TestCase):
    def test_compaction(self):
        manager = ContextManager(RuntimeConfig(max_context_chars=240, max_dependency_chars=100))
        prompt = manager.compose(["goal", "accept"], ["x"*500], [("a", "A"*900), ("b", "B"*900)], {}, "retry")
        for item in ("goal", "accept", "retry", "[依赖 a]", "[依赖 b]"):
            self.assertIn(item, prompt)
        self.assertLessEqual(len(prompt), 240)

    def test_unicode(self):
        for limit in range(1, 100):
            manager = ContextManager(RuntimeConfig(max_context_tokens=limit))
            self.assertLessEqual(len(manager.compose(["目标"], ["中文"*80], [], {}, "").encode()), limit)
            self.assertLessEqual(len(fair(["a","b","c"], limit)), limit)


class SummaryTests(unittest.TestCase):
    def test_dialogue(self):
        from tasker.context import summarize_run
        from tasker.models import TaskRun, SubTask, Event
        run = TaskRun(SubTask("a","t","d"), output="done")
        run.events = [Event("user_message","codex","不改接口"), Event("text","codex","x"*5000+"\n决策: sqlite\n"+"y"*5000), Event("thinking","codex","private")]
        result = summarize_run(run)
        self.assertIn("不改接口", result)
        self.assertIn("sqlite", result)
        self.assertNotIn("private", result)
        self.assertLessEqual(len(result), 1500)

    def test_rolling(self):
        from unittest.mock import patch
        from tasker.config import Config
        from tasker.context import rolling_summary
        from tasker.llm import LLMError
        cfg = Config()
        with patch("tasker.llm.chat", side_effect=[LLMError("offline"), "merged"]) as chat:
            local = rolling_summary("old","new","feedback",cfg)
            chat.assert_not_called()
            cfg.runtime.llm_summary = True
            self.assertEqual(rolling_summary("old","new","feedback",cfg),local)
            self.assertEqual(rolling_summary("old","new","feedback",cfg),"merged")


class ToolTests(unittest.TestCase):
    def test_runner(self):
        from tasker.runner_base import RunnerBase
        from tasker.models import Event, TaskRun, SubTask
        from tasker.config import Config

        class Runner(RunnerBase):
            def _run_transport(self):
                pass

        runner = Runner(Config(), TaskRun(SubTask("a","t","d")), ".", None, "")
        raw = "x"*6000+"\nERROR: missing file\n"+"y"*6000
        for _ in range(2):
            runner._emit(Event("tool_result","codex",raw))
        first = runner._event_queue.get_nowait()
        second = runner._event_queue.get_nowait()
        self.assertIn("missing file", first.text)
        self.assertLessEqual(len(first.text),4000)
        self.assertEqual(second.data["duplicate_of"],first.data["sequence"])
        runner._emit(Event("result","codex",raw))
        self.assertEqual(runner._event_queue.get_nowait().text,raw)
class MemoryTests(unittest.TestCase):
    def test_scope_and_deletion(self):
        from tempfile import TemporaryDirectory
        from tasker.session import SessionStore
        from tasker.models import Session
        with TemporaryDirectory() as tmp:
            store = SessionStore(base_dir=tmp)
            for sid, project, status in [("a","p","goal_achieved"),("b","q","goal_achieved"),("c","p","failed")]:
                store.save(Session(session_id=sid, goal=sid, status=status,
                                   refs={"memory_project":project}, state={"conversation_summary":sid}))
            store = SessionStore(base_dir=tmp)
            self.assertEqual(store.memories("p","d"),[("a","a\na")])
            self.assertFalse(store.memories("p","a"))
            store.soft_delete("a")
            self.assertFalse(store.memories("p","d"))
            store.restore("a")
            self.assertTrue(store.memories("p","d"))


class RetrievalTests(unittest.TestCase):
    def test_search(self):
        from tasker.retrieval import RetrievalIndex
        index = RetrievalIndex([("one","unrelated"),("two","x "*500+"退避策略 jitter")])
        self.assertIn("[two@720]",index.search("退避策略")[0])
        self.assertFalse(index.search("other"))

    def test_prompt(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from tasker.config import Config
        from tasker.graph_executor import GraphExecutor
        from tasker.models import CompiledGraph, SubTask
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"docs").write_text("retry jitter example")
            cfg = Config()
            cfg.runtime.rag_files = ["docs"]
            node = SubTask("a","retry","jitter")
            graph = CompiledGraph(nodes=[node],entry="a")
            ex = GraphExecutor(cfg,graph,None,workdir=tmp,repository_dir=tmp,memories=[("old","retry history")])
            prompt = ex._prompt_for(node)
            self.assertNotIn("jitter example",prompt)
            self.assertIn("[session:old@0]",prompt)
            node.workdir_scope = "repository"
            self.assertIn("[docs@0]",ex._prompt_for(node))


class CacheTests(unittest.TestCase):
    def test_providers(self):
        from unittest.mock import patch
        from tasker.config import LLMConfig
        from tasker.llm import chat
        messages = [{"role":"system","content":"static"},{"role":"user","content":"first"}]
        cfg = LLMConfig(prompt_caching=True)
        with patch("tasker.llm._post") as post:
            post.return_value = {"content":[{"type":"text","text":"ok"}],"usage":{"cache_read_input_tokens":50}}
            with self.assertLogs("tasker.llm",level="INFO") as logs:
                self.assertEqual(chat(cfg,messages),"ok")
            self.assertIn("read_tokens=50",logs.output[0])
            body = post.call_args.args[1]
            self.assertEqual(body["messages"], messages[1:])
            self.assertIn("cache_control",body["system"][0])
            cfg.provider = "openai"
            post.return_value = {"choices":[{"message":{"content":"ok"}}]}
            chat(cfg,messages)
            key = post.call_args.args[1]["prompt_cache_key"]
            messages[1]["content"] = "second"
            chat(cfg,messages)
            self.assertEqual(key,post.call_args.args[1]["prompt_cache_key"])
            messages[0]["content"] = "changed"
            chat(cfg,messages)
            self.assertNotEqual(key,post.call_args.args[1]["prompt_cache_key"])
            cfg.prompt_caching = False
            chat(cfg,messages)
            self.assertNotIn("prompt_cache_key",post.call_args.args[1])
            self.assertEqual(len(messages),2)

    def test_config(self):
        from tasker.config import load_config, save_example_config
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"example.json"
            save_example_config(path)
            cfg = load_config(path)
            self.assertFalse(cfg.llm.prompt_caching)
            self.assertFalse(cfg.runtime.project_memory)
            cfg = load_config(path,overrides={"llm":{"prompt_caching":True},"runtime":{"project_memory":True,"llm_summary":True}})
            self.assertTrue(cfg.runtime.llm_summary and cfg.runtime.project_memory and cfg.llm.prompt_caching)
            for bad in [{"rag_files":["../private"]},{"max_context_tokens":-1},{"max_tool_result_chars":0}]:
                with self.assertRaises(ValueError):
                    load_config(path,overrides={"runtime":bad})


class IntegrationTests(unittest.TestCase):
    def test_goal_retry_and_memory(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch, Mock
        from tasker.config import Config
        from tasker.goal_loop import GoalLoop
        from tasker.models import Plan, Session, SubTask, Event
        from tasker.session import SessionStore
        prompts = []

        def create(executor, cfg, run, workdir, emit, prompt, **kwargs):
            import time
            run.started_at = time.time()
            prompts.append(prompt)
            if len(prompts) == 1:
                run.error = "network timeout"
                run.events.append(Event("user_message", executor, "保留接口"))
                run.exit_code = 1
            else:
                run.exit_code = 0
                run.output = "jitter validated"
            return Mock(is_done=lambda: True)

        with TemporaryDirectory() as tmp, patch("tasker.graph_executor.create_runner",create), \
                patch("tasker.graph_executor.time.sleep"):
            cfg = Config()
            cfg.session.workspace_dir = tmp + "/work"
            cfg.runtime.project_memory = True
            store = SessionStore(cfg.session, base_dir=tmp+"/sessions")
            for sid in ("first","second"):
                loop = GoalLoop(cfg,None,store,repository_dir=tmp,
                                planner=lambda goal,state: Plan(goal,[SubTask("a","jitter","test")]),
                                evaluator=lambda *args: {"achieved":True})
                loop.run_goal("jitter",Session(session_id=sid))
                saved = store.load(sid)
                self.assertEqual(saved.status,"goal_achieved")
                self.assertIn("validated",saved.state["conversation_summary"])
            self.assertIn("保留接口", store.load("first").state["conversation_summary"])
            self.assertEqual(len(prompts),3)
            self.assertIn("保留接口",prompts[1])
            self.assertIn("session:first",prompts[2])


class BoundaryTests(unittest.TestCase):
    def test_symlink_outside(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from tasker.retrieval import documents
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "repo"
            root.mkdir()
            outside = root.parent / "other.txt"
            outside.write_text("private")
            (root / "link").symlink_to(outside)
            self.assertEqual(list(documents(root, ["link"])), [])

    def test_multibyte_dependencies(self):
        manager = ContextManager(RuntimeConfig(max_context_tokens=240))
        prompt = manager.compose(["目标"], ["提示"*400], [("a", "甲"*500),("b", "乙"*500)], {}, "重试")
        self.assertLessEqual(len(prompt.encode()), 240)
        for item in ("目标", "甲", "乙", "重试"):
            self.assertIn(item, prompt)


def test_jitter_bounds(monkeypatch):
    from tasker.config import Config
    from tasker.graph_executor import GraphExecutor
    from tasker.tool_runtime import ToolRuntime
    cfg = Config()
    runtime = ToolRuntime(session_id="s1", registry=None, policy=None)
    monkeypatch.setattr("random.uniform", lambda low, high: (low + high) / 2)
    assert [GraphExecutor._retry_delay(cfg, i) for i in (1, 2, 10)] == [0.5, 1, 15]
    assert [runtime._retry_delay(i) for i in (1, 2, 10)] == [0.125, 0.25, 1]


def test_memory_budget_keeps_middle_dependency(tmp_path):
    from tasker.config import Config
    from tasker.graph_executor import GraphExecutor
    from tasker.models import SubTask, TaskRun, GraphEdge, CompiledGraph
    from tasker.memory_runtime import MemoryManager
    from tasker.memory_store import MemoryStore

    cfg = Config()
    cfg.runtime.max_context_tokens = 2200
    store = MemoryStore(session_base=tmp_path, long_term_base=tmp_path / "long")
    manager = MemoryManager(store, session_id="s1")
    nodes = [SubTask(key, key, key) for key in "abcd"]
    graph = CompiledGraph(nodes=nodes, edges=[GraphEdge(k, "d") for k in "abc"], entry="a")
    ex = GraphExecutor(cfg, graph, None, workdir=tmp_path, memory_manager=manager)
    for node in nodes[:3]:
        ex.runs[node.id] = TaskRun(node, status="success", output=node.id * 3000)
    prompt = ex._prompt_for(nodes[-1])
    assert len(prompt.encode()) <= cfg.runtime.max_context_tokens
    for key in "abc":
        assert key * 10 in prompt
