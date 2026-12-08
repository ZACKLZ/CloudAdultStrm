"""Comprehensive unit & safety-invariant tests for CloudAdultStrm."""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

# Provide minimal MoviePilot v3 SDK stubs when running unit tests outside the MP container
if "apscheduler" not in sys.modules:
    aps = types.ModuleType("apscheduler")
    aps_trig = types.ModuleType("apscheduler.triggers")
    aps_cron = types.ModuleType("apscheduler.triggers.cron")
    class _CronTrigger:
        @staticmethod
        def from_crontab(expr):
            return ("cron", expr)
    aps_cron.CronTrigger = _CronTrigger
    sys.modules["apscheduler"] = aps
    sys.modules["apscheduler.triggers"] = aps_trig
    sys.modules["apscheduler.triggers.cron"] = aps_cron

if "app" not in sys.modules:
    app_m = types.ModuleType("app")
    schemas_m = types.ModuleType("app.schemas")
    types_m = types.ModuleType("app.schemas.types")
    class _EventType:
        WebhookMessage = "webhook.message"
    class _MessageType:
        Plugin = "plugin"
    types_m.EventType = _EventType
    types_m.MessageType = _MessageType
    schemas_m.WebhookEventInfo = object
    plugins_m = types.ModuleType("app.plugins")
    class _PluginBase:
        def get_data_path(self):
            return Path(tempfile.gettempdir()) / "cas_test_data"
        def get_data(self, k):
            return getattr(self, "_store", {}).get(k)
        def save_data(self, k, v):
            self._store = getattr(self, "_store", {})
            self._store[k] = v
        def update_config(self, cfg):
            self._cfg = cfg
        def post_message(self, **kwargs):
            pass
    plugins_m._PluginBase = _PluginBase
    sdk_m = types.ModuleType("app.sdk")
    sdk_ev = types.ModuleType("app.sdk.events")
    class _Event:
        def __init__(self, event_data=None):
            self.event_data = event_data
    class _EventManager:
        @staticmethod
        def register(etype):
            def dec(fn):
                return fn
            return dec
    sdk_ev.Event = _Event
    sdk_ev.eventmanager = _EventManager()
    sdk_log = types.ModuleType("app.sdk.logging")
    class _Logger:
        def info(self, msg): pass
        def warning(self, msg): pass
        def error(self, msg): pass
    sdk_log.logger = _Logger()
    app_m.schemas = schemas_m
    sys.modules["app"] = app_m
    sys.modules["app.schemas"] = schemas_m
    sys.modules["app.schemas.types"] = types_m
    sys.modules["app.plugins"] = plugins_m
    sys.modules["app.sdk"] = sdk_m
    sys.modules["app.sdk.events"] = sdk_ev
    sys.modules["app.sdk.logging"] = sdk_log

ROOT = Path(__file__).resolve().parents[1] / "plugins.v2"
sys.path.insert(0, str(ROOT))

from cloudadultstrm import CloudAdultStrm

from cloudadultstrm.deleter import SafeCloudDeleter
from cloudadultstrm.inode_index import InodeIndex, parse_cloud_path_from_strm
from cloudadultstrm.inspector import HealthInspector
from cloudadultstrm.models import ZoneRule, parse_zone_rules
from cloudadultstrm.organizer import CloudOrganizer
from cloudadultstrm.sanitizer import (
    clean_code_filename,
    clean_en_filename,
    clean_free_cn_filename,
    is_junk_file,
    parse_code,
)
from cloudadultstrm.webdav import WebDAVClient, WebDAVError


class FakeDAV(WebDAVClient):
    """In-memory WebDAV simulator enforcing real safety checks."""

    def __init__(self, tree: dict):
        super().__init__("http://127.0.0.1:19798/dav", retries=1, sleep_sec=0)
        # tree maps normalized path -> {"is_dir": bool, "size": int}
        self.tree = {k.rstrip("/"): v for k, v in tree.items()}
        self.moved = []
        self.deleted = []

    def propfind(self, path: str, depth: str = "1"):
        norm = path.rstrip("/")
        if norm not in self.tree:
            return []
        rows = [{"path": norm, "name": norm.rsplit("/", 1)[-1], **self.tree[norm]}]
        if depth == "0":
            return rows
        prefix = norm + "/"
        for p, meta in list(self.tree.items()):
            if p.startswith(prefix) and "/" not in p[len(prefix):]:
                rows.append({"path": p, "name": p.rsplit("/", 1)[-1], **meta})
        return rows

    def mkcol(self, path: str, stop_roots=None):
        norm = path.rstrip("/")
        self.tree.setdefault(norm, {"is_dir": True, "size": 0})

    def move_file(self, src: str, dest: str, dry_run: bool = False) -> bool:
        self.moved.append((src, dest, dry_run))
        if not dry_run:
            self.tree[dest.rstrip("/")] = self.tree.pop(src.rstrip("/"))
        return True

    def delete_file(self, path: str, dry_run: bool = False) -> bool:
        info = self.stat(path)
        if info is None:
            return False
        if info.get("is_dir"):
            raise WebDAVError(f"SAFETY REFUSAL: attempted directory DELETE on {path}")
        self.deleted.append((path, dry_run))
        if not dry_run:
            self.tree.pop(path.rstrip("/"), None)
        return True


