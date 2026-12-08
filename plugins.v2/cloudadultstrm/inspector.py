"""Module 3: Read-only 3-way health inspector (inbox STRM <-> library hardlinks <-> NFO/artwork)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .inode_index import InodeIndex
from .models import ZoneRule

IMG_EXTS = ("jpg", "webp", "png")


class HealthInspector:
    """Audits inbox-to-library hardlink integrity, NFO XML validity, and artwork presence."""

    def __init__(
        self,
        index: InodeIndex,
        ignore_keywords: Optional[Iterable[str]] = None,
    ) -> None:
        self.index = index
        self.ignore_keywords = [k.strip() for k in (ignore_keywords or []) if k.strip()]

    def _is_ignored(self, path_str: str) -> bool:
        return any(kw in path_str for kw in self.ignore_keywords)

    def inspect(self, rules: List[ZoneRule], refresh_index: bool = True) -> dict:
        if refresh_index:
            self.index.rebuild(rules)

        zones_report: List[dict] = []
        total_issues = 0

        for rule in rules:
            in_root = Path(rule.local_inbox)
            lib_root = Path(rule.local_library)

            lib_strms: List[Path] = []
            lib_inodes = set()
            if lib_root.is_dir():
                for p in sorted(lib_root.rglob("*.strm")):
                    if ".ngi-wash-recycle" in p.parts or "behind the scenes" in p.parts:
                        continue
                    if not p.is_file():
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    lib_strms.append(p)
                    lib_inodes.add((st.st_dev, st.st_ino))

            inbox_strms: List[Path] = []
            unlinked_inbox: List[str] = []
            if in_root.is_dir():
                for p in sorted(in_root.rglob("*.strm")):
                    if not p.is_file():
                        continue
                    inbox_strms.append(p)
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if (st.st_dev, st.st_ino) not in lib_inodes:
                        unlinked_inbox.append(p.name)

            empty_strm: List[str] = []
            missing_nfo: List[str] = []
            bad_xml: List[str] = []
            missing_poster: List[str] = []

            for p in lib_strms:
                s = str(p)
                if p.stat().st_size == 0:
                    empty_strm.append(p.name)
                if self._is_ignored(s):
                    continue
                nf = p.with_suffix(".nfo")
                if not nf.is_file() or nf.stat().st_size == 0:
                    missing_nfo.append(p.name)
                else:
                    try:
                        ET.fromstring(nf.read_bytes())
                    except Exception:
                        bad_xml.append(nf.name)
                has_poster = any(
                    (p.parent / f"poster.{ext}").is_file() and (p.parent / f"poster.{ext}").stat().st_size > 200
                    for ext in IMG_EXTS
                )
                if not has_poster:
                    missing_poster.append(p.name)

            zone_issue_count = len(unlinked_inbox) + len(empty_strm) + len(missing_nfo) + len(bad_xml)
            total_issues += zone_issue_count

            zones_report.append(
                {
                    "zone": rule.name,
                    "region": rule.region,
                    "inbox_total": len(inbox_strms),
                    "inbox_unlinked": len(unlinked_inbox),
                    "inbox_unlinked_sample": unlinked_inbox[:10],
                    "lib_total": len(lib_strms),
                    "empty_strm": len(empty_strm),
                    "missing_nfo": len(missing_nfo),
                    "missing_nfo_sample": missing_nfo[:10],
                    "bad_xml": len(bad_xml),
                    "missing_poster": len(missing_poster),
                    "missing_poster_sample": missing_poster[:10],
                }
            )

        return {
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "indexed_links": self.index.count_links(),
            "total_issues": total_issues,
            "zones": zones_report,
        }
