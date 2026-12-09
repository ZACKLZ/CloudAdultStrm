"""Data models and rule parsing for CloudAdultStrm."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import List, Optional


VALID_REGION_MODES = {"JP", "EN", "CN", "GENERIC"}


@dataclass
class ZoneRule:
    """One logical media zone linking cloud staging, cloud inbox, local inbox, and library."""

    cloud_staging: str
    cloud_inbox: str
    local_inbox: str
    local_library: str
    media_server_prefix: str
    region: str = "GENERIC"

    @property
    def name(self) -> str:
        tail = PurePosixPath(self.local_library).name or self.region
        return f"{self.region}:{tail}"

    def map_media_server_path(self, item_path: str) -> Optional[str]:
        """Map an Emby/Jellyfin item path into local_library path if within this zone."""
        norm = (item_path or "").replace("\\", "/")
        prefix = self.media_server_prefix.rstrip("/")
        lib = self.local_library.rstrip("/")
        if prefix and (norm == prefix or norm.startswith(prefix + "/")):
            return lib + norm[len(prefix):]
        if lib and (norm == lib or norm.startswith(lib + "/")):
            return norm
        return None


@dataclass
class OrganizeStats:
    moved: int = 0
    deleted: int = 0
    cleaned_dirs: int = 0
    quarantined: int = 0
    unparsed: int = 0
    exists: int = 0
    skipped: int = 0
    errors: int = 0
    events: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "moved": self.moved,
            "deleted": self.deleted,
            "cleaned_dirs": self.cleaned_dirs,
            "quarantined": self.quarantined,
            "unparsed": self.unparsed,
            "exists": self.exists,
            "skipped": self.skipped,
            "errors": self.errors,
        }


def parse_zone_rules(raw: str) -> List[ZoneRule]:
    """Parse multiline pipe-delimited zone rules.

    Format per non-empty, non-comment line:
        cloud_staging|cloud_inbox|local_inbox|local_library|media_server_prefix|region
    (media_server_prefix may be empty -> defaults to local_library; region defaults to GENERIC)
    """
    rules: List[ZoneRule] = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4:
            continue
        cloud_staging = parts[0].rstrip("/")
        cloud_inbox = parts[1].rstrip("/")
        local_inbox = parts[2].rstrip("/")
        local_library = parts[3].rstrip("/")
        media_prefix = (parts[4].rstrip("/") if len(parts) >= 5 and parts[4] else local_library)
        region = (parts[5].upper() if len(parts) >= 6 and parts[5] else "GENERIC")
        if region not in VALID_REGION_MODES:
            region = "GENERIC"
        rules.append(
            ZoneRule(
                cloud_staging=cloud_staging,
                cloud_inbox=cloud_inbox,
                local_inbox=local_inbox,
                local_library=local_library,
                media_server_prefix=media_prefix,
                region=region,
            )
        )
    return rules


def build_zone_rules_from_config(config: dict) -> List[ZoneRule]:
    """Build ZoneRules from structured root directories + zone list, plus optional advanced lines.

    Structured mode lets 99% of users fill 5 clean root directory fields and pick zones
    (e.g. ['JP', 'EN', 'CN']) without hand-typing pipe-delimited strings.
    """
    rules: List[ZoneRule] = []
    seen: set = set()

    cloud_staging_root = (config.get("cloud_staging_root") or "").strip().rstrip("/")
    cloud_inbox_root = (config.get("cloud_inbox_root") or "").strip().rstrip("/")
    local_inbox_root = (config.get("local_inbox_root") or "").strip().rstrip("/")
    local_library_root = (config.get("local_library_root") or "").strip().rstrip("/")
    media_server_root = (config.get("media_server_root") or "").strip().rstrip("/")

    zones_raw = config.get("zones") or []
    if isinstance(zones_raw, str):
        zones_list = [z.strip() for z in zones_raw.replace("，", ",").split(",") if z.strip()]
    else:
        zones_list = [str(z).strip() for z in zones_raw if str(z).strip()]

    custom_zones_raw = (config.get("custom_zones") or "").replace("，", ",")
    for cz in custom_zones_raw.split(","):
        cz = cz.strip()
        if cz and cz not in zones_list:
            zones_list.append(cz)

    if cloud_staging_root and cloud_inbox_root and local_inbox_root and local_library_root:
        if zones_list:
            for z in zones_list:
                region = z.upper() if z.upper() in VALID_REGION_MODES else "GENERIC"
                lib = f"{local_library_root}/{z}"
                ms = f"{media_server_root}/{z}" if media_server_root else lib
                rule = ZoneRule(
                    cloud_staging=f"{cloud_staging_root}/{z}",
                    cloud_inbox=f"{cloud_inbox_root}/{z}",
                    local_inbox=f"{local_inbox_root}/{z}",
                    local_library=lib,
                    media_server_prefix=ms,
                    region=region,
                )
                key = (rule.cloud_staging, rule.local_library)
                if key not in seen:
                    seen.add(key)
                    rules.append(rule)
        else:
            ms = media_server_root or local_library_root
            rule = ZoneRule(
                cloud_staging=cloud_staging_root,
                cloud_inbox=cloud_inbox_root,
                local_inbox=local_inbox_root,
                local_library=local_library_root,
                media_server_prefix=ms,
                region="GENERIC",
            )
            seen.add((rule.cloud_staging, rule.local_library))
            rules.append(rule)

    # Append optional advanced pipe-delimited rules (also preserves legacy config compatibility)
    for extra in parse_zone_rules(config.get("zone_rules") or ""):
        key = (extra.cloud_staging, extra.local_library)
        if key not in seen:
            seen.add(key)
            rules.append(extra)

    return rules
