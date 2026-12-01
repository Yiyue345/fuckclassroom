# FuckClassroom 0.2.0 performance baseline

Measured 0.2.0.dev0 on Windows-11-10.0.26200-SP0 at 2026-12-01T10:04:50+00:00.

Reproduce with:

```powershell
.\.venv\Scripts\python.exe scripts\phase0_baseline.py --output-md docs\phase0-baseline.md
```

| Metric | Value |
| --- | ---: |
| Cold start to HTTP 200 on `/tasks` | 650.32 ms |
| Idle tree working set | 68.01 MiB |
| Idle tree private bytes | 50.00 MiB |
| Idle tree CPU (100% = one logical core) | 0.31% |

Clean app data, 3 s settling, 5.001 s of idle CPU sampling.

HTTP GET latency through response-body completion (20 per route).

| Route | P50 (ms) | P95 (ms) | Max (ms) |
| --- | ---: | ---: | ---: |
| `/tasks` | 1.07 | 13.79 | 24.38 |
| `/settings` | 1.27 | 26.62 | 26.98 |
| `/plugins` | 1.47 | 27.48 | 48.36 |
| `/accounts` | 0.96 | 6.34 | 19.89 |

Idle process tree rooted at PID 26916.

| PID | Parent PID | Process | Working set (MiB) | Private bytes (MiB) |
| ---: | ---: | --- | ---: | ---: |
| 23816 | 26916 | python.exe | 63.73 | 49.20 |
| 26916 | 6284 | python.exe | 4.27 | 0.81 |
