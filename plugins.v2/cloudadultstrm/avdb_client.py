"""HTTP clients for AVdb (LTX source lookup, download history, manual download) and optional Emby DateCreated."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple


class AVdbError(RuntimeError):
    """Raised when an AVdb API call fails."""


ED2K_SIZE_RE = re.compile(r"^ed2k://\|file\|[^|]*\|(\d+)\|", re.I)


def parse_ed2k_size(magnet: str) -> Optional[int]:
    """Extract byte size from an ed2k link's 4th pipe segment if present."""
    if not magnet:
        return None
    m = ED2K_SIZE_RE.match(magnet.strip())
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


class AVdbClient:
    """Pure-stdlib HTTP client for AVdb REST API (li-peifeng/AVdb-Only)."""

    def __init__(
        self,
        base_url: str,
        username: str = "",
        password: str = "",
        token: str = "",
        timeout: int = 30,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.username = (username or "").strip()
        self.password = password or ""
        self._token = (token or "").strip()
        self.timeout = timeout

    def _ensure_token(self, force_refresh: bool = False) -> str:
        if self._token and not force_refresh:
            return self._token
        if not self.password:
            return self._token
        url = f"{self.base_url}/api/v1/users/login"
        form = urllib.parse.urlencode(
            {"username": self.username, "password": self.password}
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise AVdbError(f"AVdb 登录失败 (HTTP {exc.code}): {body}") from exc
        except Exception as exc:
            raise AVdbError(f"AVdb 登录异常: {exc}") from exc

        token = (
            data.get("access_token")
            or (data.get("data") or {}).get("access_token")
            or data.get("token")
            or ""
        )
        if not token:
            raise AVdbError("AVdb 登录响应未返回 access_token")
        self._token = str(token).strip()
        return self._token

    def _request_json(
        self,
        method: str,
        path: str,
        body: Optional[dict] = None,
        params: Optional[dict] = None,
        retry_auth: bool = True,
    ) -> dict:
        token = self._ensure_token()
        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers: Dict[str, str] = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and retry_auth and self.password:
                self._ensure_token(force_refresh=True)
                return self._request_json(method, path, body=body, params=params, retry_auth=False)
            raw = exc.read().decode("utf-8", errors="replace")[:300]
            raise AVdbError(f"AVdb {method} {path} 失败 (HTTP {exc.code}): {raw}") from exc
        except Exception as exc:
            raise AVdbError(f"AVdb {method} {path} 请求异常: {exc}") from exc

    @staticmethod
    def _extract_items(resp: dict) -> Tuple[List[dict], int]:
        """Extract list & total count across common AVdb response envelopes."""
        if not isinstance(resp, dict):
            return [], 0
        payload = resp.get("data") if isinstance(resp.get("data"), dict) else resp
        for key in ("items", "list", "records", "rows", "articles"):
            if isinstance(payload.get(key), list):
                total = int(payload.get("total") or payload.get("count") or len(payload[key]))
                return payload[key], total
        if isinstance(resp.get("data"), list):
            return resp["data"], len(resp["data"])
        return [], 0

    @staticmethod
    def _split_numbers(raw_number: str) -> List[str]:
        """Split comma/whitespace separated numbers like 'HUNTC-701,HUNTC-00701'."""
        codes: List[str] = []
        for part in re.split(r"[,，;/\s]+", str(raw_number or "")):
            c = part.strip().upper()
            if c and c not in codes:
                codes.append(c)
        return codes

    @staticmethod
    def _article_priority(item: dict) -> Tuple[int, int]:
        """Higher priority = preferred LTX source (CN-sub LTX > dedicated ltx site > others)."""
        website = str(item.get("website") or "").lower()
        section = str(item.get("section") or "")
        title = str(item.get("title") or "")
        has_sub = ("字幕" in section) or ("中字" in title) or ("字幕" in title) or ("-C" in title.upper())
        if has_sub:
            rank = 3
        elif website == "ltx":
            rank = 2
        else:
            rank = 1
        return (rank, int(item.get("tid") or 0))

    def _collect_articles(
        self,
        query: dict,
        by_code: Dict[str, List[dict]],
        seen_tids: Set[Tuple[str, int]],
        ltx_keywords: Optional[List[str]] = None,
        max_pages: int = 200,
        page_size: int = 100,
    ) -> None:
        kw_upper = [k.strip().upper() for k in (ltx_keywords or []) if k.strip()]
        for page in range(1, max_pages + 1):
            body = {"page": page, "page_size": page_size, **query}
            resp = self._request_json("POST", "/api/v1/articles/search", body=body)
            items, total = self._extract_items(resp)
            if not items:
                break
            for item in items:
                if item.get("rejected"):
                    continue
                tid = item.get("tid") or item.get("id")
                if tid is None:
                    continue
                tid_int = int(tid)
                website = str(item.get("website") or "")
                section = str(item.get("section") or "")
                title = str(item.get("title") or "")
                if kw_upper and website.lower() != "ltx":
                    hay = f"{title} {section}".upper()
                    if not any(k in hay for k in kw_upper):
                        continue
                magnet = str(item.get("magnet") or "")
                entry = {
                    "tid": tid_int,
                    "website": website,
                    "section": section,
                    "title": title,
                    "magnet": magnet,
                    "size_bytes": parse_ed2k_size(magnet),
                    "publish_date": str(item.get("publish_date") or item.get("created_at") or ""),
                }
                for code in self._split_numbers(item.get("number") or ""):
                    if (code, tid_int) in seen_tids:
                        continue
                    seen_tids.add((code, tid_int))
                    by_code.setdefault(code, []).append({"number": code, **entry})
            if page * page_size >= total or len(items) < page_size:
                break

    def list_ltx_articles(
        self,
        ltx_keywords: Optional[List[str]] = None,
        max_pages: int = 200,
        page_size: int = 100,
    ) -> Dict[str, List[dict]]:
        """Fetch active LTX articles across ALL AVdb sites (website='ltx' + keyword match e.g. sehuatang/x1080x)."""
        keywords = [k.strip() for k in (ltx_keywords or ["LTX"]) if k.strip()] or ["LTX"]
        by_code: Dict[str, List[dict]] = {}
        seen_tids: Set[Tuple[str, int]] = set()
        # 1) Dedicated ltx site
        self._collect_articles({"website": "ltx"}, by_code, seen_tids, max_pages=max_pages, page_size=page_size)
        # 2) All sites matching LTX keywords in title/section (covers sehuatang 中文字幕/亚洲无码, x1080x, etc.)
        for kw in keywords:
            self._collect_articles(
                {"keyword": kw},
                by_code,
                seen_tids,
                ltx_keywords=keywords,
                max_pages=max_pages,
                page_size=page_size,
            )
        for code, arts in by_code.items():
            arts.sort(key=self._article_priority, reverse=True)
        return by_code

    def search_ltx_by_number(self, number: str) -> List[dict]:
        """Targeted lookup for a single code in AVdb's LTX source."""
        code = (number or "").strip().upper()
        if not code:
            return []
        resp = self._request_json(
            "POST",
            "/api/v1/articles/search",
            body={
                "page": 1,
                "page_size": 20,
                "website": "ltx",
                "number": code,
            },
        )
        items, _ = self._extract_items(resp)
        results = []
        for item in items:
            if item.get("rejected"):
                continue
            item_code = str(item.get("number") or "").strip().upper()
            tid = item.get("tid") or item.get("id")
            if item_code != code or tid is None:
                continue
            magnet = str(item.get("magnet") or "")
            results.append(
                {
                    "tid": int(tid),
                    "number": item_code,
                    "title": str(item.get("title") or ""),
                    "magnet": magnet,
                    "size_bytes": parse_ed2k_size(magnet),
                    "publish_date": str(item.get("publish_date") or item.get("created_at") or ""),
                }
            )
        return results

    def list_ltx_downloaded_numbers(
        self,
        ltx_keywords: Optional[List[str]] = None,
        max_pages: int = 100,
        page_size: int = 100,
    ) -> Set[str]:
        """Fetch uppercase codes already downloaded as LTX across ALL sites (website='ltx' + title keyword match)."""
        keywords = [k.strip() for k in (ltx_keywords or ["LTX"]) if k.strip()] or ["LTX"]
        kw_upper = [k.upper() for k in keywords]
        done: Set[str] = set()
        accepted_statuses = {"submitted", "accepted", "success", "completed", "done"}

        queries: List[dict] = [{"website": "ltx"}] + [{"keyword": kw} for kw in keywords]
        for q in queries:
            for page in range(1, max_pages + 1):
                resp = self._request_json(
                    "POST",
                    "/api/v1/download-log/search",
                    body={"page": page, "page_size": page_size, **q},
                )
                items, total = self._extract_items(resp)
                if not items:
                    break
                for item in items:
                    status = str(item.get("status") or "").strip().lower()
                    if status and status not in accepted_statuses:
                        continue
                    website = str(item.get("website") or "").lower()
                    title = str(item.get("title") or "")
                    section = str(item.get("section") or "")
                    if website != "ltx":
                        hay = f"{title} {section}".upper()
                        if not any(k in hay for k in kw_upper):
                            continue
                    for code in self._split_numbers(item.get("number") or ""):
                        done.add(code)
                if page * page_size >= total or len(items) < page_size:
                    break
        return done

    def submit_download(self, tid: int, downloader: str, save_path: str) -> dict:
        """Submit an AVdb article download to the specified downloader & cloud staging path."""
        return self._request_json(
            "GET",
            "/api/v1/articles/download/manul",
            params={
                "tid": int(tid),
                "downloader": downloader,
                "save_path": save_path,
            },
        )


def fetch_emby_dates_by_path(
    emby_url: str,
    emby_api_key: str,
    timeout: int = 30,
) -> Dict[str, int]:
    """Optionally fetch authoritative Emby/Jellyfin DateCreated epochs keyed by normalized Path."""
    base = (emby_url or "").rstrip("/")
    key = (emby_api_key or "").strip()
    if not base or not key:
        return {}
    dates: Dict[str, int] = {}
    start = 0
    total: Optional[int] = None
    while total is None or start < total:
        params = urllib.parse.urlencode(
            {
                "Recursive": "true",
                "IncludeItemTypes": "Movie",
                "Fields": "DateCreated,Path",
                "StartIndex": start,
                "Limit": 500,
                "api_key": key,
            }
        )
        url = f"{base}/emby/Items?{params}"
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        total = int(data.get("TotalRecordCount") or 0)
        batch = data.get("Items") or []
        for item in batch:
            p = (item.get("Path") or "").replace("\\", "/")
            dc = item.get("DateCreated") or ""
            if not p or not dc:
                continue
            try:
                norm_dc = re.sub(r"\.(\d{6})\d+", r".\1", dc.replace("Z", "+00:00"))
                dates[p] = int(datetime.fromisoformat(norm_dc).timestamp())
            except ValueError:
                continue
        if not batch:
            break
        start += len(batch)
    return dates
