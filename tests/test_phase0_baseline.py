from __future__ import annotations

from dataclasses import asdict
import json
import unittest

from scripts.phase0_baseline import (
    Baseline,
    ProcessMemory,
    aggregate_tree_memory,
    percentile,
    render_markdown,
)


class Phase0BaselineTest(unittest.TestCase):
    def test_percentile_interpolates_unsorted_samples(self) -> None:
        samples = [40.0, 10.0, 30.0, 20.0]

        self.assertEqual(percentile(samples, 0), 10.0)
        self.assertEqual(percentile(samples, 0.5), 25.0)
        self.assertAlmostEqual(percentile(samples, 0.95), 38.5)
        self.assertEqual(percentile(samples, 1), 40.0)
        self.assertEqual(samples, [40.0, 10.0, 30.0, 20.0])

    def test_percentile_handles_single_sample_and_rejects_invalid_inputs(self) -> None:
        self.assertEqual(percentile([12.0], 0.95), 12.0)
        with self.assertRaises(ValueError):
            percentile([], 0.5)
        with self.assertRaises(ValueError):
            percentile([12.0], 1.01)

    def test_tree_memory_sums_root_child_and_grandchild(self) -> None:
        root = ProcessMemory(210, 50, "python.exe", 1000, 500)
        child = ProcessMemory(211, 210, "python.exe", 2000, 700)
        grandchild = ProcessMemory(212, 211, "worker.exe", 3000, 900)

        memory = aggregate_tree_memory([grandchild, root, child])

        self.assertEqual(memory["working_set_bytes"], 6000)
        self.assertEqual(memory["private_bytes"], 2100)
        self.assertEqual(memory["processes"], [root, child, grandchild])

    def test_markdown_and_json_report_include_tree_and_route_data(self) -> None:
        mib = 2**20
        report = Baseline(
            app_version="0.2.0.dev0",
            measured_at_utc="2026-12-01T10:00:00+00:00",
            platform="Windows",
            python="python.exe",
            root_pid=210,
            iterations=20,
            settle_seconds=3,
            idle_seconds=5,
            idle_elapsed_seconds=5.001,
            cold_start_ms=125.5,
            idle_memory_tree=aggregate_tree_memory([
                ProcessMemory(210, 50, "python.exe", 8 * mib, 6 * mib),
                ProcessMemory(211, 210, "worker.exe", 4 * mib, 2 * mib),
            ]),
            idle_cpu_percent=0.25,
            route_latency_ms={"/tasks": {"p50": 2.25, "p95": 3.75, "max": 4.5}},
        )

        markdown = render_markdown(report)

        self.assertIn("# FuckClassroom 0.2.0 performance baseline\n", markdown)
        self.assertIn("Measured 0.2.0.dev0 on Windows", markdown)
        self.assertIn("| Cold start to HTTP 200 on `/tasks` | 125.50 ms |", markdown)
        self.assertIn("| Idle tree working set | 12.00 MiB |", markdown)
        self.assertIn("| Idle tree private bytes | 8.00 MiB |", markdown)
        self.assertIn("| Idle tree CPU (100% = one logical core) | 0.25% |", markdown)
        self.assertIn("| `/tasks` | 2.25 | 3.75 | 4.50 |", markdown)
        self.assertIn("| 211 | 210 | worker.exe | 4.00 | 2.00 |", markdown)

        structured = json.loads(json.dumps(asdict(report)))
        self.assertEqual(structured["baseline_version"], "0.2.0")
        self.assertEqual(structured["idle_memory_tree"]["private_bytes"], 8 * mib)
        self.assertEqual(structured["idle_memory_tree"]["processes"][1]["parent_pid"], 210)
        self.assertEqual(structured["route_latency_ms"]["/tasks"]["p95"], 3.75)
