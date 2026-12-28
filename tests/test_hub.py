"""Automated tests for AGY Hub pricing, analytics, check-in logic, and HTTP API."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from alerts import build_webhook_request, detect_webhook_type
from analytics import compute_dashboard_analytics
from collectors import (
    _build_remote_wrapper,
    _format_agy_error,
    _popen_kwargs,
    _resolve_wsl_exe,
    _run_subprocess,
    fetch_account_transcripts,
    parse_agy_usage_payload,
    scan_local_transcripts,
)
from db import Database
from pricing import compute_turn_cost_usd
from scheduler import (
    HubScheduler,
    circular_5h_distance_min,
    deterministic_jitter_sec,
    is_in_quiet_hours,
)
from server import HubContext, make_handler


class TestPricingAndParser(unittest.TestCase):
    def test_time_series_pricing_carbon(self) -> None:
        _, grp1, c1 = compute_turn_cost_usd("gemini-4-carbon-high", "2026-11-20T00:00:00Z", 1_000_000, 0, 0)
        _, grp2, c2 = compute_turn_cost_usd("gemini-4-carbon-high", "2026-12-05T00:00:00Z", 1_000_000, 0, 0)
        self.assertEqual(grp1, "gemini")
        self.assertEqual(grp2, "gemini")
        self.assertAlmostEqual(c1, 2.00, places=4)
        self.assertAlmostEqual(c2, 4.00, places=4)

    def test_gemini_helium_pricing_and_legacy_db_migration(self) -> None:
        # 1. Direct normalization & official Gemini Helium pricing ($1.50 in / $7.50 out / $0.075 cache)
        fam, grp, cost = compute_turn_cost_usd("gemini-helium-xhigh", "2026-12-19T12:00:00Z", 1_000_000, 1_000_000, 1_000_000)
        self.assertEqual((fam, grp), ("gemini-helium", "gemini"))
        self.assertAlmostEqual(cost, 1.50 + 7.50 + 0.075, places=4)

        # 2. Legacy DB without gemini-helium in stored pricing_rules auto-migrates & reclassifies past turns
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            db1 = Database(db_path)
            legacy_rules = {
                "gemini-4-hydrogen": {
                    "display_name": "Gemini 4 Hydrogen",
                    "pool_group": "gemini",
                    "show_in_capacity_table": True,
                    "order": 1,
                    "tiers": [{"effective_from": "2020-01-01T00:00:00Z", "input_per_1m": 1.50, "output_per_1m": 7.50, "cache_read_per_1m": 0.075}],
                },
                "gemini-4-neon": {
                    "display_name": "Custom Neon Name",
                    "pool_group": "gemini",
                    "show_in_capacity_table": True,
                    "order": 2,
                    "tiers": [{"effective_from": "2020-01-01T00:00:00Z", "input_per_1m": 3.00, "output_per_1m": 15.00, "cache_read_per_1m": 0.15}],
                },
                "gemini-4-carbon": {
                    "display_name": "Gemini 4 Carbon",
                    "pool_group": "gemini",
                    "show_in_capacity_table": True,
                    "order": 3,
                    "tiers": [{"effective_from": "2026-12-01T00:00:00Z", "input_per_1m": 4.00, "output_per_1m": 20.00, "cache_read_per_1m": 0.20}],
                },
            }
            db1.set_settings({"pricing_rules": legacy_rules})
            # Insert a previously misclassified helium event billed at Neon rates ($0.0793)
            db1.insert_usage_events(
                "pro-1",
                [
                    {
                        "source_key": "helium-legacy:1",
                        "conversation_id": "helium-legacy",
                        "ts": "2026-12-19T12:00:00Z",
                        "model": "gemini-helium-xhigh",
                        "model_family": "gemini-4-neon",
                        "pool_group": "gemini",
                        "input_tokens": 20_000,
                        "cache_read_tokens": 0,
                        "output_tokens": 1_286,
                        "cost_usd": 0.07929,
                    }
                ],
            )
            # Re-open Database -> triggers automatic idempotent migration
            db2 = Database(db_path)
            pr = db2.get_setting("pricing_rules")
            self.assertIn("gemini-helium", pr)
            self.assertEqual(pr["gemini-4-neon"]["display_name"], "Custom Neon Name")
            self.assertEqual(pr["gemini-helium"]["order"], 2)
            self.assertEqual(pr["gemini-4-neon"]["order"], 3)
            self.assertEqual(pr["gemini-4-carbon"]["order"], 4)

            ev = db2.query_rows("SELECT model_family, cost_usd FROM usage_events WHERE source_key = 'helium-legacy:1'")[0]
            self.assertEqual(ev["model_family"], "gemini-helium")
            self.assertAlmostEqual(ev["cost_usd"], (20_000 * 1.50 + 1_286 * 7.50) / 1_000_000.0, places=5)

            dash = compute_dashboard_analytics(db2, time_range="7d")
            fams = [r["family"] for r in dash["capacity_table"]]
            self.assertEqual(fams[:4], ["gemini-4-hydrogen", "gemini-helium", "gemini-4-neon", "gemini-4-carbon"])

    def test_instabox_remote_wrapper(self) -> None:
        cmd = _build_remote_wrapper(
            "instabox",
            {
                "box_name": "mybox",
                "wsl_distro": "Ubuntu-24.04",
                "wsl_user": "ubuntu",
                "ib_bin": "/home/ubuntu/.local/bin/ib",
                "remote_home": "/data/home",
            },
            "/data/home/.local/bin/agy usage --json",
        )
        self.assertEqual(cmd[:7], ["wsl.exe", "-d", "Ubuntu-24.04", "-u", "ubuntu", "--", "/home/ubuntu/.local/bin/ib"])
        self.assertIn("mybox", cmd)
        self.assertIn("HOME=/data/home", cmd[-1])
        self.assertIn("agy usage --json", cmd[-1])

    def test_windows_subprocess_hidden_kwargs(self) -> None:
        kw = _popen_kwargs()
        self.assertIn("stdin", kw)
        if sys.platform == "win32":
            self.assertIn("creationflags", kw)
            self.assertIn("startupinfo", kw)
            self.assertEqual(kw["startupinfo"].wShowWindow, 0)
            resolved = _resolve_wsl_exe("wsl.exe")
            self.assertTrue(resolved.lower().endswith("wsl.exe"))
            # Verify subprocess actually executes on the isolated Win32 hidden desktop
            probe = (
                "import ctypes, ctypes.wintypes as wt, os; "
                "u=ctypes.windll.user32; k=ctypes.windll.kernel32; "
                "u.GetThreadDesktop.restype=wt.HANDLE; "
                "u.GetUserObjectInformationW.argtypes=[wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]; "
                "hd=u.GetThreadDesktop(k.GetCurrentThreadId()); "
                "buf=ctypes.create_unicode_buffer(128); need=wt.DWORD(0); "
                "u.GetUserObjectInformationW(hd, 2, buf, ctypes.sizeof(buf), ctypes.byref(need)); "
                "print(buf.value + '|' + os.environ.get('AGY_CLI_DISABLE_AUTO_UPDATE', ''))"
            )
            res = _run_subprocess([sys.executable, "-c", probe], timeout=15)
            self.assertEqual(res.returncode, 0)
            self.assertEqual(res.stdout.strip(), "AgyHubSilent|true")
        import collectors
        self.assertIn("AGY_CLI_DISABLE_AUTO_UPDATE=true", collectors._linux_agy_prefix("agy"))
        self.assertIn("AGY_CLI_DISABLE_AUTO_UPDATE=true", collectors._linux_agy_prefix("/usr/local/bin/agy"))

    def test_timeout_error_message_and_transcript_graceful_fallback(self) -> None:
        with self.assertRaises(TimeoutError) as cm:
            _run_subprocess([sys.executable, "-c", "import time; time.sleep(5)"], timeout=1)
        msg = str(cm.exception)
        self.assertIn("执行超时", msg)
        self.assertNotIn("time.sleep", msg)

        # Verify scan_local_transcripts respects since_ts cutoff
        with tempfile.TemporaryDirectory() as td:
            brain_root = Path(td) / "antigravity" / "brain"
            log_dir = brain_root / "conv-1" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            tfile = log_dir / "transcript.jsonl"
            tfile.write_text(
                json.dumps(
                    {
                        "created_at": "2026-12-10T00:00:00Z",
                        "model": "gemini-4-neon",
                        "input_tokens": 1000,
                        "cache_read_tokens": 9000,
                        "output_tokens": 200,
                        "step_index": 1,
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "created_at": "2026-12-13T10:00:00Z",
                        "model": "gemini-4-neon",
                        "input_tokens": 2000,
                        "cache_read_tokens": 18000,
                        "output_tokens": 400,
                        "step_index": 2,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            all_evs = scan_local_transcripts(str(brain_root), since_ts="")
            inc_evs = scan_local_transcripts(str(brain_root), since_ts="2026-12-13T00:00:00Z")
            self.assertEqual(len(all_evs), 2)
            self.assertEqual(len(inc_evs), 1)
            self.assertEqual(inc_evs[0]["ts"], "2026-12-13T10:00:00Z")

        # Verify fetch_account_transcripts gracefully returns [] on timeout
        empty = fetch_account_transcripts(
            {
                "transport": "ssh",
                "transport_config": {"ssh_host": "192.0.2.1", "ssh_port": 22, "ssh_user": "root"},
            },
            timeout=1,
        )
        self.assertEqual(empty, [])

    def test_parse_real_agy_usage_envelope(self) -> None:
        sample = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "remaining_fraction": 0.768053,
                                    "reset_time": "2026-12-18T12:47:40Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "remaining_fraction": 0.950028,
                                    "reset_time": "2026-12-13T07:45:05Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-weekly",
                                    "remaining_fraction": 1,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                },
                                {
                                    "id": "3p-5h",
                                    "remaining_fraction": 1,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                },
                            ],
                        },
                    ]
                },
            },
        }
        snap = parse_agy_usage_payload(sample)
        self.assertAlmostEqual(snap["gemini_weekly_rem"], 0.768053, places=6)
        self.assertEqual(snap["gemini_5h_reset"], "2026-12-13T07:45:05Z")
        self.assertEqual(snap["p3_5h_rem"], 1.0)
        self.assertEqual(snap["p3_5h_reset"], "1970-01-01T00:00:00Z")

    def test_wsl_stderr_mojibake_cleaning_and_transient_eof_retry(self) -> None:
        from unittest.mock import patch
        import subprocess
        import collectors

        # 1. UTF-16LE wsl.exe localhost-proxy warning decoded as UTF-8 must be stripped cleanly
        utf16_banner = "wsl: 检测到 localhost 代理配置，但未镜像到 WSL。NAT 模式下的 WSL 不支持 localhost 代理。\r\n".encode(
            "utf-16-le"
        ).decode("utf-8", errors="replace")
        raw_err = (
            utf16_banner
            + 'Error: Eligibility check failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist": EOF'
        )
        formatted = collectors._format_agy_error("agy usage failed (wsl)", raw_err)
        self.assertEqual(
            formatted,
            'agy usage failed (wsl): Error: Eligibility check failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist": EOF',
        )
        self.assertNotIn("\x00", formatted)
        self.assertTrue(collectors._is_transient_network_error(raw_err))
        self.assertFalse(collectors._is_transient_network_error("Error: Please sign in to view account usage."))

        # 2. Transient EOF retries once and succeeds
        ok_stdout = json.dumps(
            {
                "command": {
                    "name": "usage",
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "buckets": [
                                    {"id": "gemini-weekly", "remaining_fraction": 0.99, "reset_time": "2026-12-20T00:00:00Z"},
                                    {"id": "gemini-5h", "remaining_fraction": 1.0, "reset_time": "1970-01-01T00:00:00Z"},
                                ],
                            }
                        ]
                    },
                }
            }
        )
        calls = []

        def fake_run(cmd, timeout=60):
            calls.append(cmd)
            if len(calls) == 1:
                return subprocess.CompletedProcess(cmd, 1, "", raw_err)
            return subprocess.CompletedProcess(cmd, 0, ok_stdout, "")

        acc = {
            "id": "pro-4",
            "transport": "wsl",
            "transport_config": {"wsl_distro": "Ubuntu-24.04", "wsl_user": "demo", "agy_bin": "/usr/local/bin/agy"},
        }
        with (
            patch.object(collectors, "_wsl_proxy_env_prefix", return_value=""),
            patch.object(collectors, "_run_subprocess", side_effect=fake_run),
            patch.object(collectors.time, "sleep"),
        ):
            snap = collectors.fetch_account_usage(acc)
        self.assertEqual(len(calls), 2)
        self.assertAlmostEqual(snap["gemini_weekly_rem"], 0.99, places=4)

        # 3. Non-transient auth error does NOT retry
        auth_calls = []

        def fake_auth_fail(cmd, timeout=60):
            auth_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, "", "Error: Please sign in to view account usage.")

        with (
            patch.object(collectors, "_wsl_proxy_env_prefix", return_value=""),
            patch.object(collectors, "_run_subprocess", side_effect=fake_auth_fail),
            patch.object(collectors.time, "sleep"),
        ):
            with self.assertRaises(RuntimeError):
                collectors.fetch_account_usage(acc)
        self.assertEqual(len(auth_calls), 1)

    def test_wsl_proxy_bridge_parsing_injection_and_recovery(self) -> None:
        import subprocess
        from unittest.mock import patch
        import collectors
        import wsl_proxy_bridge

        # 1. Windows WinINet ProxyServer & URL parsing
        self.assertEqual(wsl_proxy_bridge.parse_windows_proxy_server("127.0.0.1:7897"), ("http", "127.0.0.1", 7897))
        self.assertEqual(wsl_proxy_bridge.parse_windows_proxy_server("http://127.0.0.1:7890"), ("http", "127.0.0.1", 7890))
        self.assertEqual(wsl_proxy_bridge.parse_windows_proxy_server("https://127.0.0.1:7890"), ("http", "127.0.0.1", 7890))
        self.assertEqual(
            wsl_proxy_bridge.parse_windows_proxy_server("http=127.0.0.1:7890;https=127.0.0.1:7897;socks=127.0.0.1:7898"),
            ("http", "127.0.0.1", 7897),
        )
        self.assertEqual(
            wsl_proxy_bridge.parse_windows_proxy_server("socks=127.0.0.1:10808"),
            ("socks5h", "127.0.0.1", 10808),
        )
        self.assertEqual(
            wsl_proxy_bridge.parse_windows_proxy_server("socks5://127.0.0.1:10808"),
            ("socks5h", "127.0.0.1", 10808),
        )
        self.assertIsNone(wsl_proxy_bridge.parse_windows_proxy_server(""))
        self.assertIsNone(wsl_proxy_bridge.parse_windows_proxy_server("127.0.0.1:99999"))
        self.assertIsNone(wsl_proxy_bridge.parse_windows_proxy_server("not-a-proxy"))

        # 2. Proxy env prefix formatting & opt-out
        with patch.object(collectors, "get_wsl_proxy_url", return_value="http://127.0.0.1:41234"):
            if sys.platform == "win32":
                prefix = collectors._wsl_proxy_env_prefix({"wsl_distro": "Ubuntu-24.04"})
                self.assertIn("HTTP_PROXY=http://127.0.0.1:41234", prefix)
                self.assertIn("HTTPS_PROXY=http://127.0.0.1:41234", prefix)
                self.assertIn("NO_PROXY='localhost,127.0.0.1,::1'", prefix)
                self.assertEqual(
                    collectors._wsl_proxy_env_prefix({"wsl_distro": "Ubuntu-24.04", "disable_proxy_bridge": True}),
                    "",
                )

        # 3. Dead-bridge recovery rebuilds remote command with a fresh bridge port & succeeds
        ok_stdout = json.dumps(
            {
                "command": {
                    "name": "usage",
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "buckets": [
                                    {"id": "gemini-weekly", "remaining_fraction": 0.88, "reset_time": "2026-12-26T00:00:00Z"},
                                    {"id": "gemini-5h", "remaining_fraction": 0.95, "reset_time": "2026-12-20T05:00:00Z"},
                                ],
                            }
                        ]
                    },
                }
            }
        )
        seen_cmds: list[list[str]] = []
        invalidated: list[str] = []
        urls = iter(["http://127.0.0.1:40001", "http://127.0.0.1:40002"])

        def fake_run(cmd, timeout=60):
            seen_cmds.append(cmd)
            if len(seen_cmds) == 1:
                return subprocess.CompletedProcess(
                    cmd, 1, "", 'Post "https://oauth2.googleapis.com/token": proxyconnect tcp: dial tcp 127.0.0.1:40001: connect: connection refused'
                )
            return subprocess.CompletedProcess(cmd, 0, ok_stdout, "")

        acc = {
            "id": "pro-3",
            "transport": "wsl",
            "transport_config": {"wsl_distro": "Ubuntu-24.04", "wsl_user": "demo", "agy_bin": "/usr/local/bin/agy"},
        }
        with (
            patch.object(collectors.sys, "platform", "win32"),
            patch.object(collectors, "get_wsl_proxy_url", side_effect=lambda distro="": next(urls)),
            patch.object(collectors, "invalidate_wsl_proxy_bridge", side_effect=lambda distro="": invalidated.append(distro)),
            patch.object(collectors, "is_wsl_proxy_bridge_alive", return_value=True),
            patch.object(collectors, "_run_subprocess", side_effect=fake_run),
        ):
            snap = collectors.fetch_account_usage(acc)
        self.assertEqual(len(seen_cmds), 2)
        self.assertEqual(invalidated, ["Ubuntu-24.04"])
        self.assertIn("127.0.0.1:40001", seen_cmds[0][-1])
        self.assertIn("127.0.0.1:40002", seen_cmds[1][-1])
        self.assertAlmostEqual(snap["gemini_weekly_rem"], 0.88, places=4)

        # 4. Non-WSL transport (instabox) must NOT inject WSL loopback proxy into remote sandbox
        ib_cmds: list[list[str]] = []

        def fake_ib_run(cmd, timeout=60):
            ib_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, ok_stdout, "")

        ib_acc = {
            "id": "pro-2",
            "transport": "instabox",
            "transport_config": {"box_name": "demo-box", "wsl_distro": "Ubuntu-24.04"},
        }
        with (
            patch.object(collectors, "get_wsl_proxy_url", return_value="http://127.0.0.1:49999"),
            patch.object(collectors, "_run_subprocess", side_effect=fake_ib_run),
        ):
            collectors.fetch_account_usage(ib_acc)
        self.assertEqual(len(ib_cmds), 1)
        self.assertNotIn("127.0.0.1:49999", " ".join(ib_cmds[0]))

        # 5. HiddenProcess streaming pipe round-trip on Windows hidden desktop
        if sys.platform == "win32":
            from win_hidden_exec import spawn_on_hidden_desktop

            hp = spawn_on_hidden_desktop(
                [sys.executable, "-u", "-c", "import sys; d=sys.stdin.buffer.read(); sys.stdout.buffer.write(b'ECHO:'+d); sys.stdout.buffer.flush()"]
            )
            self.assertIsNotNone(hp)
            assert hp is not None
            try:
                self.assertTrue(hp.write_stdin(b"hello-hidden-pipe"))
                hp.close_stdin()
                out = bytearray()
                while True:
                    chunk = hp.read_stdout(1024)
                    if not chunk:
                        break
                    out.extend(chunk)
                self.assertEqual(bytes(out), b"ECHO:hello-hidden-pipe")
            finally:
                hp.close_stdout()
                hp.close_stderr()
                hp.terminate()


class TestAnalyticsAndScheduler(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        self.sch = HubScheduler(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pool_valuation_math_parity(self) -> None:
        """Verify pool valuation math: weekly value, 5h value, ratio, weighted prices, capacities, and scope remaining."""
        now = datetime.now(timezone.utc)
        t0 = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t1 = (now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t2 = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        future_w = (now + timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        future_5h = (now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Enable pro-2 so scope has 2 accounts with combined remaining = 0.75 + 0.80 = 1.55
        self.db.upsert_account({"id": "pro-2", "enabled": True})

        # Simulate accumulated multi-snapshot deltas on pro-1: weekly -159% (0.80 + 0.79), 5h -638% (approx 4.01x)
        # First snapshot at t0
        self.db.record_quota_snapshot(
            "pro-1",
            {
                "captured_at": t0,
                "gemini_weekly_rem": 1.00,
                "gemini_weekly_reset": (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_5h_rem": 1.00,
                "gemini_5h_reset": (now - timedelta(days=5) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
        # Drop 80% weekly and 80% 5h
        self.db.record_quota_snapshot(
            "pro-1",
            {
                "captured_at": t1,
                "gemini_weekly_rem": 0.20,
                "gemini_weekly_reset": (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_5h_rem": 0.20,
                "gemini_5h_reset": (now - timedelta(days=5) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
        # Reset happened + another 79% weekly consumed on pro-1 -> ends at 0.21? Wait: let's set 0.75 remaining on pro-1
        # and insert exact quota_deltas cleanly via snapshots across 2 cycles so weekly=1.59, 5h=6.38:
        self.db.record_quota_snapshot(
            "pro-1",
            {
                "captured_at": t2,
                "gemini_weekly_rem": 0.75,
                "gemini_weekly_reset": future_w,
                "gemini_5h_rem": 0.60,
                "gemini_5h_reset": future_5h,
            },
        )
        self.db.record_quota_snapshot(
            "pro-2",
            {
                "captured_at": t2,
                "gemini_weekly_rem": 0.80,
                "gemini_weekly_reset": future_w,
                "gemini_5h_rem": 1.00,
                "gemini_5h_reset": "1970-01-01T00:00:00Z",
            },
        )
        # Add additional historical 5h + weekly deltas inside [t0, t2] to hit exact 1.59 and 6.38
        # Current recorded deltas: weekly = 0.80 + 0.25 = 1.05 (add 0.54); 5h = 0.80 + 0.40 = 1.20 (add 5.18)
        with self.db._connect() as conn:
            conn.execute(
                "INSERT INTO quota_deltas(account_id, pool, from_ts, to_ts, delta_fraction) VALUES (?,?,?,?,?)",
                ("pro-1", "gemini_weekly", t0, t1, 0.54),
            )
            conn.execute(
                "INSERT INTO quota_deltas(account_id, pool, from_ts, to_ts, delta_fraction) VALUES (?,?,?,?,?)",
                ("pro-1", "gemini_5h", t0, t1, 5.18),
            )

        # Insert 2143 turns with total 431M tokens, ~92.4% cache share, total cost $225.11
        # Using Neon ($3/$15/$0.15):
        # 431M * 0.924 = 398,244,000 cache_read -> $59.7366
        # 431M * 0.0628 = 27,066,800 input -> $81.2004
        # 431M * 0.0132 = 5,689,200 output -> $85.3380  -> total ~$226.275 (close to $225.11)
        events = []
        mid_ts = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        n_turns = 2143
        per_in = 27_066_800 // n_turns
        per_ca = 398_244_000 // n_turns
        per_out = 5_689_200 // n_turns
        for i in range(n_turns):
            fam, grp, cost = compute_turn_cost_usd("gemini-4-neon-xhigh", mid_ts, per_in, per_ca, per_out)
            events.append(
                {
                    "source_key": f"conv1:{i}:{mid_ts}",
                    "conversation_id": "conv1",
                    "ts": mid_ts,
                    "model": "gemini-4-neon-xhigh",
                    "model_family": fam,
                    "pool_group": grp,
                    "input_tokens": per_in,
                    "cache_read_tokens": per_ca,
                    "output_tokens": per_out,
                    "cost_usd": cost,
                }
            )
        inserted = self.db.insert_usage_events("pro-1", events)
        self.assertEqual(inserted, n_turns)

        res = compute_dashboard_analytics(self.db, account_ids=["pro-1", "pro-2"], time_range="7d")
        k = res["kpis"]
        self.assertEqual(res["calibration_mode"], "delta")
        self.assertEqual(k["confidence"]["level"], "high")
        self.assertAlmostEqual(k["window_weekly_deduction_pct"], 159.0, places=1)
        self.assertAlmostEqual(k["window_h5_deduction_pct"], 638.0, places=1)
        self.assertAlmostEqual(k["ratio_5h_to_weekly"], 4.01, places=2)
        self.assertGreater(k["weekly_pool_value_usd"], 135.0)
        self.assertLess(k["weekly_pool_value_usd"], 148.0)
        self.assertGreater(k["h5_pool_value_usd"], 33.0)
        self.assertLess(k["h5_pool_value_usd"], 37.0)

        # Verify capacity table ordering & proportional pricing (Hydrogen : Neon : Carbon = 1 : 2 : 8/3)
        tbl = {row["family"]: row for row in res["capacity_table"]}
        self.assertAlmostEqual(tbl["gemini-4-neon"]["weighted_price_per_1m"] / tbl["gemini-4-hydrogen"]["weighted_price_per_1m"], 2.0, places=3)
        # Scope remaining sum = 0.75 + 0.80 = 1.55
        self.assertAlmostEqual(
            tbl["gemini-4-hydrogen"]["scope_remaining_tokens"] / tbl["gemini-4-hydrogen"]["weekly_capacity_tokens"],
            1.55,
            places=2,
        )

    def test_smart_5h_checkin_decision_rules(self) -> None:
        now = datetime.now(timezone.utc)
        # 1. Active future reset_time -> NO check-in needed
        active_snap = {
            "gemini_weekly_rem": 0.8,
            "gemini_5h_rem": 0.99,
            "gemini_5h_reset": (now + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.assertFalse(self.sch._needs_gemini_checkin("pro-1", active_snap, now, 60, 1800))

        # 2. Epoch reset_time (1970-01-01) -> NEEDS check-in
        dormant_snap = {
            "gemini_weekly_rem": 1.0,
            "gemini_5h_rem": 1.0,
            "gemini_5h_reset": "1970-01-01T00:00:00Z",
        }
        self.assertTrue(self.sch._needs_gemini_checkin("pro-1", dormant_snap, now, 60, 1800))

        # 2b. Sliding placeholder reset_time = now + 5h while untouched at 100% (rem=1.0) -> NEEDS check-in!
        sliding_100_snap = {
            "gemini_weekly_rem": 0.9997,
            "gemini_5h_rem": 1.0,
            "gemini_5h_reset": (now + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.assertTrue(self.sch._needs_gemini_checkin("pro-1", sliding_100_snap, now, 60, 1800))

        # 3. Reset time expired 30s ago (within 60s buffer) -> wait
        just_expired = {
            "gemini_weekly_rem": 0.8,
            "gemini_5h_rem": 1.0,
            "gemini_5h_reset": (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.assertFalse(self.sch._needs_gemini_checkin("pro-1", just_expired, now, 60, 1800))

        # 4. Reset time expired 90s ago (past 60s buffer, jitter disabled for test) -> NEEDS check-in
        past_expired = {
            "gemini_weekly_rem": 0.8,
            "gemini_5h_rem": 1.0,
            "gemini_5h_reset": (now - timedelta(seconds=90)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        no_jitter_cfg = {
            "quiet_hours_enabled": False,
            "checkin_min_weekly_pct": 5.0,
            "checkin_jitter_min_sec": 0,
            "checkin_jitter_max_sec": 0,
            "stagger_enabled": False,
        }
        self.assertTrue(self.sch._needs_gemini_checkin("pro-1", past_expired, now, 60, 1800, settings=no_jitter_cfg))

        # 5. Low weekly reserve guard (3% <= 5% threshold) -> skip
        low_weekly = {
            "gemini_weekly_rem": 0.03,
            "gemini_5h_rem": 1.0,
            "gemini_5h_reset": "1970-01-01T00:00:00Z",
        }
        self.assertFalse(self.sch._needs_gemini_checkin("pro-1", low_weekly, now, 60, 1800, settings=no_jitter_cfg))

        # 5b. Quiet hours active -> skip
        quiet_cfg = {**no_jitter_cfg, "quiet_hours_enabled": True, "quiet_hours_start": "01:00", "quiet_hours_end": "06:00"}
        self.assertFalse(
            self.sch._needs_gemini_checkin(
                "pro-1", dormant_snap, now, 60, 1800, settings=quiet_cfg, local_now=datetime(2026, 12, 13, 3, 30)
            )
        )
        self.assertTrue(
            self.sch._needs_gemini_checkin(
                "pro-1", dormant_snap, now, 60, 1800, settings=quiet_cfg, local_now=datetime(2026, 12, 13, 9, 30)
            )
        )

        # 6. Recent check-in within cooldown -> skip
        self.db.record_checkin_log(
            {
                "account_id": "pro-1",
                "pool_group": "gemini",
                "started_at": (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "status": "success",
            }
        )
        self.assertFalse(self.sch._needs_gemini_checkin("pro-1", dormant_snap, now, 60, 1800, settings=no_jitter_cfg))

    def test_stagger_jitter_recommender_and_webhooks(self) -> None:
        for slot, name in (("pro-2", "Pro #2"), ("pro-3", "Pro #3"), ("pro-4", "Pro #4")):
            self.db.upsert_account({"id": slot, "name": name, "transport": "local_only", "enabled": True})
        now = datetime.now(timezone.utc)
        # Quiet hours overnight wrap check
        qcfg = {"quiet_hours_enabled": True, "quiet_hours_start": "23:00", "quiet_hours_end": "06:00"}
        self.assertTrue(is_in_quiet_hours(qcfg, datetime(2026, 12, 13, 23, 45)))
        self.assertTrue(is_in_quiet_hours(qcfg, datetime(2026, 12, 13, 5, 15)))
        self.assertFalse(is_in_quiet_hours(qcfg, datetime(2026, 12, 13, 10, 0)))

        # Deterministic jitter stability
        j1 = deterministic_jitter_sec("pro-1", "2026-12-13T07:45:05Z", 30, 180)
        j2 = deterministic_jitter_sec("pro-1", "2026-12-13T07:45:05Z", 30, 180)
        self.assertEqual(j1, j2)
        self.assertGreaterEqual(j1, 30)
        self.assertLessEqual(j1, 180)

        # Circular 5h distance wraps across 300 minutes cleanly
        d_wrap = circular_5h_distance_min(now, now + timedelta(minutes=290))
        self.assertAlmostEqual(d_wrap, 10.0, places=2)

        # Stagger deferral: Pro #1 has 5h reset at now + 4h50m (10m away from Pro #2's proposed now + 5h)
        self.db.record_quota_snapshot(
            "pro-1",
            {
                "captured_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_weekly_rem": 0.60,
                "gemini_weekly_reset": (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_5h_rem": 0.90,
                "gemini_5h_reset": (now + timedelta(hours=4, minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
        # Pro #2 has expiring 5h (1h left, 85% remaining) & soon weekly reset -> should win recommendation!
        self.db.record_quota_snapshot(
            "pro-2",
            {
                "captured_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_weekly_rem": 0.80,
                "gemini_weekly_reset": (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_5h_rem": 0.85,
                "gemini_5h_reset": (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
        self.assertTrue(self.sch._is_stagger_deferred("pro-3", now, {"stagger_enabled": True, "stagger_min_gap_min": 60}))

        dash = compute_dashboard_analytics(self.db, time_range="7d")
        self.assertEqual(dash["recommendation"]["best_next_switch"]["account_id"], "pro-2")
        self.assertFalse(dash["stagger_status"]["clustered"])  # 70 min gap >= 30 min

        # Webhook format auto-detection
        self.assertEqual(detect_webhook_type("https://open.feishu.cn/open-apis/bot/v2/hook/abc"), "feishu")
        self.assertEqual(detect_webhook_type("https://oapi.dingtalk.com/robot/send?access_token=x"), "dingtalk")
        self.assertEqual(detect_webhook_type("https://api.telegram.org/bot123/sendMessage"), "telegram")
        _, body, hdrs = build_webhook_request("https://open.feishu.cn/hook", "T", "M")
        self.assertEqual(json.loads(body)["msg_type"], "text")
        self.assertEqual(hdrs["Content-Type"], "application/json")

        # Consecutive failure alert trigger & recovery trigger
        alerts_seen = []
        sch2 = HubScheduler(self.db, on_alert_event=lambda p: alerts_seen.append(p))
        for _ in range(3):
            h = self.db.record_account_failure("pro-2", "OAuth expired")
            sch2._handle_health_transition("pro-2", h, "OAuth expired")
        self.assertEqual(len(alerts_seen), 1)
        self.assertEqual(alerts_seen[0]["level"], "error")
        h_ok = self.db.update_account_sync_status("pro-2", "ok", "")
        sch2._handle_health_transition("pro-2", h_ok)
        self.assertEqual(len(alerts_seen), 2)
        self.assertEqual(alerts_seen[1]["level"], "info")

        # Exponential backoff on expired-reset refresh retries prevents 15s offline retry storms
        self.assertEqual(HubScheduler._reset_refresh_backoff_sec(0, 900), 60.0)
        self.assertEqual(HubScheduler._reset_refresh_backoff_sec(1, 900), 120.0)
        self.assertEqual(HubScheduler._reset_refresh_backoff_sec(2, 900), 240.0)
        self.assertEqual(HubScheduler._reset_refresh_backoff_sec(5, 900), 900.0)

        # Failed check-in attempt on pro-4 must NOT lock pro-3's stagger window; only success reserves it
        with tempfile.TemporaryDirectory() as td2:
            db3 = Database(Path(td2) / "stagger.db")
            db3.upsert_account({"id": "pro-3", "name": "Pro #3", "enabled": True})
            db3.upsert_account({"id": "pro-4", "name": "Pro #4", "enabled": True})
            sch3 = HubScheduler(db3)
            import time as _t
            sch3._last_checkin_attempt_mono["pro-4:gemini"] = _t.monotonic()
            self.assertFalse(sch3._is_stagger_deferred("pro-3", now, {"stagger_enabled": True, "stagger_min_gap_min": 60}))
            sch3._last_checkin_success_mono["pro-4:gemini"] = _t.monotonic()
            self.assertTrue(sch3._is_stagger_deferred("pro-3", now, {"stagger_enabled": True, "stagger_min_gap_min": 60}))

        # Friendly proxy/OAuth hint on transient offline sign-in error
        hinted = _format_agy_error("agy usage failed (wsl)", "Error: Please sign in to view account usage.")
        self.assertIn("TUN", hinted)

    def test_local_account_switch_fingerprint_and_guard(self) -> None:
        for slot, name in (("pro-2", "Pro #2"), ("pro-3", "Pro #3")):
            self.db.upsert_account({"id": slot, "name": name, "transport": "local_only", "enabled": True})
        now = datetime.now(timezone.utc)
        w1 = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        w2 = (now + timedelta(days=3, hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_1 = (now + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_2 = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Seed pro-1 (active locally) and pro-2 (known pool account with its own reset timestamp)
        self.db.record_quota_snapshot(
            "pro-1",
            {
                "captured_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_weekly_rem": 0.74,
                "gemini_weekly_reset": w1,
                "gemini_5h_rem": 0.82,
                "gemini_5h_reset": h5_1,
            },
        )
        self.db.record_quota_snapshot(
            "pro-2",
            {
                "captured_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "gemini_weekly_rem": 0.91,
                "gemini_weekly_reset": w2,
                "gemini_5h_rem": 0.96,
                "gemini_5h_reset": h5_2,
            },
        )

        # Case 1: Local PC switches to Pro #2 -> weekly_reset matches Pro #2 -> auto_switch!
        snap_pro2 = {
            "captured_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "gemini_weekly_rem": 0.90,
            "gemini_weekly_reset": w2,
            "gemini_5h_rem": 0.95,
            "gemini_5h_reset": h5_2,
        }
        d1 = self.sch.evaluate_local_snapshot_owner(snap_pro2, now=now)
        self.assertEqual(d1["action"], "auto_switch")
        self.assertEqual(d1["account_id"], "pro-2")
        self.assertEqual(d1["match_method"], "fingerprint_auto")

        # Case 2: Local PC switches to brand-new unseen Pro #3 (100% dormant) -> suspect_switch (protects Pro #1!)
        snap_new = {
            "captured_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "gemini_weekly_rem": 1.0,
            "gemini_weekly_reset": "1970-01-01T00:00:00Z",
            "gemini_5h_rem": 1.0,
            "gemini_5h_reset": "1970-01-01T00:00:00Z",
        }
        d2 = self.sch.evaluate_local_snapshot_owner(snap_new, now=now)
        self.assertEqual(d2["action"], "suspect_switch")

        # Simulate quarantining pending_snapshot and then user confirming bind to pro-3
        self.db.update_local_host_state({"switch_suspected": True, "pending_snapshot": snap_new})
        self.db.switch_local_active_account("pro-3", match_method="manual", commit_pending=True)
        self.assertEqual(self.db.get_local_host_state()["active_account_id"], "pro-3")
        self.assertFalse(self.db.get_local_host_state()["switch_suspected"])
        # Pro #1 must remain unpolluted at 0.74!
        self.assertAlmostEqual(self.db.get_latest_snapshot("pro-1")["gemini_weekly_rem"], 0.74, places=4)
        self.assertAlmostEqual(self.db.get_latest_snapshot("pro-3")["gemini_weekly_rem"], 1.0, places=4)

        # Case 3: Local transcript events split by switch timestamp without duplication
        before_ts = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        after_ts = (now + timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ev_list = [
            {
                "source_key": "c1:1:" + before_ts,
                "conversation_id": "c1",
                "ts": before_ts,
                "model": "gemini-4-neon-high",
                "model_family": "gemini-4-neon",
                "pool_group": "gemini",
                "input_tokens": 1000,
                "cache_read_tokens": 9000,
                "output_tokens": 200,
                "cost_usd": 0.01,
            },
            {
                "source_key": "c2:1:" + after_ts,
                "conversation_id": "c2",
                "ts": after_ts,
                "model": "gemini-4-neon-high",
                "model_family": "gemini-4-neon",
                "pool_group": "gemini",
                "input_tokens": 1000,
                "cache_read_tokens": 9000,
                "output_tokens": 200,
                "cost_usd": 0.01,
            },
        ]
        n1 = self.db.insert_local_usage_events(ev_list, fallback_account_id="pro-3")
        self.assertEqual(n1, 2)
        # Re-inserting same events inserts 0
        n2 = self.db.insert_local_usage_events(ev_list, fallback_account_id="pro-3")
        self.assertEqual(n2, 0)
        rows = {r["source_key"]: r["account_id"] for r in self.db.query_rows("SELECT source_key, account_id FROM usage_events")}
        self.assertEqual(rows["c1:1:" + before_ts], "pro-1")
        self.assertEqual(rows["c2:1:" + after_ts], "pro-3")

    def test_refund_rebound_current_5h_zero_and_3p_pricing(self) -> None:
        """Verify same-cycle Google refund doesn't trigger fake reset, current_5h=0 doesn't leak weekly %, and 3P pricing is current."""
        # 1. Updated 2026-12 3P pricing
        fam_o, grp_o, cost_o = compute_turn_cost_usd("claude-opus-5-5", "2026-12-13T00:00:00Z", 1_000_000, 0, 0)
        fam_s, grp_s, cost_s = compute_turn_cost_usd("claude-sonnet-5-5", "2026-12-13T00:00:00Z", 1_000_000, 0, 0)
        fam_f, grp_f, cost_f = compute_turn_cost_usd("claude-fable-5-2", "2026-12-13T00:00:00Z", 1_000_000, 0, 0)
        self.assertEqual((fam_o, grp_o), ("claude-opus-5-5", "3p"))
        self.assertEqual((fam_s, grp_s), ("claude-sonnet-5-5", "3p"))
        self.assertEqual((fam_f, grp_f), ("claude-fable-5-2", "3p"))
        self.assertAlmostEqual(cost_o, 4.00, places=4)
        self.assertAlmostEqual(cost_s, 2.00, places=4)
        self.assertAlmostEqual(cost_f, 8.00, places=4)

        # 2. Same-cycle pre-reservation dip & refund must net to true delta without reset_detected=1
        self.db.upsert_account({"id": "pro-3", "name": "Pro #3", "transport": "local_only", "enabled": True})
        self.db.upsert_account({"id": "pro-4", "name": "Pro #4", "transport": "local_only", "enabled": True})
        now = datetime.now(timezone.utc)
        w_rst = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_rst = (now + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t1 = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t2 = (now - timedelta(minutes=19)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t3 = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

        self.db.record_quota_snapshot(
            "pro-3",
            {"captured_at": t1, "gemini_weekly_rem": 0.9997, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 1.0, "gemini_5h_reset": h5_rst},
        )
        self.db.record_quota_snapshot(
            "pro-3",
            {"captured_at": t2, "gemini_weekly_rem": 0.9897, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.9899, "gemini_5h_reset": h5_rst},
        )
        self.db.record_quota_snapshot(
            "pro-3",
            {"captured_at": t3, "gemini_weekly_rem": 0.9996, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.9995, "gemini_5h_reset": h5_rst},
        )
        d_rows = self.db.query_rows(
            "SELECT pool, SUM(delta_fraction) AS s, MAX(reset_detected) AS r FROM quota_deltas WHERE account_id='pro-3' GROUP BY pool"
        )
        d_map = {r["pool"]: r for r in d_rows}
        self.assertAlmostEqual(d_map["gemini_weekly"]["s"], 0.0001, places=5)
        self.assertEqual(d_map["gemini_weekly"]["r"], 0)
        self.assertAlmostEqual(d_map["gemini_5h"]["s"], 0.0005, places=5)
        self.assertEqual(d_map["gemini_5h"]["r"], 0)

        # 3. Account with 84% weekly burn but 0% current 5h burn must show 0% weekly deduction in current_5h view
        w4_rst = (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.record_quota_snapshot(
            "pro-4",
            {"captured_at": t3, "gemini_weekly_rem": 0.16, "gemini_weekly_reset": w4_rst, "gemini_5h_rem": 1.0, "gemini_5h_reset": "1970-01-01T00:00:00Z"},
        )
        old_ts = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.insert_usage_events(
            "pro-4",
            [
                {
                    "source_key": f"p4:{i}:{old_ts}",
                    "conversation_id": "p4c",
                    "ts": old_ts,
                    "model": "gemini-4-neon-xhigh",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 100_000,
                    "cache_read_tokens": 1_900_000,
                    "output_tokens": 10_000,
                    "cost_usd": 0.735,
                }
                for i in range(135)
            ],
        )
        dash5h = compute_dashboard_analytics(self.db, account_ids=["pro-4"], time_range="current_5h")
        k5 = dash5h["kpis"]
        self.assertEqual(k5["window_cost_usd"], 0.0)
        self.assertEqual(k5["window_weekly_deduction_pct"], 0.0)
        self.assertEqual(k5["window_h5_deduction_pct"], 0.0)
        self.assertGreater(k5["billing_mix"]["cache_read_tokens"], 0)
        self.assertTrue(len(dash5h["capacity_table_baseline"]) >= 3)

        # 4. 1% check-in reservation hold ($0.016-$0.05) must NOT corrupt weekly ($4.54) or 5h ($1.60) pool value!
        ping_ts = (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.record_quota_snapshot(
            "pro-3",
            {"captured_at": ping_ts, "gemini_weekly_rem": 0.99, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.99, "gemini_5h_reset": h5_rst},
        )
        self.db.insert_usage_events(
            "pro-3",
            [
                {
                    "source_key": f"p3ping:{i}:{ping_ts}",
                    "conversation_id": "p3ping",
                    "ts": ping_ts,
                    "model": "gemini-4-hydrogen-low",
                    "model_family": "gemini-4-hydrogen",
                    "pool_group": "gemini",
                    "input_tokens": 10_000,
                    "cache_read_tokens": 0,
                    "output_tokens": 50,
                    "cost_usd": 0.016,
                }
                for i in range(2)
            ],
        )
        self.db.record_quota_snapshot(
            "pro-4",
            {"captured_at": ping_ts, "gemini_weekly_rem": 0.15, "gemini_weekly_reset": w4_rst, "gemini_5h_rem": 0.99, "gemini_5h_reset": h5_rst},
        )
        self.db.insert_usage_events(
            "pro-4",
            [
                {
                    "source_key": f"p4ping:0:{ping_ts}",
                    "conversation_id": "p4ping",
                    "ts": ping_ts,
                    "model": "gemini-4-hydrogen-low",
                    "model_family": "gemini-4-hydrogen",
                    "pool_group": "gemini",
                    "input_tokens": 10_000,
                    "cache_read_tokens": 0,
                    "output_tokens": 50,
                    "cost_usd": 0.016,
                }
            ],
        )
        d_p3 = compute_dashboard_analytics(self.db, account_ids=["pro-3"], time_range="7d")
        self.assertEqual(d_p3["calibration_mode"], "tier_fallback")
        self.assertGreater(d_p3["kpis"]["weekly_pool_value_usd"], 100.0)
        self.assertGreater(d_p3["kpis"]["h5_pool_value_usd"], 20.0)

        d_p4 = compute_dashboard_analytics(self.db, account_ids=["pro-4"], time_range="7d")
        self.assertGreater(d_p4["kpis"]["weekly_pool_value_usd"], 100.0)
        self.assertGreater(d_p4["kpis"]["h5_pool_value_usd"], 20.0)
        self.assertAlmostEqual(d_p4["kpis"]["ratio_5h_to_weekly"], 4.0, places=1)

        # 5. Distorted early 5h ratio (e.g. 12% deduction with $2.10 spend -> 8.3x) must be guarded in tier_fallback too!
        self.db.record_quota_snapshot(
            "pro-4",
            {"captured_at": ping_ts, "gemini_weekly_rem": 0.15, "gemini_weekly_reset": w4_rst, "gemini_5h_rem": 0.85, "gemini_5h_reset": h5_rst},
        )
        self.db.insert_usage_events(
            "pro-4",
            [
                {
                    "source_key": f"p4hold:{i}:{ping_ts}",
                    "conversation_id": "p4hold",
                    "ts": ping_ts,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 50_000,
                    "cache_read_tokens": 500_000,
                    "output_tokens": 5_000,
                    "cost_usd": 0.35,
                }
                for i in range(6)
            ],
        )
        d_p3_guard = compute_dashboard_analytics(self.db, account_ids=["pro-3"], time_range="current_cycle")
        self.assertEqual(d_p3_guard["calibration_mode"], "tier_fallback")
        self.assertGreater(d_p3_guard["kpis"]["h5_pool_value_usd"], 20.0)
        self.assertAlmostEqual(d_p3_guard["kpis"]["ratio_5h_to_weekly"], 4.0, places=1)

    def test_local_baseline_excludes_instabox_while_quota_includes_all(self) -> None:
        """Verify local 30d cache baseline excludes instabox low-hit bot logs while ALL pool quotas remain summed."""
        now = datetime.now(timezone.utc)
        ts = (now - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        w_rst = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_rst = (now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.upsert_account({"id": "pro-1", "transport": "wsl", "enabled": True})
        self.db.upsert_account({"id": "pro-2", "transport": "instabox", "enabled": True})
        self.db.upsert_account({"id": "pro-3", "transport": "wsl", "enabled": True})

        # Record quota snapshots for ALL 3 accounts (pro-1 50%, pro-2 instabox 80%, pro-3 100% -> sum = 2.30)
        self.db.record_quota_snapshot("pro-1", {"captured_at": ts, "gemini_weekly_rem": 0.50, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.60, "gemini_5h_reset": h5_rst})
        self.db.record_quota_snapshot("pro-2", {"captured_at": ts, "gemini_weekly_rem": 0.80, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.90, "gemini_5h_reset": h5_rst})
        self.db.record_quota_snapshot("pro-3", {"captured_at": ts, "gemini_weekly_rem": 1.00, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 1.00, "gemini_5h_reset": h5_rst})

        # pro-1: 1M tokens at 96% cache hit (960k cache, 40k fresh input)
        self.db.insert_usage_events(
            "pro-1",
            [
                {
                    "source_key": f"p1b:{i}",
                    "conversation_id": "p1b",
                    "ts": ts,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 8_000,
                    "cache_read_tokens": 192_000,
                    "output_tokens": 0,
                    "cost_usd": 0.1,
                }
                for i in range(5)
            ],
        )
        # pro-2 (instabox): 1M tokens at 80% cache hit (800k cache, 200k fresh input)
        self.db.insert_usage_events(
            "pro-2",
            [
                {
                    "source_key": f"p2b:{i}",
                    "conversation_id": "p2b",
                    "ts": ts,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 40_000,
                    "cache_read_tokens": 160_000,
                    "output_tokens": 0,
                    "cost_usd": 0.2,
                }
                for i in range(5)
            ],
        )

        # 1. All-pool view: quota sum INCLUDES instabox (0.50+0.80+1.00=2.30), baseline stays pure local 96.0%!
        d_all = compute_dashboard_analytics(self.db, time_range="7d")
        self.assertAlmostEqual(d_all["kpis"]["scope_weekly_rem_sum"], 2.30, places=4)
        self.assertAlmostEqual(d_all["kpis"]["scope_h5_rem_sum"], 2.50, places=4)
        bm_all = d_all["kpis"]["baseline_mix"]
        self.assertEqual(bm_all["source"], "local_30d")
        self.assertEqual(bm_all["tokens"], 1_000_000)
        self.assertAlmostEqual(bm_all["cache_hit_rate_pct"], 96.0, places=1)

        # 2. Dormant dev account pro-3 also uses pure local 30d baseline (96.0%, not dragged down by instabox)
        d_p3 = compute_dashboard_analytics(self.db, account_ids=["pro-3"], time_range="7d")
        self.assertEqual(d_p3["kpis"]["baseline_mix"]["source"], "local_30d")
        self.assertAlmostEqual(d_p3["kpis"]["baseline_mix"]["cache_hit_rate_pct"], 96.0, places=1)

        # 3. Single instabox account pro-2 uses its own self_30d baseline (80.0%)
        d_p2 = compute_dashboard_analytics(self.db, account_ids=["pro-2"], time_range="7d")
        self.assertEqual(d_p2["kpis"]["baseline_mix"]["source"], "self_30d")
        self.assertAlmostEqual(d_p2["kpis"]["baseline_mix"]["cache_hit_rate_pct"], 80.0, places=1)

    def test_low_burn_calibration_guard_and_switch_grace_attribution(self) -> None:
        """Verify small-burn accounts borrow reliable pool Pro baseline, Day-0 early bootstrap still works,
        and manual bind backfills uncommitted turns executed right before clicking bind."""
        self.db.upsert_account({"id": "pro-4", "name": "Pro #4", "transport": "local_only", "enabled": True})
        now = datetime.now(timezone.utc)
        w_rst1 = (now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        w_rst4 = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_rst4 = (now + timedelta(hours=3, minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_old = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1. Day-0 user with ONLY 1 account at 6% weekly burn ($7.20, 12 turns) still gets early bootstrap (~$120)
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_now, "gemini_weekly_rem": 0.94, "gemini_weekly_reset": w_rst1, "gemini_5h_rem": 0.90, "gemini_5h_reset": h5_rst4},
        )
        self.db.insert_usage_events(
            "pro-1",
            [
                {
                    "source_key": f"day0:{i}",
                    "conversation_id": "day0",
                    "ts": t_old,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 100_000,
                    "cache_read_tokens": 1_000_000,
                    "output_tokens": 10_000,
                    "cost_usd": 0.60,
                }
                for i in range(12)
            ],
        )
        d_day0 = compute_dashboard_analytics(self.db, account_ids=["pro-1"], time_range="current_cycle")
        self.assertEqual(d_day0["calibration_mode"], "bootstrap")
        self.assertAlmostEqual(d_day0["kpis"]["weekly_pool_value_usd"], 120.0, places=0)

        # 2. Now make pro-1 a high-confidence calibrated Pro account (90% weekly burn, $108, 120 turns)
        #    and pro-4 a freshly switched account with noisy 4.5% weekly / 14.7% 5h burn ($2.70, 25 turns -> $60/$18 naive!)
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_now, "gemini_weekly_rem": 0.10, "gemini_weekly_reset": w_rst1, "gemini_5h_rem": 0.999, "gemini_5h_reset": h5_rst4},
        )
        self.db.insert_usage_events(
            "pro-1",
            [
                {
                    "source_key": f"p1full:{i}",
                    "conversation_id": "p1full",
                    "ts": t_old,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 50_000,
                    "cache_read_tokens": 900_000,
                    "output_tokens": 5_000,
                    "cost_usd": 0.84,
                }
                for i in range(120)
            ],
        )
        self.db.record_quota_snapshot(
            "pro-4",
            {"captured_at": t_old, "gemini_weekly_rem": 1.0, "gemini_weekly_reset": w_rst4, "gemini_5h_rem": 1.0, "gemini_5h_reset": h5_rst4},
        )
        self.db.record_quota_snapshot(
            "pro-4",
            {"captured_at": t_now, "gemini_weekly_rem": 0.955, "gemini_weekly_reset": w_rst4, "gemini_5h_rem": 0.853, "gemini_5h_reset": h5_rst4},
        )
        self.db.insert_usage_events(
            "pro-4",
            [
                {
                    "source_key": f"p4small:{i}",
                    "conversation_id": "p4small",
                    "ts": (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 20_000,
                    "cache_read_tokens": 100_000,
                    "output_tokens": 1_000,
                    "cost_usd": 0.108,
                }
                for i in range(25)
            ],
        )

        # pro-4 single view on BOTH current_cycle AND 7d must borrow ~$120/$30 tier_fallback (NOT $60/$18!)
        for rng in ("current_cycle", "7d", "current_5h"):
            d_p4 = compute_dashboard_analytics(self.db, account_ids=["pro-4"], time_range=rng)
            self.assertEqual(d_p4["calibration_mode"], "tier_fallback", msg=f"range={rng}")
            self.assertGreater(d_p4["kpis"]["weekly_pool_value_usd"], 110.0, msg=f"range={rng}")
            self.assertGreater(d_p4["kpis"]["h5_pool_value_usd"], 26.0, msg=f"range={rng}")

        # Pool-wide ALL view must NOT let noisy pro-4 (14.7% 5h / $2.70) drag pooled 5h value down to $18!
        d_all = compute_dashboard_analytics(self.db, account_ids=None, time_range="current_cycle")
        self.assertGreater(d_all["kpis"]["weekly_pool_value_usd"], 115.0)
        self.assertGreater(d_all["kpis"]["h5_pool_value_usd"], 28.0)

        # 3. Manual bind grace window: uncommitted turn 9s before clicking bind routes to new account
        prev_sync = (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.update_local_host_state({"active_account_id": "pro-1", "last_sync_at": prev_sync, "last_sync_status": "ok"})
        # Simulate user running /compact 9s before clicking bind to pro-4
        compact_ts = (now - timedelta(seconds=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.switch_local_active_account("pro-4", match_method="manual", commit_pending=False)
        n_ins = self.db.insert_local_usage_events(
            [
                {
                    "source_key": f"compact:{compact_ts}",
                    "conversation_id": "conv-compact",
                    "ts": compact_ts,
                    "model": "gemini-4-neon-xhigh",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 430_000,
                    "cache_read_tokens": 0,
                    "output_tokens": 4_000,
                    "cost_usd": 1.35,
                }
            ],
            fallback_account_id="pro-4",
        )
        self.assertEqual(n_ins, 1)
        owner = self.db.query_rows("SELECT account_id FROM usage_events WHERE source_key = ?", (f"compact:{compact_ts}",))[0]["account_id"]
        self.assertEqual(owner, "pro-4")

    def test_per_account_current_cycle_and_5h_window_isolation(self) -> None:
        """In `current_cycle` and `current_5h`, every account card and pooled aggregation must use each
        account's OWN active cycle start rather than sharing `min(cycle_starts)` across the pool."""
        self.db.upsert_account({"id": "pro-2", "name": "Pro #2", "transport": "wsl", "enabled": True})
        self.db.upsert_account({"id": "pro-3", "name": "Pro #3", "transport": "wsl", "enabled": True})
        now = datetime.now(timezone.utc)
        t_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        # pro-1: weekly JUST refreshed 5h ago (reset in 6d19h), 5h active started 3h ago (reset in 2h)
        w1_rst = (now + timedelta(days=6, hours=19)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_1_rst = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_now, "gemini_weekly_rem": 0.91, "gemini_weekly_reset": w1_rst, "gemini_5h_rem": 0.71, "gemini_5h_reset": h5_1_rst},
        )
        # pro-2: weekly refreshed 1d ago, 5h is DORMANT (100% untouched!)
        w2_rst = (now + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.record_quota_snapshot(
            "pro-2",
            {"captured_at": t_now, "gemini_weekly_rem": 0.96, "gemini_weekly_reset": w2_rst, "gemini_5h_rem": 1.0, "gemini_5h_reset": (now + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        )
        # pro-3: older weekly cycle started 6.5 days ago (reset in 12h), 5h started 1h ago
        w3_rst = (now + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_3_rst = (now + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.record_quota_snapshot(
            "pro-3",
            {"captured_at": t_now, "gemini_weekly_rem": 0.05, "gemini_weekly_reset": w3_rst, "gemini_5h_rem": 0.88, "gemini_5h_reset": h5_3_rst},
        )

        # Previous-week events on pro-1 ($90) & pro-2 ($60) 3 days ago -> MUST NOT appear in current_cycle!
        old_3d = (now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        # Previous-5h event on pro-2 ($2.00) 2 hours ago (inside pro-1's active 5h, but pro-2's 5h is dormant!)
        old_2h = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        # Current-cycle & current-5h fresh events
        cur_1h = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cur_30m = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def _mk(key: str, ts: str, cost: float, inp: int = 10_000, ca: int = 190_000) -> dict:
            return {
                "source_key": key,
                "conversation_id": key,
                "ts": ts,
                "model": "gemini-4-neon",
                "model_family": "gemini-4-neon",
                "pool_group": "gemini",
                "input_tokens": inp,
                "cache_read_tokens": ca,
                "output_tokens": 1_000,
                "cost_usd": cost,
            }

        self.db.insert_usage_events("pro-1", [_mk("p1old", old_3d, 90.0), _mk("p1new", cur_1h, 8.26)])
        self.db.insert_usage_events("pro-2", [_mk("p2old", old_3d, 60.0), _mk("p2curw", old_2h, 4.31)])
        self.db.insert_usage_events("pro-3", [_mk("p3curw", old_3d, 110.0), _mk("p3cur5", cur_30m, 2.27)])

        # 1. ALL scope + current_cycle: pro-1 card=$8.26 (NOT $98.26), pro-2 card=$4.31 (NOT $64.31), pro-3 card=$112.27
        d_all_w = compute_dashboard_analytics(self.db, account_ids=None, time_range="current_cycle")
        cards_w = {a["id"]: a["range_stats"] for a in d_all_w["accounts"]}
        self.assertAlmostEqual(cards_w["pro-1"]["cost_usd"], 8.26, places=2)
        self.assertEqual(cards_w["pro-1"]["turns"], 1)
        self.assertAlmostEqual(cards_w["pro-2"]["cost_usd"], 4.31, places=2)
        self.assertEqual(cards_w["pro-2"]["turns"], 1)
        self.assertAlmostEqual(cards_w["pro-3"]["cost_usd"], 112.27, places=2)
        self.assertEqual(cards_w["pro-3"]["turns"], 2)
        # Pooled daily_series / model_breakdown must ALSO exclude pro-1 & pro-2's expired old-week turns!
        daily_sum = sum(r["cost_usd"] for r in d_all_w["daily_series"])
        self.assertAlmostEqual(daily_sum, 8.26 + 4.31 + 112.27, places=2)

        # 2. ALL scope + current_5h: dormant pro-2 MUST be $0.00 (0 turns), NOT $4.31!
        d_all_5h = compute_dashboard_analytics(self.db, account_ids=None, time_range="current_5h")
        cards_5h = {a["id"]: a["range_stats"] for a in d_all_5h["accounts"]}
        self.assertAlmostEqual(cards_5h["pro-1"]["cost_usd"], 8.26, places=2)
        self.assertAlmostEqual(cards_5h["pro-2"]["cost_usd"], 0.0, places=2)
        self.assertEqual(cards_5h["pro-2"]["turns"], 0)
        self.assertAlmostEqual(cards_5h["pro-3"]["cost_usd"], 2.27, places=2)
        self.assertEqual(cards_5h["pro-3"]["turns"], 1)
        daily_5h_sum = sum(r["cost_usd"] for r in d_all_5h["daily_series"])
        self.assertAlmostEqual(daily_5h_sum, 8.26 + 2.27, places=2)

        # 3. Single-account scope (pro-1) + current_cycle: sibling card pro-3 STILL keeps its own full weekly $112.27!
        d_p1_w = compute_dashboard_analytics(self.db, account_ids=["pro-1"], time_range="current_cycle")
        cards_p1 = {a["id"]: a["range_stats"] for a in d_p1_w["accounts"]}
        self.assertAlmostEqual(cards_p1["pro-1"]["cost_usd"], 8.26, places=2)
        self.assertAlmostEqual(cards_p1["pro-3"]["cost_usd"], 112.27, places=2)

    def test_ssh_wrapper_hardening_and_baseline_exclusion(self) -> None:
        """SSH transport supports strict known_hosts, run_as privilege drop, and remote_home;
        exclude_from_local_baseline keeps non-coding SSH/bot nodes out of local 30d hit rate while summing quota."""
        # 1. Default SSH wrapper preserves accept-new fallback
        cmd_plain = _build_remote_wrapper(
            "ssh",
            {"ssh_host": "203.0.113.10", "ssh_port": 2222, "ssh_user": "ubuntu"},
            "agy usage --json",
        )
        self.assertIn("StrictHostKeyChecking=accept-new", cmd_plain)
        self.assertNotIn("runuser", cmd_plain[-1])
        self.assertIn("ubuntu@203.0.113.10", cmd_plain)

        # 2. Hardened SSH with strict known_hosts (incl. space), ssh_run_as & remote_home
        cmd_hard = _build_remote_wrapper(
            "ssh",
            {
                "ssh_host": "203.0.113.10",
                "ssh_port": 22,
                "ssh_user": "root",
                "ssh_key": "/tmp/test_key",
                "ssh_known_hosts": "/tmp/my hosts/known_hosts",
                "ssh_run_as": "botuser",
                "remote_home": "/data/home",
            },
            "/data/home/.local/bin/agy usage --json",
        )
        self.assertIn("StrictHostKeyChecking=yes", cmd_hard)
        self.assertNotIn("StrictHostKeyChecking=accept-new", cmd_hard)
        self.assertTrue(any('UserKnownHostsFile="/tmp/my hosts/known_hosts"' in arg for arg in cmd_hard))
        self.assertIn("-i", cmd_hard)
        self.assertIn("runuser -u botuser -- bash -lc", cmd_hard[-1])
        self.assertIn("sudo -n -u botuser -- bash -lc", cmd_hard[-1])
        self.assertIn("export HOME=/data/home;", cmd_hard[-1])

        # 3. ssh_run_as == ssh_user avoids redundant runuser wrapper
        cmd_same = _build_remote_wrapper(
            "ssh",
            {"ssh_host": "203.0.113.10", "ssh_user": "botuser", "ssh_run_as": "botuser", "remote_home": "/data/home"},
            "agy usage --json",
        )
        self.assertNotIn("runuser", cmd_same[-1])
        self.assertIn("export HOME=/data/home;", cmd_same[-1])

        # 4. Analytics: SSH bot with exclude_from_local_baseline=True adds quota but does NOT dilute local_30d hit rate
        self.db.upsert_account(
            {
                "id": "pro-2",
                "name": "SSH Bot",
                "transport": "ssh",
                "transport_config": {"ssh_host": "203.0.113.10", "exclude_from_local_baseline": True},
                "enabled": True,
                "checkin_enabled": False,
            }
        )
        now = datetime.now(timezone.utc)
        t_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        t_1h = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        w_rst = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_rst = (now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_now, "gemini_weekly_rem": 0.60, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.80, "gemini_5h_reset": h5_rst},
        )
        self.db.record_quota_snapshot(
            "pro-2",
            {"captured_at": t_now, "gemini_weekly_rem": 0.90, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 1.00, "gemini_5h_reset": h5_rst},
        )
        # pro-1 (local coding): 95% cache hit (50k fresh, 950k cache per turn x 10 = 10M tokens)
        self.db.insert_usage_events(
            "pro-1",
            [
                {
                    "source_key": f"dev:{i}",
                    "conversation_id": "dev",
                    "ts": t_1h,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 50_000,
                    "cache_read_tokens": 950_000,
                    "output_tokens": 5_000,
                    "cost_usd": 0.37,
                }
                for i in range(10)
            ],
        )
        # pro-2 (SSH bot): 60% cache hit (400k fresh, 600k cache per turn x 10 = 10M tokens)
        self.db.insert_usage_events(
            "pro-2",
            [
                {
                    "source_key": f"bot:{i}",
                    "conversation_id": "bot",
                    "ts": t_1h,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 400_000,
                    "cache_read_tokens": 600_000,
                    "output_tokens": 5_000,
                    "cost_usd": 1.37,
                }
                for i in range(10)
            ],
        )

        # ALL pool: quota sum = 0.60 + 0.90 = 1.50, while baseline_mix stays strictly local_30d = 95.0%
        d_all = compute_dashboard_analytics(self.db, account_ids=None, time_range="7d")
        self.assertEqual(d_all["kpis"]["baseline_mix"]["source"], "local_30d")
        self.assertAlmostEqual(d_all["kpis"]["baseline_mix"]["cache_hit_rate_pct"], 95.0, places=1)
        self.assertAlmostEqual(d_all["kpis"]["scope_weekly_rem_sum"], 1.50, places=2)
        self.assertAlmostEqual(d_all["kpis"]["scope_h5_rem_sum"], 1.80, places=2)

        # Single view on pro-2 (SSH bot): baseline_mix uses its own self_30d = 60.0%
        d_bot = compute_dashboard_analytics(self.db, account_ids=["pro-2"], time_range="7d")
        self.assertEqual(d_bot["kpis"]["baseline_mix"]["source"], "self_30d")
        self.assertAlmostEqual(d_bot["kpis"]["baseline_mix"]["cache_hit_rate_pct"], 60.0, places=1)

    def test_mid_cycle_bonus_reset_preserves_calibration(self) -> None:
        """Promotional/holiday mid-cycle resets (quota refilled to 100% while reset_time stays identical)
        must NOT record huge negative deltas or mix pre-reset spend into post-reset current_cycle calibration."""
        now = datetime.now(timezone.utc)
        w_rst = (now + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h5_rst = (now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_d3 = (now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_d2 = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_pre = (now - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_refill = (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_post = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1. Pre-reset cycle: burn 99% weekly ($118.80 at $120/100%)
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_d3, "gemini_weekly_rem": 1.00, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 1.00, "gemini_5h_reset": h5_rst},
        )
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_pre, "gemini_weekly_rem": 0.01, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.90, "gemini_5h_reset": h5_rst},
        )
        # 2. Holiday bonus refill: SAME w_rst, remaining jumps 0.01 -> 1.0061 (backend slight overfill!)
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_refill, "gemini_weekly_rem": 1.0061, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.90, "gemini_5h_reset": h5_rst},
        )
        # 3. Post-refill spend: burn 25% weekly ($30.00 at $120/100%)
        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_now, "gemini_weekly_rem": 0.75, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.15, "gemini_5h_reset": h5_rst},
        )

        # Insert matching usage events: $118.80 pre-refill (40 turns) + $30.00 post-refill (40 turns)
        pre_events = [
            {
                "source_key": f"pre:{i}",
                "conversation_id": "pre",
                "ts": t_d2,
                "model": "gemini-4-neon",
                "model_family": "gemini-4-neon",
                "pool_group": "gemini",
                "input_tokens": 50_000,
                "cache_read_tokens": 950_000,
                "output_tokens": 5_000,
                "cost_usd": 118.80 / 40,
            }
            for i in range(40)
        ]
        post_events = [
            {
                "source_key": f"post:{i}",
                "conversation_id": "post",
                "ts": t_post,
                "model": "gemini-4-neon",
                "model_family": "gemini-4-neon",
                "pool_group": "gemini",
                "input_tokens": 20_000,
                "cache_read_tokens": 380_000,
                "output_tokens": 2_000,
                "cost_usd": 30.00 / 40,
            }
            for i in range(40)
        ]
        self.db.insert_usage_events("pro-1", pre_events + post_events)

        # Check deltas: NO negative wipeout; net 7d weekly delta = 0.99 + 0.25 = 1.24 (not 0.25!)
        d_rows = self.db.query_rows(
            "SELECT delta_fraction, reset_detected FROM quota_deltas WHERE account_id='pro-1' AND pool='gemini_weekly' ORDER BY id ASC"
        )
        self.assertTrue(all(r["delta_fraction"] >= -1e-7 for r in d_rows))
        self.assertEqual(sum(r["reset_detected"] for r in d_rows), 1)
        self.assertAlmostEqual(sum(r["delta_fraction"] for r in d_rows), 1.24, places=3)

        # Both 7d Delta Mode AND current_cycle Bootstrap Mode must stay right at $120 (NOT $595!)
        d_7d = compute_dashboard_analytics(self.db, account_ids=["pro-1"], time_range="7d")
        self.assertEqual(d_7d["calibration_mode"], "delta")
        self.assertAlmostEqual(d_7d["kpis"]["weekly_pool_value_usd"], 120.0, delta=1.5)
        self.assertAlmostEqual(d_7d["kpis"]["window_weekly_deduction_pct"], 124.0, delta=0.5)

        d_cur = compute_dashboard_analytics(self.db, account_ids=["pro-1"], time_range="current_cycle")
        self.assertEqual(d_cur["calibration_mode"], "bootstrap")
        self.assertAlmostEqual(d_cur["kpis"]["weekly_pool_value_usd"], 120.0, delta=1.5)
        self.assertAlmostEqual(d_cur["kpis"]["window_cost_usd"], 30.0, delta=0.1)
        self.assertAlmostEqual(d_cur["kpis"]["window_weekly_deduction_pct"], 25.0, delta=0.2)

        # 4. Mid-cycle blank reset_time blink (e.g. 5h stays ~26% while weekly hits 0%) must NOT fire fake reset
        from db import compute_pool_delta
        d_blink_out = compute_pool_delta(0.2590, 0.2671, h5_rst, "")
        self.assertIsNotNone(d_blink_out)
        self.assertFalse(d_blink_out[1])
        self.assertAlmostEqual(d_blink_out[0], -0.0081, places=4)
        d_blink_back = compute_pool_delta(0.2671, 0.2591, "", h5_rst)
        self.assertIsNotNone(d_blink_back)
        self.assertFalse(d_blink_back[1])
        self.assertAlmostEqual(d_blink_back[0], 0.0080, places=4)

        # 5. Verify legacy DB auto-heal migration fixes corrupted negative deltas on startup
        with self.db._connect() as conn:
            conn.execute("UPDATE quota_deltas SET delta_fraction = -0.99, reset_detected = 0 WHERE reset_detected = 1")
            conn.execute("DELETE FROM settings WHERE key = 'delta_logic_version'")
        reopened = Database(self.db.db_path)
        healed_sum = reopened.query_rows(
            "SELECT SUM(delta_fraction) AS s FROM quota_deltas WHERE account_id='pro-1' AND pool='gemini_weekly'"
        )[0]["s"]
        self.assertAlmostEqual(healed_sum, 1.24, places=3)

    def test_ssh_transient_retry_and_soft_error_severity(self) -> None:
        """SSH wrapper includes keepalive & ConnectionAttempts; transient SSH timeouts auto-retry once
        on usage and rc=255 check-in (never double-firing rc=1); analytics softens 1st transient error."""
        import subprocess
        from unittest.mock import patch
        import collectors as col

        # 1. Keepalive & connection attempts flags present
        ssh_cmd = _build_remote_wrapper("ssh", {"ssh_host": "203.0.113.10", "ssh_user": "root"}, "agy usage --json")
        self.assertIn("ConnectionAttempts=2", ssh_cmd)
        self.assertIn("ServerAliveInterval=10", ssh_cmd)
        self.assertIn("ServerAliveCountMax=3", ssh_cmd)

        # 2. fetch_account_usage retries once on ssh_dispatch_run_fatal timeout and succeeds
        ssh_acc = {
            "id": "pro-2",
            "name": "SSH Node",
            "transport": "ssh",
            "transport_config": {"ssh_host": "203.0.113.10", "ssh_user": "root"},
        }
        usage_ok_json = json.dumps(
            {
                "status": "SUCCESS",
                "command": {
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "buckets": [
                                    {"id": "gemini-weekly", "remaining_fraction": 0.9, "reset_time": "2026-12-30T00:00:00Z"},
                                    {"id": "gemini-5h", "remaining_fraction": 0.8, "reset_time": "2026-12-25T10:00:00Z"},
                                ],
                            }
                        ]
                    }
                },
            }
        )
        calls = []

        def fake_usage_run(cmd, timeout=60):
            calls.append(cmd)
            if len(calls) == 1:
                return subprocess.CompletedProcess(
                    cmd, 255, "", "ssh_dispatch_run_fatal: Connection to 203.0.113.10 port 22: Connection timed out"
                )
            return subprocess.CompletedProcess(cmd, 0, usage_ok_json, "")

        with patch.object(col, "_run_subprocess", side_effect=fake_usage_run), patch.object(col.time, "sleep"):
            snap = col.fetch_account_usage(ssh_acc)
        self.assertEqual(len(calls), 2)
        self.assertAlmostEqual(snap["gemini_weekly_rem"], 0.9, places=3)

        # 3. trigger_account_checkin retries on rc=255 transport drop, but NEVER retries on rc=1 remote agy error
        checkin_ok_json = json.dumps({"status": "SUCCESS", "response": "OK", "usage": {"input_tokens": 100, "output_tokens": 5}})
        c_calls = []

        def fake_checkin_255(cmd, timeout=90):
            c_calls.append(cmd)
            if len(c_calls) == 1:
                return subprocess.CompletedProcess(cmd, 255, "", "ssh_dispatch_run_fatal: Connection timed out")
            return subprocess.CompletedProcess(cmd, 0, checkin_ok_json, "")

        with patch.object(col, "_run_subprocess", side_effect=fake_checkin_255), patch.object(col.time, "sleep"):
            cres = col.trigger_account_checkin(ssh_acc)
        self.assertEqual(len(c_calls), 2)
        self.assertEqual(cres["status"], "success")

        rc1_calls = []

        def fake_checkin_rc1(cmd, timeout=90):
            rc1_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, "", "error: connection timed out while streaming")

        with patch.object(col, "_run_subprocess", side_effect=fake_checkin_rc1), patch.object(col.time, "sleep"):
            with self.assertRaises(RuntimeError):
                col.trigger_account_checkin(ssh_acc)
        self.assertEqual(len(rc1_calls), 1)

        # 4. Analytics sync_error_severity: 1st transient -> "transient"; 2nd -> "error"; 1st hard -> "error"
        self.db.upsert_account({"id": "pro-2", "name": "SSH Node", "transport": "ssh", "enabled": True})
        self.db.record_account_failure(
            "pro-2", "agy usage failed (ssh): ssh_dispatch_run_fatal: Connection to 203.0.113.10 port 22: Connection timed out"
        )
        d1 = compute_dashboard_analytics(self.db, time_range="7d")
        a1 = next(a for a in d1["accounts"] if a["id"] == "pro-2")
        self.assertEqual(a1["sync_error_severity"], "transient")

        self.db.record_account_failure(
            "pro-2", "agy usage failed (ssh): ssh_dispatch_run_fatal: Connection to 203.0.113.10 port 22: Connection timed out"
        )
        d2 = compute_dashboard_analytics(self.db, time_range="7d")
        a2 = next(a for a in d2["accounts"] if a["id"] == "pro-2")
        self.assertEqual(a2["sync_error_severity"], "error")

        self.db.update_account_sync_status("pro-2", "ok", "")
        self.db.record_account_failure("pro-2", "agy usage failed (instabox): ib: HTTP 401: API key was revoked")
        d3 = compute_dashboard_analytics(self.db, time_range="7d")
        a3 = next(a for a in d3["accounts"] if a["id"] == "pro-2")
        self.assertEqual(a3["sync_error_severity"], "error")

        self.db.update_account_sync_status("pro-2", "ok", "")
        self.db.record_account_failure("pro-2", "check-in: agy check-in failed: User location is not supported")
        d4 = compute_dashboard_analytics(self.db, time_range="7d")
        a4 = next(a for a in d4["accounts"] if a["id"] == "pro-2")
        self.assertEqual(a4["sync_error_severity"], "error")

    def test_stagger_timeline_slots_wait_until_and_bot_exclusion(self) -> None:
        """Accounts with checkin_enabled=False must NOT block stagger slots or trigger cluster warnings,
        while still appearing on timeline_slots; deferred dormant accounts expose exact stagger_wait_until."""
        now = datetime.now(timezone.utc)
        t_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        w_rst = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # pro-1: auto-checkin ON, active 5h reset in 4h40m (only 20m away from now+5h!)
        self.db.upsert_account({"id": "pro-1", "name": "Pro #1", "transport": "wsl", "enabled": True, "checkin_enabled": True})
        # pro-2: non-checkin remote node with checkin_enabled=False, active 5h reset in 4h45m (5m from pro-1!)
        self.db.upsert_account({"id": "pro-2", "name": "Bot", "transport": "ssh", "enabled": True, "checkin_enabled": False})
        # pro-3: auto-checkin ON, dormant (100% untouched) -> should be deferred by pro-1 (~40m wait)
        self.db.upsert_account({"id": "pro-3", "name": "Pro #3", "transport": "wsl", "enabled": True, "checkin_enabled": True})

        self.db.record_quota_snapshot(
            "pro-1",
            {"captured_at": t_now, "gemini_weekly_rem": 0.8, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.9, "gemini_5h_reset": (now + timedelta(hours=4, minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        )
        self.db.record_quota_snapshot(
            "pro-2",
            {"captured_at": t_now, "gemini_weekly_rem": 0.9, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 0.95, "gemini_5h_reset": (now + timedelta(hours=4, minutes=45)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        )
        self.db.record_quota_snapshot(
            "pro-3",
            {"captured_at": t_now, "gemini_weekly_rem": 0.95, "gemini_weekly_reset": w_rst, "gemini_5h_rem": 1.0, "gemini_5h_reset": "1970-01-01T00:00:00Z"},
        )

        # Scheduler stagger check: pro-2 (checkin_enabled=False) alone must NOT defer pro-3 if pro-1 is disabled
        dash = compute_dashboard_analytics(self.db, time_range="7d")
        stag = dash["stagger_status"]
        # Both pro-1 and pro-2 appear on visual timeline_slots, sorted by remaining_min
        self.assertEqual([s["account_id"] for s in stag["timeline_slots"]], ["pro-1", "pro-2"])
        # Because pro-2 has checkin_enabled=False, it does NOT create a fake cluster warning with pro-1!
        self.assertFalse(stag["clustered"])
        self.assertEqual(stag["active_5h_count"], 1)
        # pro-3 is deferred by pro-1 (4h40m reset vs 5h00m proposed -> needs ~40m wait to clear 60m target gap)
        a3 = next(a for a in dash["accounts"] if a["id"] == "pro-3")
        self.assertTrue(bool(a3["stagger_wait_until"]))
        from db import parse_iso
        wait_dt = parse_iso(a3["stagger_wait_until"])
        self.assertIsNotNone(wait_dt)
        wait_min = (wait_dt - now).total_seconds() / 60.0
        self.assertGreaterEqual(wait_min, 38.0)
        self.assertLessEqual(wait_min, 43.0)

        # Verify scheduler also ignores checkin_enabled=False when evaluating pro-3 vs pro-2 only
        self.db.upsert_account({"id": "pro-1", "name": "Pro #1", "transport": "wsl", "enabled": False, "checkin_enabled": True})
        self.assertFalse(self.sch._is_stagger_deferred("pro-3", now, {"stagger_enabled": True, "stagger_min_gap_min": 60}))

    def test_daily_detail_date_selector_and_local_day_grouping(self) -> None:
        """Selecting a specific local calendar date returns exact per-day mix, model breakdown,
        available_date_bounds, and context_series when outside the active time_range."""
        local_today = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
        day_old = (local_today - timedelta(days=10)).strftime("%Y-%m-%d")
        day_yest = (local_today - timedelta(days=1)).strftime("%Y-%m-%d")
        day_empty = (local_today - timedelta(days=4)).strftime("%Y-%m-%d")

        ts_old = (local_today - timedelta(days=10)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ts_yest = (local_today - timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        self.db.insert_usage_events(
            "pro-1",
            [
                {
                    "source_key": "dold:1",
                    "conversation_id": "c-old",
                    "ts": ts_old,
                    "model": "gemini-4-neon",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": 100_000,
                    "cache_read_tokens": 900_000,
                    "output_tokens": 10_000,
                    "cost_usd": 12.34,
                },
                {
                    "source_key": "dyest:1",
                    "conversation_id": "c-yest",
                    "ts": ts_yest,
                    "model": "gemini-4-hydrogen",
                    "model_family": "gemini-4-hydrogen",
                    "pool_group": "gemini",
                    "input_tokens": 200_000,
                    "cache_read_tokens": 200_000,
                    "output_tokens": 5_000,
                    "cost_usd": 3.21,
                },
            ],
        )

        # 1. Selecting a past date returns exact day_detail, available_days, and chart_daily_series never collapses to 1 bar under 24h
        d_old = compute_dashboard_analytics(self.db, time_range="24h", detail_day=day_old)
        self.assertEqual(d_old["available_date_bounds"]["min_day"], day_old)
        self.assertEqual(d_old["available_date_bounds"]["max_day"], day_yest)
        self.assertEqual(d_old["available_days"], [day_old, day_yest])
        self.assertEqual([r["day"] for r in d_old["chart_daily_series"]], [day_old, day_yest])
        dd = d_old["day_detail"]
        self.assertIsNotNone(dd)
        self.assertEqual(dd["day"], day_old)
        self.assertEqual(dd["turns"], 1)
        self.assertAlmostEqual(dd["cost_usd"], 12.34, places=2)
        self.assertAlmostEqual(dd["cache_hit_rate_pct"], 90.0, places=1)
        self.assertEqual([m["model_family"] for m in dd["model_breakdown"]], ["gemini-4-neon"])

        # 2. Selecting a date inside the 7d window keeps context_series=None (uses chart_daily_series directly)
        d_yest = compute_dashboard_analytics(self.db, time_range="7d", detail_day=day_yest)
        self.assertEqual(d_yest["day_detail"]["turns"], 1)
        self.assertAlmostEqual(d_yest["day_detail"]["cost_usd"], 3.21, places=2)
        self.assertAlmostEqual(d_yest["day_detail"]["cache_hit_rate_pct"], 50.0, places=1)
        self.assertIsNone(d_yest["day_detail"]["context_series"])

        # 3. Selecting an empty date returns clean zeros without errors; invalid date is ignored safely
        d_empty = compute_dashboard_analytics(self.db, time_range="7d", detail_day=day_empty)
        self.assertEqual(d_empty["day_detail"]["turns"], 0)
        self.assertEqual(d_empty["day_detail"]["cost_usd"], 0.0)
        self.assertIsNone(d_empty["day_detail"]["cache_hit_rate_pct"])
        self.assertEqual(d_empty["day_detail"]["model_breakdown"], [])

        d_bad = compute_dashboard_analytics(self.db, time_range="7d", detail_day="not-a-date")
        self.assertIsNone(d_bad["day_detail"])


class TestHttpServerEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ctx = HubContext(Path(self._tmp.name) / "api.db", start_scheduler=False)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.ctx))
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None, headers: dict | None = None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_health_dashboard_and_agent_push(self) -> None:
        code, health = self._req("/api/health")
        self.assertEqual(code, 200)
        self.assertTrue(health["ok"])

        code, dash = self._req("/api/dashboard")
        self.assertEqual(code, 200)
        # Fresh installs start cleanly with 1 local Pro account for single-account out-of-the-box UX
        self.assertEqual(len(dash["accounts"]), 1)
        self.assertEqual(dash["local_host"]["active_account_id"], "pro-1")
        token = dash["settings"]["hub_api_token"]

        # Adding a second pool slot via API works cleanly
        code, add_res = self._req("/api/accounts", method="POST", body={"id": "pro-2", "name": "Pro #2", "transport": "local_only", "enabled": True})
        self.assertEqual(code, 201)
        self.assertEqual(add_res["account"]["id"], "pro-2")

        # Test manual bind endpoint switching local active slot to pro-2
        code, bind_res = self._req("/api/local/bind", method="POST", body={"account_id": "pro-2"})
        self.assertEqual(code, 200)
        self.assertEqual(bind_res["local_host"]["active_account_id"], "pro-2")

        # Dead duplicate POST-in-GET routes were removed and must cleanly return 404
        with self.assertRaises(urllib.error.HTTPError) as cm_get:
            self._req("/api/local/bind", method="GET")
        self.assertEqual(cm_get.exception.code, 404)

        # Theme sync endpoint accepts dark/light and notifies desktop callback
        themes_seen = []
        self.ctx.on_theme_change = lambda t: themes_seen.append(t)
        code, t_res = self._req("/api/window/theme", method="POST", body={"theme": "light"})
        self.assertEqual(code, 200)
        self.assertEqual(t_res["theme"], "light")
        self.assertEqual(themes_seen, ["light"])
        code, t_res2 = self._req("/api/window/theme", method="POST", body={"theme": "dark"})
        self.assertEqual(code, 200)
        self.assertEqual(t_res2["theme"], "dark")
        self.assertEqual(themes_seen, ["light", "dark"])

        # Test 3P pool query, current_5h window & JSON backup export
        code, dash3p = self._req("/api/dashboard?pool=3p")
        self.assertEqual(code, 200)
        self.assertEqual(dash3p["pool_group"], "3p")
        code, dash5h = self._req("/api/dashboard?range=current_5h")
        self.assertEqual(code, 200)
        self.assertEqual(dash5h["time_range"], "current_5h")
        code, dash_day = self._req("/api/dashboard?range=7d&day=2026-12-13")
        self.assertEqual(code, 200)
        self.assertEqual(dash_day["day_detail"]["day"], "2026-12-13")

        # Concurrent sync lock returns HTTP 409 with busy=True and Chinese message
        # (pro-2 is currently active locally -> _local_lock; pro-1 -> per-account lock)
        for lock_obj, endpoint in (
            (self.ctx.scheduler._local_lock, "/api/accounts/pro-2/sync"),
            (self.ctx.scheduler._get_lock("pro-1"), "/api/accounts/pro-1/sync"),
        ):
            lock_obj.acquire()
            try:
                with self.assertRaises(urllib.error.HTTPError) as cm_busy:
                    self._req(endpoint, method="POST")
                self.assertEqual(cm_busy.exception.code, 409)
                busy_body = json.loads(cm_busy.exception.read().decode("utf-8"))
                self.assertTrue(busy_body["busy"])
                self.assertIn("正在同步", busy_body["error"])
            finally:
                lock_obj.release()
        code, bak = self._req("/api/export/backup")
        self.assertEqual(code, 200)
        self.assertEqual(bak["version"], 2)
        self.assertIn("accounts", bak)

        # Unauthorized push rejected
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._req("/api/agent/push", method="POST", body={"account_id": "pro-2"})
        self.assertEqual(cm.exception.code, 401)

        # Authorized push ingests snapshot + event
        code, push_res = self._req(
            "/api/agent/push",
            method="POST",
            headers={"Authorization": f"Bearer {token}"},
            body={
                "account_id": "pro-2",
                "usage_payload": {
                    "gemini_weekly_rem": 0.92,
                    "gemini_weekly_reset": "2026-12-20T00:00:00Z",
                    "gemini_5h_rem": 0.98,
                    "gemini_5h_reset": "2026-12-13T10:00:00Z",
                },
                "events": [
                    ["c1:1:2026-12-13T03:00:00Z", "c1", "2026-12-13T03:00:00Z", "gemini-4-neon-high", 10000, 90000, 2000]
                ],
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(push_res["new_events"], 1)

        # Split-process daemon IPC: /api/window/hidden callback
        hidden_calls: list[bool] = []
        self.ctx.on_window_hidden = lambda: hidden_calls.append(True)
        code, hid_res = self._req("/api/window/hidden", method="POST", body={})
        self.assertEqual(code, 200)
        self.assertTrue(hid_res["ok"])
        self.assertEqual(hidden_calls, [True])

    def test_lightweight_daemon_isolation_and_zero_idle_gpu_bloat(self) -> None:
        """Guard against re-introducing top-level WebView2/.NET imports or infinite navbar CSS animations."""
        import subprocess

        probe = (
            "import sys, desktop_app; "
            "heavy = [m for m in ('webview', 'clr', 'pythonnet') if m in sys.modules]; "
            "print(','.join(heavy))"
        )
        res = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        self.assertEqual(res.stdout.strip(), "", f"Daemon must never import WebView2/.NET: {res.stdout!r}")

        css_text = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        self.assertNotIn("pulseDot", css_text)
        self.assertNotIn("will-change:", css_text)

    def test_wsl_serial_sync_and_idle_bridge_cleanup(self) -> None:
        """sync_all_enabled must run WSL nodes serially (to cap WSL RAM) and close idle proxy bridges."""
        from unittest.mock import patch
        import time as _time
        import scheduler as sched_mod
        import wsl_proxy_bridge

        class _DummyBridge:
            def __init__(self, active: int) -> None:
                self._active = active
                self.closed = False

            def is_alive(self) -> bool:
                return not self.closed

            def active_connection_count(self) -> int:
                return self._active

            def close(self) -> None:
                self.closed = True

        mgr = wsl_proxy_bridge.WslProxyBridgeManager(idle_timeout_sec=15.0)
        b_idle = _DummyBridge(active=0)
        b_busy = _DummyBridge(active=2)
        mgr._bridges["ubuntu-idle"] = b_idle
        mgr._bridges["ubuntu-busy"] = b_busy
        closed_n = mgr.close_idle()
        self.assertEqual(closed_n, 1)
        self.assertTrue(b_idle.closed)
        self.assertFalse(b_busy.closed)
        self.assertNotIn("ubuntu-idle", mgr._bridges)
        self.assertIn("ubuntu-busy", mgr._bridges)

        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "wsl_serial.db")
            db.upsert_account({"id": "pro-1", "name": "W1", "transport": "wsl", "enabled": True})
            db.upsert_account({"id": "pro-2", "name": "W2", "transport": "wsl", "enabled": True})
            db.upsert_account({"id": "pro-3", "name": "S1", "transport": "ssh", "enabled": True})
            sch = HubScheduler(db)

            active_wsl = 0
            max_wsl = 0
            lock = threading.Lock()
            cleanup_calls = 0

            def fake_sync(aid: str, include_transcripts: bool = True):
                nonlocal active_wsl, max_wsl
                is_wsl = aid in ("pro-1", "pro-2")
                if is_wsl:
                    with lock:
                        active_wsl += 1
                        max_wsl = max(max_wsl, active_wsl)
                    _time.sleep(0.06)
                    with lock:
                        active_wsl -= 1
                return {"ok": True, "account_id": aid}

            def fake_close_idle():
                nonlocal cleanup_calls
                cleanup_calls += 1
                return 0

            with (
                patch.object(sch, "sync_local_host", return_value={"ok": True, "account_id": "local"}),
                patch.object(sch, "sync_account", side_effect=fake_sync),
                patch.object(sched_mod, "close_idle_wsl_proxy_bridges", side_effect=fake_close_idle),
            ):
                res = sch.sync_all_enabled()

            self.assertEqual(len(res), 4)
            self.assertEqual(max_wsl, 1, "WSL accounts must sync serially to avoid multi-agy RAM spikes")
            self.assertEqual(cleanup_calls, 1)

    def test_configurable_local_baseline_windows_today_3d_7d_30d(self) -> None:
        """Verify local baseline supports today / 3d / 7d / 30d with clean fallback and bot exclusion."""
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "bl_win.db")
            db.upsert_account({"id": "pro-1", "name": "Local", "transport": "wsl", "enabled": True})
            db.upsert_account(
                {
                    "id": "pro-2",
                    "name": "Bot",
                    "transport": "ssh",
                    "transport_config": {"exclude_from_local_baseline": True},
                    "enabled": True,
                }
            )
            now = datetime.now(timezone.utc)

            def _ev(key: str, ts_dt: datetime, inp: int, cache: int, out: int = 10_000) -> dict:
                return {
                    "source_key": key,
                    "conversation_id": key,
                    "ts": ts_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "model": "gemini-4-neon-high",
                    "model_family": "gemini-4-neon",
                    "pool_group": "gemini",
                    "input_tokens": inp,
                    "cache_read_tokens": cache,
                    "output_tokens": out,
                    "cost_usd": 1.0,
                }

            # Local account: today=98% (200K), 2d ago=90% (1M), 5d ago=80% (1M), 15d ago=70% (1M)
            local_today_mid = now.astimezone().replace(hour=0, minute=10, second=0, microsecond=0).astimezone(timezone.utc)
            if local_today_mid > now:
                local_today_mid = now - timedelta(seconds=5)
            db.insert_usage_events(
                "pro-1",
                [
                    _ev("t0", local_today_mid, 4_000, 196_000, 5_000),             # today: 98.0%
                    _ev("t2", now - timedelta(days=2), 100_000, 900_000, 10_000),  # within 3d: combined ~91.3%
                    _ev("t5", now - timedelta(days=5), 200_000, 800_000, 10_000),  # within 7d: combined ~86.2%
                    _ev("t15", now - timedelta(days=15), 300_000, 700_000, 10_000),# within 30d: combined ~81.1%
                ],
            )
            # Bot account today has terrible 20% cache hit -> must NOT pollute local baseline
            db.insert_usage_events("pro-2", [_ev("b0", local_today_mid, 800_000, 200_000, 10_000)])

            d_today = compute_dashboard_analytics(db, baseline_window="today")
            d_3d = compute_dashboard_analytics(db, baseline_window="3d")
            d_7d = compute_dashboard_analytics(db, baseline_window="7d")
            d_30d = compute_dashboard_analytics(db, baseline_window="30d")

            self.assertEqual(d_today["baseline_window"], "today")
            self.assertEqual(d_today["kpis"]["baseline_mix"]["source"], "local_today")
            self.assertFalse(d_today["kpis"]["baseline_mix"]["fallback"])
            self.assertAlmostEqual(d_today["kpis"]["baseline_mix"]["cache_hit_rate_pct"], 98.0, places=1)

            self.assertEqual(d_3d["kpis"]["baseline_mix"]["source"], "local_3d")
            self.assertFalse(d_3d["kpis"]["baseline_mix"]["fallback"])
            self.assertGreater(d_today["kpis"]["baseline_mix"]["cache_hit_rate_pct"], d_3d["kpis"]["baseline_mix"]["cache_hit_rate_pct"])

            self.assertEqual(d_7d["kpis"]["baseline_mix"]["source"], "local_7d")
            self.assertGreater(d_3d["kpis"]["baseline_mix"]["cache_hit_rate_pct"], d_7d["kpis"]["baseline_mix"]["cache_hit_rate_pct"])

            self.assertEqual(d_30d["kpis"]["baseline_mix"]["source"], "local_30d")
            self.assertGreater(d_7d["kpis"]["baseline_mix"]["cache_hit_rate_pct"], d_30d["kpis"]["baseline_mix"]["cache_hit_rate_pct"])

            # Verify fallback when today has no local turns
            with db._connect() as conn:
                conn.execute("DELETE FROM usage_events WHERE source_key = 't0'")
            d_today_fb = compute_dashboard_analytics(db, baseline_window="today")
            self.assertEqual(d_today_fb["kpis"]["baseline_mix"]["source"], "local_30d")
            self.assertTrue(d_today_fb["kpis"]["baseline_mix"]["fallback"])

        # Verify HTTP endpoint honors ?baseline=7d
        code, res7 = self._req("/api/dashboard?baseline=7d")
        self.assertEqual(code, 200)
        self.assertEqual(res7["baseline_window"], "7d")
        self.assertEqual(res7["kpis"]["baseline_mix"]["window"], "7d")

    def test_ssh_port_timeout_transient_and_proxy_tunnel_fallback(self) -> None:
        """OpenSSH 'Connection to <ip> port 22 timed out' must be transient and auto-fallback via local proxy."""
        import socket
        import subprocess
        from unittest.mock import patch
        import collectors

        msg = "agy usage failed (ssh): Connection to 198.51.100.10 port 22 timed out"
        self.assertTrue(collectors._is_transient_network_error(msg))
        self.assertTrue(collectors.is_transient_sync_error(msg))

        # 1. Real in-process HTTP CONNECT loopback tunnel end-to-end test
        echo_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        echo_srv.bind(("127.0.0.1", 0))
        echo_srv.listen(2)
        echo_port = echo_srv.getsockname()[1]

        proxy_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        proxy_srv.bind(("127.0.0.1", 0))
        proxy_srv.listen(2)
        proxy_port = proxy_srv.getsockname()[1]
        seen_connect_line: list[str] = []

        def _run_echo() -> None:
            try:
                c, _ = echo_srv.accept()
                data = c.recv(1024)
                c.sendall(b"ECHO:" + data)
                c.close()
            except OSError:
                pass

        def _run_fake_http_proxy() -> None:
            try:
                c, _ = proxy_srv.accept()
                req = c.recv(4096).decode("ascii", errors="replace")
                seen_connect_line.append(req.splitlines()[0] if req else "")
                c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                up = socket.create_connection(("127.0.0.1", echo_port), timeout=5.0)
                c.settimeout(5.0)
                up.settimeout(5.0)
                payload = c.recv(1024)
                up.sendall(payload)
                resp = up.recv(1024)
                c.sendall(resp)
                up.close()
                c.close()
            except OSError:
                pass

        t_e = threading.Thread(target=_run_echo, daemon=True)
        t_p = threading.Thread(target=_run_fake_http_proxy, daemon=True)
        t_e.start()
        t_p.start()
        try:
            with collectors._open_ssh_proxy_tunnel("example.test", 22, "http", "127.0.0.1", proxy_port) as loc_port:
                cli = socket.create_connection(("127.0.0.1", loc_port), timeout=5.0)
                cli.sendall(b"SSH-2.0-Test")
                reply = cli.recv(1024)
                cli.close()
            self.assertEqual(reply, b"ECHO:SSH-2.0-Test")
            self.assertTrue(seen_connect_line and "CONNECT example.test:22 HTTP/1.1" in seen_connect_line[0])
        finally:
            echo_srv.close()
            proxy_srv.close()

        # 2. _run_ssh_command falls back to proxy tunnel with strict HostKeyAlias on port-22 timeout
        seen_cmds: list[list[str]] = []

        def fake_run(cmd, timeout=60):
            seen_cmds.append(list(cmd))
            if len(seen_cmds) == 1:
                return subprocess.CompletedProcess(cmd, 255, "", "Connection to 198.51.100.10 port 22 timed out")
            return subprocess.CompletedProcess(cmd, 0, '{"ok": true}', "")

        cfg = {
            "ssh_host": "node.example.test",
            "ssh_port": 22,
            "ssh_user": "root",
            "ssh_known_hosts": "~/.ssh/known_hosts_demo",
        }
        with (
            patch.object(collectors, "_detect_ssh_fallback_proxy", return_value=("http", "127.0.0.1", 7897)),
            patch.object(collectors, "_run_subprocess", side_effect=fake_run),
        ):
            proc = collectors._run_ssh_command(cfg, "echo ok", timeout=30, retry_transient_any_rc=True)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(seen_cmds), 2)
        self.assertIn("HostKeyAlias=node.example.test", seen_cmds[1])
        self.assertIn("root@127.0.0.1", seen_cmds[1])
        self.assertIn("StrictHostKeyChecking=yes", seen_cmds[1])

    def test_free_tier_no_5h_pool_guard_and_pool_exclusion(self) -> None:
        """Downgraded Free-tier accounts (weekly only, no 5h bucket) must block check-in and not inflate Pro sums."""
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "free_guard.db")
            db.upsert_account({"id": "pro-1", "name": "FreeDowngraded", "transport": "wsl", "enabled": True, "checkin_enabled": True})
            db.upsert_account({"id": "pro-2", "name": "ActivePro", "transport": "wsl", "enabled": True, "checkin_enabled": True})

            now = datetime.now(timezone.utc)
            wk_rst = (now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            h5_rst = (now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            db.record_quota_snapshot(
                "pro-1",
                {
                    "gemini_weekly_rem": 0.98,
                    "gemini_weekly_reset": wk_rst,
                    "gemini_5h_rem": None,
                    "gemini_5h_reset": "",
                    "p3_weekly_rem": None,
                    "p3_5h_rem": None,
                },
            )
            db.record_quota_snapshot(
                "pro-2",
                {
                    "gemini_weekly_rem": 0.60,
                    "gemini_weekly_reset": wk_rst,
                    "gemini_5h_rem": 0.80,
                    "gemini_5h_reset": h5_rst,
                    "p3_weekly_rem": 1.0,
                    "p3_5h_rem": 1.0,
                },
            )

            sch = HubScheduler(db)
            snap1 = db.get_latest_snapshot("pro-1")
            self.assertFalse(sch._needs_gemini_checkin("pro-1", snap1, now, 60, 1800))
            res = sch.checkin_account("pro-1", trigger_type="manual", pool_group="gemini", force=True)
            self.assertFalse(res["ok"])
            self.assertIn("无 5h 额度池", res["error"])

            dash = compute_dashboard_analytics(db, time_range="7d")
            acc_map = {a["id"]: a for a in dash["accounts"]}
            self.assertTrue(acc_map["pro-1"]["no_5h_pool"])
            self.assertEqual(acc_map["pro-1"]["checkin_state"], "no_5h_pool")
            self.assertEqual(acc_map["pro-1"]["stagger_wait_until"], "")
            self.assertFalse(acc_map["pro-2"]["no_5h_pool"])
            # Pool remaining sum must equal ActivePro's 0.60 only (not 0.60 + 0.98 = 1.58!)
            self.assertAlmostEqual(dash["kpis"]["scope_weekly_rem_sum"], 0.60, places=3)
            # Recommender must never recommend downgraded Free account
            ranked_ids = [r["account_id"] for r in dash["recommendation"]["ranked"]]
            self.assertNotIn("pro-1", ranked_ids)
            self.assertIn("pro-2", ranked_ids)


if __name__ == "__main__":
    unittest.main()
