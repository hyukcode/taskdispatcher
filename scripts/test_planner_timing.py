"""拆分耗时测试（只规划，不执行任务）。

真实测试: python scripts/test_planner_timing.py '你的任务' --repeat 3
离线验证: python scripts/test_planner_timing.py --offline
阶段包含其中的 LLM 时间，不能相加；离线数据不代表真实模型性能。
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import statistics
import sys
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tasker import planner
from tasker.config import load_config
from tasker.llm import check_key


def measure(prompt, cfg, offline=False):
    rows = []

    def timed(name, fn):
        def wrapped(*args, **kwargs):
            label = f"react/{args[3]}" if name == "react" else name
            print(f"  开始 {label}", flush=True)
            start = perf_counter()
            ok = False
            try:
                result = fn(*args, **kwargs)
                ok = True
                return result
            finally:
                elapsed = perf_counter() - start
                rows.append(dict(stage=label, seconds=elapsed, success=ok))
                print(f"  {label}: {elapsed:.3f}s ({'成功' if ok else '失败'})", flush=True)
        return wrapped

    fake = json.dumps({"tasks": [{"id": "t1", "title": "测试", "description": "测试拆分",
                                   "executor": "codex", "depends_on": [], "acceptance": "通过"}]})
    start = perf_counter()
    report = {"success": False, "task_count": 0, "stages": rows}
    try:
        with ExitStack() as stack:
            if offline:
                stack.enter_context(patch.object(planner, "chat", return_value=fake))
                stack.enter_context(patch.object(planner, "_auto_match_template", return_value=None))
            for attr, label in [("_auto_match_template", "template_match"),
                                ("_react_step", "react"),
                                ("_template_orchestration", "template_orchestration"),
                                ("chat", "llm"), ("_validate", "validate")]:
                stack.enter_context(patch.object(planner, attr, timed(label, getattr(planner, attr))))
            plan = planner.plan_with_llm(prompt, cfg, lambda event: None)
            report.update(success=True, task_count=len(plan.tasks))
    except Exception as exc:
        # 不输出服务端正文，避免报告包含凭据或请求内容。
        report["error_type"] = type(exc).__name__
    finally:
        report["total_seconds"] = perf_counter() - start
        report["llm_seconds"] = sum(row["seconds"] for row in rows if row["stage"] == "llm")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", nargs="?", default="为项目增加任务搜索功能，并补充测试")
    parser.add_argument("--config")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--offline", action="store_true", help="模拟模型，只验证计时流程")
    parser.add_argument("--output", type=Path, help="保存 JSON 报告")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat 必须大于 0")
    cfg = load_config(args.config)
    if not args.offline:
        ok, message = check_key(cfg.llm)
        if not ok:
            parser.error(message)
    print(f"模式={'离线模拟' if args.offline else '真实 LLM'}，model={cfg.llm.model}")
    results = []
    for index in range(args.repeat):
        print(f"第 {index + 1}/{args.repeat} 次", flush=True)
        result = measure(args.prompt, cfg, args.offline)
        results.append(result)
        print(f"总耗时={result['total_seconds']:.3f}s，LLM={result['llm_seconds']:.3f}s，"
              f"任务数={result['task_count']}，成功={result['success']}", flush=True)
    successful = [r["total_seconds"] for r in results if r["success"]]
    if successful:
        print(f"成功样本 n={len(successful)}，平均={statistics.mean(successful):.3f}s，"
              f"中位数={statistics.median(successful):.3f}s，最大={max(successful):.3f}s")
    if args.output:
        args.output.write_text(json.dumps({"offline": args.offline, "runs": results},
                                         ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(r["success"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
