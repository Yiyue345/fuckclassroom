"""Test process-tree accounting and the benchmark's actual headless entry point."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import desktop_benchmark as bench


class DesktopBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.baseline = bench.load_baseline(bench.PROJECT_ROOT / "docs" / "phase0-baseline.md")

    def report(self):
        processes = [bench.ProcessMemory(10, 1, "main", 32 * bench.MIB, 20 * bench.MIB),
                     bench.ProcessMemory(11, 10, "worker", 10 * bench.MIB, 5 * bench.MIB)]
        return {
            "benchmark_version": "0.3.0", "mode": "desktop", "app_version": "0.3.0",
            "platform": "Windows", "measured_at_utc": "2026-12-01T10:04:50+00:00", "root_pid": 10,
            "startup_scope": "launch to authenticated HTTP health", "cold_start_ms": 400,
            "idle_working_set_mib": 42, "idle_cpu_percent": .2, "idle_elapsed_seconds": 5.001,
            "settle_seconds": 3, "iterations": 20, "private_bytes_available": True,
            "idle_memory_tree": bench.aggregate_tree_memory(processes), "process_accounting": "Windows Job Object",
            "route_latency_ms": {route: {"p50": .4, "p95": 3.25, "max": 3.5} for route in bench.ROUTES},
            "event_delivery_ms": bench.latency([12, 18, 24]), "event_scope": "task progress to AppShell Channel",
        }

    def test_process_tree_keeps_root_and_all_generations(self):
        metadata = {3: (2, "worker"), 1: (0, "host"), 4: (10, "unrelated"), 2: (1, "webview"),
                    6: (2, "sidecar"), 7: (6, "plugin")}
        self.assertEqual(bench.tree_members(1, metadata), {1, 2, 3, 6, 7})
        self.assertEqual(bench.tree_members(99, metadata), set())
        processes = [
            bench.ProcessMemory(pid, parent, name, pid * bench.MIB, pid * 10)
            for pid, (parent, name) in metadata.items() if pid in bench.tree_members(1, metadata)
        ]
        data = bench.aggregate_tree_memory(processes)
        self.assertEqual([sample.pid for sample in data["processes"]], [1, 2, 3, 6, 7])
        self.assertEqual(data["working_set_bytes"] / bench.MIB, 19)
        self.assertEqual(data["private_bytes"], 190)

    def test_live_tree_cpu_accumulates_root_and_children_deltas(self):
        root = bench.ProcessMemory(1, 0, "host", 4 * bench.MIB, 0)
        child = bench.ProcessMemory(2, 1, "worker", 6 * bench.MIB, 0)
        initial = {(1, 50): bench.ProcessSample(root, 50, 1.0),
                   (2, 50): bench.ProcessSample(child, 50, .1)}
        final = {(1, 50): bench.ProcessSample(root, 50, 1.05),
                 (2, 50): bench.ProcessSample(child, 50, .25)}
        with patch.object(bench.time, "perf_counter", side_effect=[0, 0, 0, 1, 1]),                 patch.object(bench.time, "sleep"), patch.object(bench.LiveTree, "sample", side_effect=[initial, final]):
            memory, cpu, elapsed = bench.measure_idle(1, 1, None, bench.LiveTree(1))
        self.assertAlmostEqual(cpu, 20)
        self.assertEqual(elapsed, 1)
        self.assertEqual(memory["working_set_bytes"], 10 * bench.MIB)

    def test_phase0_percentile_interpolation_and_actual_baseline_values(self):
        values = bench.latency([30, 0, 20, 10])
        self.assertEqual(values["p50"], 15)
        self.assertAlmostEqual(values["p95"], 28.5)
        self.assertEqual(values["max"], 30)
        self.assertEqual(bench.latency([7])["p95"], 7)
        with self.assertRaises(ValueError):
            bench.latency([])
        self.assertEqual((self.baseline.cold_start_ms, self.baseline.idle_working_set_mib,
                          self.baseline.idle_cpu_percent), (650.32, 68.01, .31))
        self.assertEqual(self.baseline.route_latency_ms["/tasks"]["p95"], 13.79)
        self.assertEqual(bench.event_latency({"timestamp": "1970-01-01T00:00:00.012Z"}, 25), 13)

    def test_phase0_json_input_byte_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "phase0.json"
            path.write_text(json.dumps({
                "cold_start_ms": 500, "idle_memory_tree": {"working_set_bytes": 65 * bench.MIB},
                "idle_cpu_percent": .5, "route_latency_ms": {"/tasks": {"p50": 1.0, "p95": 2.0}},
            }), encoding="utf-8")
            baseline = bench.load_baseline(path, json_format=True)
        self.assertEqual(baseline.idle_working_set_mib, 65)
        self.assertEqual(baseline.cold_start_ms, 500)
        self.assertEqual(baseline.route_latency_ms["/tasks"]["p95"], 2.0)

    def test_baseline_deltas_and_release_gate_levels(self):
        report = self.report()
        result = bench.add_comparison(report, self.baseline)
        self.assertEqual(result["overall"], "PASS")
        self.assertEqual(set(result["gates"].values()), {"PASS"})
        self.assertAlmostEqual(result["delta_percent"]["cold_start_ms"], -38.49, places=2)
        self.assertIsNone(result["delta_percent"]["route_latency_ms"][bench.ROUTES[0]]["p95"])
        self.assertAlmostEqual(result["delta_percent"]["route_latency_ms"]["/api/v1/tasks"]["p50"],
                               (0.4 - 1.07) * 100 / 1.07)
        report.update(cold_start_ms=None, idle_working_set_mib=60, idle_cpu_percent=.8,
                      event_delivery_ms=None, event_scope=None)
        report["route_latency_ms"]["/api/v1/tasks"]["p50"] = .8
        self.assertEqual(set(bench.evaluate_gates(report, self.baseline).values()), {"WARN"})
        report["event_scope"] = "task progress to AppShell Channel"
        self.assertEqual(bench.evaluate_gates(report, self.baseline)["event_delivery"], "FAIL")
        report.update(cold_start_ms=700, idle_working_set_mib=69, idle_cpu_percent=1.1,
                      event_delivery_ms=bench.latency([2, 2, 501]))
        report["route_latency_ms"]["/api/v1/tasks"]["p95"] = 100.1
        self.assertEqual(set(bench.evaluate_gates(report, self.baseline).values()), {"FAIL"})

    def test_reports_preserve_units_gates_and_process_tree(self):
        result = bench.add_comparison(self.report(), self.baseline)
        serialized = json.loads(json.dumps(result, default=bench.asdict))
        self.assertEqual(serialized["idle_memory_tree"]["processes"][1]["pid"], 11)
        self.assertEqual(serialized["gates"]["event_delivery"], "PASS")
        markdown = bench.render_markdown(result)
        self.assertIn("| Idle tree working set | 42.00 MiB |", markdown)
        self.assertIn("| `/api/v1/runtime/info` | 0.40 | 3.25 | 3.50 | — | — |", markdown)
        self.assertIn("| 11 | 10 | worker | 10.00 | 5.00 |", markdown)
        self.assertIn("Event delivery P50 18.00 ms", markdown)

    def test_fail_on_gate_returns_nonzero_after_writing_both_reports(self):
        failed = self.report()
        failed["cold_start_ms"] = 700
        with tempfile.TemporaryDirectory() as directory, patch.object(bench, "measure", return_value=failed):
            for options, expected in (([], 0), (["--fail-on-gate"], 2)):
                with self.subTest(options=options):
                    out = Path(directory) / str(expected)
                    out.mkdir()
                    json_out, markdown_out = out / "benchmark.json", out / "benchmark.md"
                    result = bench.main([
                        "--mode", "desktop", "--json-out", str(json_out), "--markdown-out", str(markdown_out),
                        *options,
                    ])
                    self.assertEqual(result, expected)
                    self.assertEqual(json.loads(json_out.read_bytes())["overall"], "FAIL")
                    self.assertIn("Result: **FAIL**", markdown_out.read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main()