class TestCloudAdultStrm(unittest.TestCase):
    def test_zone_rule_parsing_and_mapping(self):
        raw = """
        # comment line
        /115open/云下载/adult/JP|/115open/media/adult/inbox/JP|/data/in/JP|/data/lib/JP|/115media/adult/JP|JP
        /115open/云下载/adult/EN|/115open/media/adult/inbox/EN|/data/in/EN|/data/lib/EN||en
        """
        rules = parse_zone_rules(raw)
        self.assertEqual(len(rules), 2)
        self.assertEqual(rules[0].region, "JP")
        self.assertEqual(
            rules[0].map_media_server_path("/115media/adult/JP/ACHJ/ACHJ-094/ACHJ-094.strm"),
            "/data/lib/JP/ACHJ/ACHJ-094/ACHJ-094.strm",
        )
        self.assertIsNone(rules[0].map_media_server_path("/115media/影视/Movie/test.strm"))
        self.assertEqual(rules[1].media_server_prefix, "/data/lib/EN")

    def test_sanitizer_jp_en_cn(self):
        self.assertEqual(parse_code("abc.com@SSIS-724-LTX.mkv", "JP"), "SSIS-724")
        self.assertEqual(clean_code_filename("abc.com@SSIS-724-LTX.mkv", "SSIS-724"), "SSIS-724-LTX.mkv")
        self.assertEqual(parse_code("300MIUM-1234-C.mp4", "JP"), "300MIUM-1234")
        self.assertEqual(clean_code_filename("MIZD-393-cd2.mp4", "MIZD-393"), "MIZD-393-cd2.mp4")
        self.assertEqual(parse_code("91CM-226.ts**..ts", "CN"), "91CM-226")
        self.assertEqual(clean_code_filename("91CM-226.ts**..ts", "91CM-226"), "91CM-226.ts")
        self.assertEqual(parse_code("XB2826.mp4", "CN"), "XB-2826")
        # EN must NEVER match JP code regex
        self.assertIsNone(parse_code("EvilAngel.26.09.18.Scene-02.mp4", "EN"))
        self.assertEqual(
            clean_en_filename("EvilAngel.26.09.18.My.Fantasy.With.Rocco.Scene-02-中字.mp4"),
            "EvilAngel.26.09.18.My.Fantasy.With.Rocco.Scene-02-C.mp4",
        )
        self.assertEqual(
            clean_en_filename("EroticaX.19.11.20.C.J.Miles.mp4"),
            "EroticaX.19.11.20.C.J.Miles.mp4",
        )
        self.assertIsNone(clean_en_filename("[站点] 纯中文无英文.mp4"))
        self.assertEqual(clean_free_cn_filename("【水冰月】JK嫩模**..mp4"), "JK嫩模.mp4")
        self.assertTrue(is_junk_file("最新地址.html", ".html", 1024, None, "JP"))
        self.assertFalse(is_junk_file("ShortClip.mp4", ".mp4", 10 * 1024 * 1024, None, "EN"))

    def test_strm_cloud_path_parser(self):
        one = "http://192.168.1.100:18003/?pickcode=abc123&sha1=AD770DD21205BD754DDD6D85F398C44B5228BFD6/media/adult/inbox/JP/ACHJ-094-LTX.mp4"
        self.assertEqual(
            parse_cloud_path_from_strm(one, "/115open/media/adult/inbox/JP"),
            "/115open/media/adult/inbox/JP/ACHJ-094-LTX.mp4",
        )
        # Containment check: outside cloud_inbox MUST return None
        outside = "http://192.168.1.100:18003/?pickcode=abc&sha1=ABCD1234/media/影视/Movie/foo.mp4"
        self.assertIsNone(parse_cloud_path_from_strm(outside, "/115open/media/adult/inbox/JP"))

    def test_webdav_refuses_directory_delete(self):
        dav = FakeDAV({"/115open/media/adult/inbox/JP": {"is_dir": True, "size": 0}})
        with self.assertRaises(WebDAVError):
            dav.delete_file("/115open/media/adult/inbox/JP", dry_run=False)

    def test_organizer_never_deletes_dirs_and_quarantines_dirty_en(self):
        dav = FakeDAV(
            {
                "/115open/云下载/adult/EN": {"is_dir": True, "size": 0},
                "/115open/云下载/adult/EN/pack1": {"is_dir": True, "size": 0},
                "/115open/云下载/adult/EN/pack1/广告.html": {"is_dir": False, "size": 100},
                "/115open/云下载/adult/EN/pack1/Blacked.26.11.19.Frances.Bentley-中字.mp4": {"is_dir": False, "size": 500_000_000},
                "/115open/云下载/adult/EN/pack1/纯中文没有英文.mp4": {"is_dir": False, "size": 500_000_000},
                "/115open/media/adult/inbox/EN": {"is_dir": True, "size": 0},
            }
        )
        rule = ZoneRule(
            "/115open/云下载/adult/EN",
            "/115open/media/adult/inbox/EN",
            "/tmp/in",
            "/tmp/lib",
            "/115media/EN",
            "EN",
        )
        org = CloudOrganizer(dav)
        stats = org.run_zone(rule, dry_run=False)
        self.assertEqual(stats.moved, 1)
        self.assertEqual(stats.deleted, 1)
        self.assertEqual(stats.quarantined, 1)
        # Directory MUST still exist
        self.assertIn("/115open/云下载/adult/EN/pack1", dav.tree)
        self.assertIn("/115open/media/adult/inbox/EN/Blacked.26.11.19.Frances.Bentley-C.mp4", dav.tree)

    def test_deleter_four_safety_guards_and_inspector(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            in_dir = root / "in" / "JP"
            lib_dir = root / "lib" / "JP"
            in_dir.mkdir(parents=True)
            lib_dir.mkdir(parents=True)

            # Create 2 movies hardlinked from inbox to library
            f1_in = in_dir / "ACHJ-094-LTX.strm"
            f1_in.write_text(
                "http://192.168.1.100:18003/?pickcode=abc&sha1=DEADBEEF/media/adult/inbox/JP/ACHJ-094-LTX.mp4",
                encoding="utf-8",
            )
            f1_lib_dir = lib_dir / "ACHJ" / "ACHJ-094 爱弓凉 2026"
            f1_lib_dir.mkdir(parents=True)
            f1_lib = f1_lib_dir / "ACHJ-094-LTX破解.strm"
            os.link(f1_in, f1_lib)
            f1_lib.with_suffix(".nfo").write_text("<movie><title>ACHJ-094</title></movie>", encoding="utf-8")
            (f1_lib_dir / "poster.jpg").write_bytes(b"x" * 1000)

            f2_in = in_dir / "IPX-776-UC.strm"
            f2_in.write_text(
                "http://192.168.1.100:18003/?pickcode=def&sha1=CAFEBABE/media/adult/inbox/JP/IPX-776-UC.mp4",
                encoding="utf-8",
            )
            f2_lib_dir = lib_dir / "IPX" / "IPX-776 田中柠檬 2021"
            f2_lib_dir.mkdir(parents=True)
            f2_lib = f2_lib_dir / "IPX-776-UC.strm"
            os.link(f2_in, f2_lib)

            rule = ZoneRule(
                "/115open/云下载/adult/JP",
                "/115open/media/adult/inbox/JP",
                str(in_dir),
                str(lib_dir),
                "/115media/adult/JP",
                "JP",
            )
            idx = InodeIndex(root / "idx.db")
            inspector = HealthInspector(idx)
            report = inspector.inspect([rule], refresh_index=True)
            self.assertEqual(report["indexed_links"], 2)
            self.assertEqual(report["zones"][0]["inbox_unlinked"], 0)
            self.assertEqual(report["zones"][0]["missing_nfo"], 1)  # f2 lacks nfo

            dav = FakeDAV(
                {
                    "/115open/media/adult/inbox/JP": {"is_dir": True, "size": 0},
                    "/115open/media/adult/inbox/JP/ACHJ-094-LTX.mp4": {"is_dir": False, "size": 5_000_000_000},
                    "/115open/media/adult/inbox/JP/IPX-776-UC.mp4": {"is_dir": False, "size": 5_000_000_000},
                }
            )
            deleter = SafeCloudDeleter(
                rules=[rule],
                index=idx,
                dav=dav,
                dry_run=False,
                cooldown_seconds=0,
                wash_guard_seconds=300,
                breaker_window_seconds=60,
                breaker_max_events=2,
            )

            # Guard A: Wash sibling present -> MUST SKIP
            f2_lib.unlink()
            (f2_lib_dir / "IPX-776-LTX破解.strm").write_text("new", encoding="utf-8")
            r_wash = deleter.handle_delete_event("/115media/adult/JP/IPX/IPX-776 田中柠檬 2021/IPX-776-UC.strm", async_run=False)
            self.assertEqual(r_wash["status"], "SKIP_WASH_SIBLING")
            self.assertTrue(f2_in.exists())

            # Guard B: Real Emby delete -> deletes 115 single file & inbox .strm
            f1_lib.unlink()
            r_ok = deleter.handle_delete_event("/115media/adult/JP/ACHJ/ACHJ-094 爱弓凉 2026/ACHJ-094-LTX破解.strm", async_run=False)
            self.assertEqual(r_ok["status"], "DELETE_OK")
            self.assertFalse(f1_in.exists())
            self.assertNotIn("/115open/media/adult/inbox/JP/ACHJ-094-LTX.mp4", dav.tree)

            # Guard C: 3rd delete inside window (breaker_max_events=2) -> CIRCUIT_BREAKER
            r_brk = deleter.handle_delete_event("/115media/adult/JP/OTHER/X-001/X-001.strm", async_run=False)
            self.assertEqual(r_brk["status"], "CIRCUIT_BREAKER")

    def test_plugin_lifecycle_form_page_services(self):
        plugin = CloudAdultStrm()
        form, defaults = plugin.get_form()
        self.assertIsInstance(form, list)
        self.assertIn("zone_rules", defaults)
        self.assertTrue(defaults["organize_dry_run"])
        self.assertTrue(defaults["delete_dry_run"])

        plugin.init_plugin({
            **defaults,
            "enabled": True,
            "organize_enabled": True,
            "inspect_enabled": True,
            "delete_enabled": True,
            "zone_rules": "/115open/in|/115open/box|/tmp/in|/tmp/lib|/115media/JP|JP",
        })
        self.assertTrue(plugin.get_state())
        svcs = plugin.get_service()
        self.assertEqual(len(svcs), 2)
        page = plugin.get_page()
        self.assertIsInstance(page, list)

    def test_structured_root_config_builds_zones(self):
        from cloudadultstrm.models import build_zone_rules_from_config
        rules = build_zone_rules_from_config({
            "zones": ["JP", "EN", "CN"],
            "custom_zones": "VR",
            "cloud_staging_root": "/115open/云下载/adult",
            "cloud_inbox_root": "/115open/media/adult/inbox",
            "local_inbox_root": "/strm/adult/inbox",
            "local_library_root": "/strm/adult",
            "media_server_root": "/115media/adult",
        })
        self.assertEqual(len(rules), 4)
        self.assertEqual(rules[0].cloud_staging, "/115open/云下载/adult/JP")
        self.assertEqual(rules[0].media_server_prefix, "/115media/adult/JP")
        self.assertEqual(rules[0].region, "JP")
        self.assertEqual(rules[3].region, "GENERIC")
        self.assertEqual(
            rules[1].map_media_server_path("/115media/adult/EN/Blacked/a.strm"),
            "/strm/adult/EN/Blacked/a.strm",
        )

    def test_ad_presets_and_large_video_shield(self):
        from cloudadultstrm.sanitizer import DEFAULT_EXTRA_JUNK_KEYWORDS
        extras = [k.strip() for k in DEFAULT_EXTRA_JUNK_KEYWORDS.split(",") if k.strip()]
        # Small ad clips MUST be flagged as junk
        self.assertTrue(is_junk_file("台湾uu美少女直播 20年信誉保证服务全球.mp4", ".mp4", 15_000_000, None, "JP", 40, extras))
        self.assertTrue(is_junk_file("澳门葡京裸聊宣传片.mp4", ".mp4", 25_000_000, None, "JP", 40, extras))
        self.assertTrue(is_junk_file("最 新 位 址 獲 取.mht", ".mht", 12_000, None, "JP", 40, extras))
        # Large full-length movie (>= 200MB) MUST NEVER be deleted even if title contains ad words
        self.assertFalse(is_junk_file("SSIS-123 澳门美女直播间.mp4", ".mp4", 3_500_000_000, "SSIS-123", "JP", 40, extras))


if __name__ == "__main__":
    unittest.main()
