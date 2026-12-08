"""Module 2: Emby/Jellyfin library.deleted -> safe 115 cloud & inbox STRM deletion.

4 ironclad safety guards:
1. Whitelist: Only processes paths inside configured ZoneRule.local_library / media_server_prefix.
2. Circuit Breaker: Trips if > max_deletes_per_window events arrive within window_seconds.
3. Cooldown & Wash Guard: Waits cooldown_seconds, verifies target is truly gone, no sibling
   .strm replaced it, and no recent .ngi-wash-recycle activity for the same code.
4. Hardlink Uniqueness & Containment: Verifies inbox .strm has st_nlink == 1 and cloud_path
   lives strictly inside rule.cloud_inbox before single-file WebDAV DELETE (never deletes dirs).
"""
from __future__ import annotations

import collections
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional

from .inode_index import InodeIndex, parse_cloud_path_from_strm
from .models import ZoneRule
from .sanitizer import parse_code
from .webdav import WebDAVClient


class SafeCloudDeleter:
    """Safely coordinates Emby/Jellyfin delete events with 115 cloud & inbox cleanup."""

    def __init__(
        self,
        rules: List[ZoneRule],
        index: InodeIndex,
        dav: Optional[WebDAVClient],
        dry_run: bool = True,
        cooldown_seconds: int = 15,
        wash_guard_seconds: int = 300,
        breaker_window_seconds: int = 60,
        breaker_max_events: int = 5,
        logger_fn: Optional[Callable[[str], None]] = None,
        audit_fn: Optional[Callable[[dict], None]] = None,
        notify_fn: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.rules = rules
        self.index = index
        self.dav = dav
        self.dry_run = dry_run
        self.cooldown_seconds = max(0, int(cooldown_seconds))
        self.wash_guard_seconds = max(0, int(wash_guard_seconds))
        self.breaker_window_seconds = max(5, int(breaker_window_seconds))
        self.breaker_max_events = max(1, int(breaker_max_events))
        self._log = logger_fn or (lambda msg: None)
        self._audit = audit_fn or (lambda rec: None)
        self._notify = notify_fn or (lambda title, text: None)
        self._event_times: Deque[float] = collections.deque()
        self._lock = threading.Lock()
        self._in_flight: set = set()

    def _match_zone(self, item_path: str) -> Optional[tuple]:
        for rule in self.rules:
            local_path = rule.map_media_server_path(item_path)
            if local_path:
                return rule, local_path
        return None

    def _check_circuit_breaker(self) -> bool:
        """Returns True if allowed, False if circuit breaker tripped."""
        now = time.time()
        with self._lock:
            cutoff = now - self.breaker_window_seconds
            while self._event_times and self._event_times[0] < cutoff:
                self._event_times.popleft()
            self._event_times.append(now)
            return len(self._event_times) <= self.breaker_max_events

    def _has_recent_wash_activity(self, rule: ZoneRule, lib_path: Path) -> bool:
        if self.wash_guard_seconds <= 0:
            return False
        recycle = Path(rule.local_library) / ".ngi-wash-recycle"
        if not recycle.is_dir():
            return False
        code = parse_code(lib_path.name, rule.region) or parse_code(lib_path.parent.name, rule.region)
        now = time.time()
        try:
            for entry in recycle.iterdir():
                try:
                    mtime = entry.stat().st_mtime
                except OSError:
                    continue
                if now - mtime > self.wash_guard_seconds:
                    continue
                if not code:
                    return True
                # Check if any file/dir inside this recent wash batch matches code
                for sub in entry.rglob("*"):
                    if code.lower() in sub.name.lower():
                        return True
        except OSError:
            return False
        return False

    def _fallback_find_unlinked_inbox(self, rule: ZoneRule, lib_path: Path) -> Optional[dict]:
        """Fallback lookup when a newly scraped item wasn't in the last InodeIndex snapshot."""
        code = parse_code(lib_path.name, rule.region) or parse_code(lib_path.parent.name, rule.region)
        if not code:
            return None
        in_root = Path(rule.local_inbox)
        if not in_root.is_dir():
            return None
        matches = []
        for p in in_root.glob("*.strm"):
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_nlink == 1 and code.lower() in p.name.lower():
                matches.append(p)
        if len(matches) != 1:
            return None
        inbox_p = matches[0]
        try:
            content = inbox_p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        cloud_path = parse_cloud_path_from_strm(content, rule.cloud_inbox)
        return {
            "library_path": str(lib_path),
            "inbox_path": str(inbox_p),
            "cloud_path": cloud_path,
            "zone_name": rule.name,
        }

    def handle_delete_event(self, item_path: str, item_name: str = "", async_run: bool = True) -> Optional[dict]:
        """Entrypoint for Emby/Jellyfin library.deleted webhook events."""
        norm_path = (item_path or "").replace("\\", "/")
        if not norm_path.lower().endswith(".strm"):
            return None
        matched = self._match_zone(norm_path)
        if not matched:
            return None
        rule, local_lib_path = matched

        with self._lock:
            if local_lib_path in self._in_flight:
                return None
            self._in_flight.add(local_lib_path)

        if not self._check_circuit_breaker():
            with self._lock:
                self._in_flight.discard(local_lib_path)
            rec = self._make_record("CIRCUIT_BREAKER", rule.name, local_lib_path, detail=f">{self.breaker_max_events} deletes in {self.breaker_window_seconds}s")
            self._log(f"[Deleter] CIRCUIT_BREAKER tripped on {local_lib_path}")
            self._audit(rec)
            self._notify(
                "115成人STRM管家 · 批量删除熔断告警",
                f"在 {self.breaker_window_seconds} 秒内收到超过 {self.breaker_max_events} 条删片事件，已自动熔断暂停云端删除！\n触发文件：{item_name or local_lib_path}",
            )
            return rec

        if async_run:
            t = threading.Thread(
                target=self._process_after_cooldown,
                args=(rule, local_lib_path, item_name),
                daemon=True,
                name=f"cas-del-{Path(local_lib_path).name[:24]}",
            )
            t.start()
            return {"status": "SCHEDULED", "library_path": local_lib_path}
        return self._process_after_cooldown(rule, local_lib_path, item_name)

    def _make_record(
        self,
        status: str,
        zone: str,
        library_path: str,
        inbox_path: str = "",
        cloud_path: str = "",
        detail: str = "",
    ) -> dict:
        return {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "status": status,
            "zone": zone,
            "library_path": library_path,
            "inbox_path": inbox_path,
            "cloud_path": cloud_path,
            "detail": detail,
        }

    def _process_after_cooldown(self, rule: ZoneRule, local_lib_path: str, item_name: str) -> dict:
        try:
            if self.cooldown_seconds > 0:
                time.sleep(self.cooldown_seconds)

            lib_p = Path(local_lib_path)
            # Guard 1: confirm library file is actually gone
            if lib_p.exists():
                rec = self._make_record("SKIP_STILL_EXISTS", rule.name, local_lib_path, detail="Library .strm still exists after cooldown")
                self._log(f"[Deleter] SKIP_STILL_EXISTS {local_lib_path}")
                self._audit(rec)
                return rec

            # Guard 2a: check if another .strm exists in the same folder (wash / rename)
            if lib_p.parent.is_dir():
                sibling_strms = [p for p in lib_p.parent.glob("*.strm") if p.is_file()]
                if sibling_strms:
                    rec = self._make_record("SKIP_WASH_SIBLING", rule.name, local_lib_path, detail=f"Sibling .strm present: {sibling_strms[0].name}")
                    self._log(f"[Deleter] SKIP_WASH_SIBLING {local_lib_path}")
                    self._audit(rec)
                    return rec

            # Guard 2b: check recent .ngi-wash-recycle activity for this code
            if self._has_recent_wash_activity(rule, lib_p):
                rec = self._make_record("SKIP_WASH_RECYCLE", rule.name, local_lib_path, detail="Recent NGi wash detected")
                self._log(f"[Deleter] SKIP_WASH_RECYCLE {local_lib_path}")
                self._audit(rec)
                return rec

            # Lookup inbox & cloud path from universal InodeIndex (with live fallback)
            entry = self.index.lookup_by_library_path(local_lib_path)
            if not entry:
                entry = self._fallback_find_unlinked_inbox(rule, lib_p)
            if not entry:
                rec = self._make_record("SKIP_NO_INDEX", rule.name, local_lib_path, detail="Not a hardlinked inbox item (likely legacy library)")
                self._log(f"[Deleter] SKIP_NO_INDEX {local_lib_path}")
                self._audit(rec)
                return rec

            inbox_p = Path(entry["inbox_path"])
            if not inbox_p.is_file():
                self.index.remove_by_library_path(local_lib_path)
                rec = self._make_record("SKIP_INBOX_GONE", rule.name, local_lib_path, inbox_path=str(inbox_p), detail="Inbox .strm already absent")
                self._audit(rec)
                return rec

            # Guard 3: Hardlink uniqueness check (st_nlink MUST be 1)
            nlink = inbox_p.stat().st_nlink
            if nlink != 1:
                rec = self._make_record("SKIP_STILL_LINKED", rule.name, local_lib_path, inbox_path=str(inbox_p), detail=f"Inbox st_nlink={nlink} (>1, still linked elsewhere)")
                self._log(f"[Deleter] SKIP_STILL_LINKED {inbox_p} nlink={nlink}")
                self._audit(rec)
                return rec

            # Re-read live .strm content to get authoritative 115 cloud path
            try:
                live_content = inbox_p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                live_content = ""
            cloud_path = parse_cloud_path_from_strm(live_content, rule.cloud_inbox) or entry.get("cloud_path")

            # Guard 4: Strict containment inside rule.cloud_inbox
            cloud_inbox_prefix = "/" + rule.cloud_inbox.strip("/") + "/"
            if not cloud_path or not cloud_path.startswith(cloud_inbox_prefix):
                rec = self._make_record("SKIP_PATH_OUTSIDE", rule.name, local_lib_path, inbox_path=str(inbox_p), cloud_path=str(cloud_path or ""), detail="Resolved cloud path outside cloud_inbox")
                self._log(f"[Deleter] SKIP_PATH_OUTSIDE {cloud_path}")
                self._audit(rec)
                return rec

            if self.dry_run:
                rec = self._make_record("DRY_DELETE", rule.name, local_lib_path, inbox_path=str(inbox_p), cloud_path=cloud_path, detail="Dry-run mode: would delete cloud file & inbox .strm")
                self._log(f"[Deleter] DRY_DELETE cloud={cloud_path} inbox={inbox_p}")
                self._audit(rec)
                self._notify(
                    "115成人STRM管家 · 删片联动（演练模式）",
                    f"命中影片：{item_name or lib_p.stem}\n拟删 115：{cloud_path}\n拟删入箱：{inbox_p.name}\n（当前为演练模式，未执行真实删除）",
                )
                return rec

            if not self.dav:
                rec = self._make_record("ERR_NO_WEBDAV", rule.name, local_lib_path, inbox_path=str(inbox_p), cloud_path=cloud_path, detail="WebDAV client not configured")
                self._audit(rec)
                return rec

            # Execute single-file WebDAV DELETE (webdav.delete_file hard-refuses directories!)
            cloud_deleted = self.dav.delete_file(cloud_path, dry_run=False)
            try:
                os.unlink(inbox_p)
            except FileNotFoundError:
                pass
            self.index.remove_by_library_path(local_lib_path)

            status = "DELETE_OK" if cloud_deleted else "DELETE_INBOX_ONLY"
            detail = "Deleted 115 source file & local inbox .strm" if cloud_deleted else "115 file already missing; cleaned local inbox .strm"
            rec = self._make_record(status, rule.name, local_lib_path, inbox_path=str(inbox_p), cloud_path=cloud_path, detail=detail)
            self._log(f"[Deleter] {status} cloud={cloud_path} inbox={inbox_p}")
            self._audit(rec)
            self._notify(
                "115成人STRM管家 · 已联动清理云端",
                f"影片：{item_name or lib_p.stem}\n115 源文件：{cloud_path}\n本地入箱：{inbox_p.name}",
            )
            return rec
        except Exception as exc:
            rec = self._make_record("ERROR", rule.name, local_lib_path, detail=str(exc))
            self._log(f"[Deleter] ERROR {local_lib_path}: {exc}")
            self._audit(rec)
            return rec
        finally:
            with self._lock:
                self._in_flight.discard(local_lib_path)
