"""Measure tool-call accuracy and latency against any running back end.

Usage: python -m eval.run_eval --base-url http://127.0.0.1:8080 [--questions eval/questions.yaml]
Exit code 1 if any question fails, so it can gate a model or version change.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

import httpx
import yaml


def run(base_url: str, questions_file: Path, timeout: float = 300.0) -> int:
    questions = yaml.safe_load(Path(questions_file).read_text(encoding="utf-8"))
    failures = 0
    latencies = []
    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        for q in questions:
            start = time.perf_counter()
            response = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": q["question"]}]})
            elapsed = time.perf_counter() - start
            latencies.append(elapsed)
            ok = False
            if response.status_code == 200:
                for source in response.json().get("x_sources", []):
                    args = source.get("arguments", {})
                    if source["tool"] == q["expect_tool"] and all(args.get(k) == v for k, v in q.get("expect_args", {}).items()):
                        ok = True
            failures += 0 if ok else 1
            print(f"{'PASS' if ok else 'FAIL'}  {elapsed:6.2f}s  {q['question']}")
    p95 = sorted(latencies)[min(len(latencies) - 1, int(0.95 * len(latencies)))]
    print(
        f"\n{len(questions) - failures}/{len(questions)} passed, "
        f"median {statistics.median(latencies):.2f}s, p95 {p95:.2f}s, max {max(latencies):.2f}s"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--questions", default="eval/questions.yaml")
    args = parser.parse_args()
    sys.exit(run(args.base_url, Path(args.questions)))
