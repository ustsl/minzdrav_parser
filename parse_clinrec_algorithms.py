#!/usr/bin/env python3
"""
Parser for https://cr.minzdrav.gov.ru/clin-rec

What it does:
1) Downloads the clinical recommendations table (GetJsonClinrecsFilterV2).
2) Opens each recommendation card (GetClinrec2).
3) Extracts the doctor algorithm section (doc_b).
4) If structured schemes exist, fetches each scheme (GetSchemeJson)
   and saves nodes/edges.

Outputs:
- data/registry.json with crawl summary
- data/records/<code_version>.json with full payload per recommendation
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib import error, parse, request

API_BASE = "https://apicr.minzdrav.gov.ru/api.ashx"

RE_TAG = re.compile(r"<[^>]+>")
RE_BR = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
RE_SCRIPT_STYLE = re.compile(r"<(script|style)[^>]*>.*?</\\1>", re.IGNORECASE | re.DOTALL)
RE_IMG_SRC = re.compile(r"<img[^>]*\ssrc=[\"']([^\"']+)[\"']", re.IGNORECASE)
RE_IMG_ID = re.compile(r"<img[^>]*\sid=[\"']([^\"']+)[\"']", re.IGNORECASE)
RE_WS = re.compile(r"[ \t]+")


def clean_whitespace(value: str) -> str:
    lines: List[str] = []
    for raw_line in value.splitlines():
        line = RE_WS.sub(" ", raw_line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def html_to_text(html_content: str) -> str:
    if not html_content:
        return ""
    text = RE_SCRIPT_STYLE.sub(" ", html_content)
    text = RE_BR.sub("\n", text)
    text = RE_TAG.sub(" ", text)
    text = html.unescape(text)
    return clean_whitespace(text)


def truncate_text(value: str, limit: int) -> str:
    if limit <= 0:
        return value
    if len(value) <= limit:
        return value
    return value[:limit] + "\n...[truncated]"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ApiClient:
    def __init__(self, timeout: int, retries: int, backoff: float, user_agent: str) -> None:
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.user_agent = user_agent

    def get(self, op: str, params: Optional[Dict[str, Any]] = None) -> Any:
        query: Dict[str, Any] = {"op": op}
        if params:
            query.update(params)
        url = f"{API_BASE}?{parse.urlencode(query, doseq=True)}"
        return self._request(url=url, method="GET")

    def post(self, op: str, payload: Dict[str, Any]) -> Any:
        url = f"{API_BASE}?{parse.urlencode({'op': op})}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self._request(url=url, method="POST", data=body)

    def _request(self, url: str, method: str, data: Optional[bytes] = None) -> Any:
        last_error: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            try:
                headers = {
                    "Accept": "application/json",
                    "User-Agent": self.user_agent,
                }
                if method == "POST":
                    headers["Content-Type"] = "application/json"
                req = request.Request(url=url, data=data, headers=headers, method=method)
                with request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
            except (error.HTTPError, error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt >= self.retries:
                    break
                time.sleep(self.backoff * (2 ** attempt))
        raise RuntimeError(f"Request failed: {method} {url}: {last_error}")


def default_table_payload(page_size: int, page: int) -> Dict[str, Any]:
    return {
        "filters": [
            {
                "fieldName": "status",
                "filterType": 1,
                "filterValueType": 2,
                "value1": 0,
                "value2": "",
                "values": [],
            }
        ],
        "sortOption": {"fieldName": "publishdate", "sortType": 2},
        "pageSize": page_size,
        "currentPage": page,
        "useANDoperator": True,
        "columns": [],
    }


def collect_table_rows(api: ApiClient, page_size: int, max_records: Optional[int]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    page = 1
    total_records: Optional[int] = None

    while True:
        payload = default_table_payload(page_size=page_size, page=page)
        data = api.post("GetJsonClinrecsFilterV2", payload)
        page_rows = data.get("Data") or []

        if total_records is None:
            total_records = int(data.get("TotalRecords") or 0)
            print(f"[table] total records on server: {total_records}", file=sys.stderr)

        if not page_rows:
            break

        for row in page_rows:
            rows.append(row)
            if max_records is not None and len(rows) >= max_records:
                return rows

        if len(rows) >= (total_records or 0):
            break
        page += 1

    return rows


def mkb_codes(row: Dict[str, Any]) -> List[str]:
    mkbs = row.get("Mkbs") or []
    out: List[str] = []
    for item in mkbs:
        code = item.get("MkbCode")
        if code:
            out.append(str(code))
    return out


def developer_names(row: Dict[str, Any]) -> List[str]:
    devs = row.get("Developers") or []
    out: List[str] = []
    for item in devs:
        name = item.get("NkoName")
        if name:
            out.append(str(name))
    return out


def extract_section_content(detail: Dict[str, Any], section_id: str) -> str:
    sections = ((detail.get("obj") or {}).get("sections") or [])
    for section in sections:
        if section.get("id") == section_id:
            return section.get("content") or ""
    return ""


def parse_algorithm_section(detail: Dict[str, Any], text_limit: int) -> Dict[str, Any]:
    html_content = extract_section_content(detail, "doc_b")
    text_content = truncate_text(html_to_text(html_content), text_limit)
    image_sources = RE_IMG_SRC.findall(html_content)
    image_ids = RE_IMG_ID.findall(html_content)
    non_data_sources = [src for src in image_sources if not src.startswith("data:")]

    return {
        "section_id": "doc_b",
        "has_content": bool(html_content),
        "text": text_content,
        "images_total": len(image_sources),
        "image_ids": image_ids,
        "non_data_image_sources": non_data_sources,
    }


def parse_doc_g_section(detail: Dict[str, Any], text_limit: int) -> Dict[str, Any]:
    html_content = extract_section_content(detail, "doc_g")
    text_content = truncate_text(html_to_text(html_content), text_limit)
    image_sources = RE_IMG_SRC.findall(html_content)

    return {
        "section_id": "doc_g",
        "has_content": bool(html_content),
        "text": text_content,
        "images_total": len(image_sources),
    }


def extract_view_cr_text(detail: Dict[str, Any], text_limit: int) -> str:
    """
    Build plain text close to what user sees on /view-cr/<code_version>.
    The page is SPA; content is assembled from GetClinrec2 payload.
    """
    sections = ((detail.get("obj") or {}).get("sections") or [])
    chunks: List[str] = []

    for section in sections:
        section_id = str(section.get("id") or "")
        if section_id == "doc_whole":
            # Not shown as main document text on public /view-cr page.
            continue

        section_parts: List[str] = []
        data_items = section.get("data") or []
        for item in data_items:
            title = clean_whitespace(str(item.get("title") or ""))
            content = clean_whitespace(str(item.get("content") or ""))
            if title and content:
                section_parts.append(f"{title}\n{content}")
            elif content:
                section_parts.append(content)
            elif title:
                section_parts.append(title)

        html_content = section.get("content") or ""
        html_text = html_to_text(html_content)
        if html_text:
            section_parts.append(html_text)

        section_text = clean_whitespace("\n\n".join(section_parts))
        if not section_text:
            continue

        chunks.append(f"[{section_id}]\n{section_text}")

    return truncate_text("\n\n".join(chunks), text_limit)


def fetch_scheme(api: ApiClient, scheme_meta: Dict[str, Any], text_limit: int) -> Dict[str, Any]:
    scheme_id = scheme_meta.get("id")
    if not scheme_id:
        return {
            "id": None,
            "name": scheme_meta.get("name"),
            "is_default": bool(scheme_meta.get("isDefault")),
            "error": "scheme id is missing",
        }

    data = api.get("GetSchemeJson", {"id": scheme_id})
    schema = data.get("schema") or {}

    rects = schema.get("rects") or []
    lines = schema.get("lines") or []

    nodes: List[Dict[str, Any]] = []
    for rect in rects:
        nodes.append(
            {
                "id": rect.get("id"),
                "subtype": rect.get("subtype"),
                "text": truncate_text(clean_whitespace(str(rect.get("text") or "")), text_limit),
                "url1": rect.get("url1"),
            }
        )

    edges: List[Dict[str, Any]] = []
    for line in lines:
        edges.append(
            {
                "from_id": line.get("id1"),
                "to_id": line.get("id2"),
                "from_dir": line.get("dir1"),
                "to_dir": line.get("dir2"),
            }
        )

    return {
        "id": data.get("id") or scheme_id,
        "name": data.get("name") or scheme_meta.get("name"),
        "is_default": bool(data.get("isdefault") if data.get("isdefault") is not None else scheme_meta.get("isDefault")),
        "clinrecid": data.get("clinrecid"),
        "nodes_count": len(nodes),
        "edges_count": len(edges),
        "nodes": nodes,
        "edges": edges,
    }


def build_record(
    api: ApiClient,
    row: Dict[str, Any],
    algorithm_text_limit: int,
    include_doc_g: bool,
    include_schemes: bool,
) -> Dict[str, Any]:
    code = row.get("Code")
    version = row.get("Version")
    code_version = f"{code}_{version}"

    detail = api.get("GetClinrec2", {"id": code_version})

    schemes_meta = detail.get("schemes") or []
    schemes: List[Dict[str, Any]] = []
    if include_schemes:
        for meta in schemes_meta:
            try:
                schemes.append(fetch_scheme(api, meta, text_limit=algorithm_text_limit))
            except Exception as exc:
                schemes.append(
                    {
                        "id": meta.get("id"),
                        "name": meta.get("name"),
                        "is_default": bool(meta.get("isDefault")),
                        "error": str(exc),
                    }
                )

    out: Dict[str, Any] = {
        "code": code,
        "version": version,
        "code_version": code_version,
        "view_url": f"https://cr.minzdrav.gov.ru/view-cr/{code_version}#doc_b",
        "name": row.get("Name"),
        "publish_date": row.get("PublishDateStr"),
        "age_category": row.get("AgeCategoryStr") or row.get("AgeCategory"),
        "apply_status_calculated": row.get("ApplyStatusCalculated"),
        "mkb_codes": mkb_codes(row),
        "developers": developer_names(row),
        "view_cr_text": extract_view_cr_text(detail, text_limit=algorithm_text_limit),
        "detail_meta": {
            "ver": detail.get("ver"),
            "status": detail.get("status"),
            "adult": detail.get("adult"),
            "child": detail.get("child"),
        },
        "algorithm_doc_b": parse_algorithm_section(detail, text_limit=algorithm_text_limit),
        "schemes": schemes,
        "schemes_total": len(schemes_meta),
    }

    if include_doc_g:
        out["algorithm_doc_g"] = parse_doc_g_section(detail, text_limit=algorithm_text_limit)

    return out


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Parse clin-rec table and doctor algorithms")
    parser.add_argument("--max-records", type=int, default=None, help="Limit recommendations count")
    parser.add_argument("--page-size", type=int, default=50, help="Table page size")
    parser.add_argument("--workers", type=int, default=6, help="Parallel workers for detail parsing")
    parser.add_argument("--timeout", type=int, default=90, help="HTTP timeout seconds")
    parser.add_argument("--retries", type=int, default=3, help="HTTP retries")
    parser.add_argument("--backoff", type=float, default=1.0, help="Retry backoff base seconds")
    parser.add_argument(
        "--algorithm-text-limit",
        type=int,
        default=0,
        help="Max chars for section/scheme text in output (0 = no limit)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
        help="Output directory for registry and record files",
    )
    parser.add_argument(
        "--registry-name",
        type=str,
        default="registry.json",
        help="Registry filename inside data-dir",
    )
    parser.add_argument("--include-doc-g", action="store_true", help="Also parse doc_g section")
    parser.add_argument(
        "--skip-schemes",
        action="store_true",
        help="Do not call GetSchemeJson even if scheme IDs exist",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=10,
        help="Print progress every N parsed records",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    run_started_at = utc_now_iso()

    api = ApiClient(
        timeout=args.timeout,
        retries=args.retries,
        backoff=args.backoff,
        user_agent="clin-rec-parser/1.0 (+python urllib)",
    )

    print("[start] loading table...", file=sys.stderr)
    table_rows = collect_table_rows(api, page_size=args.page_size, max_records=args.max_records)
    print(f"[table] loaded rows: {len(table_rows)}", file=sys.stderr)

    data_dir: Path = args.data_dir
    records_dir = data_dir / "records"
    registry_path = data_dir / args.registry_name
    data_dir.mkdir(parents=True, exist_ok=True)
    records_dir.mkdir(parents=True, exist_ok=True)

    futures = {}
    done = 0
    expected_files: set[str] = set()
    registry_records: List[Dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for idx, row in enumerate(table_rows, start=1):
            future = pool.submit(
                build_record,
                api,
                row,
                args.algorithm_text_limit,
                args.include_doc_g,
                not args.skip_schemes,
            )
            futures[future] = {
                "idx": idx,
                "code": row.get("Code"),
                "version": row.get("Version"),
                "name": row.get("Name"),
                "publish_date": row.get("PublishDateStr"),
                "age_category": row.get("AgeCategoryStr") or row.get("AgeCategory"),
                "apply_status_calculated": row.get("ApplyStatusCalculated"),
            }

        for future in as_completed(futures):
            meta = futures[future]
            code = meta["code"]
            version = meta["version"]
            code_version = f"{code}_{version}"
            processed_at = utc_now_iso()

            try:
                record = future.result()
            except Exception as exc:
                record = {
                    "code": code,
                    "version": version,
                    "code_version": code_version,
                    "view_url": f"https://cr.minzdrav.gov.ru/view-cr/{code_version}#doc_b",
                    "name": meta["name"],
                    "publish_date": meta["publish_date"],
                    "age_category": meta["age_category"],
                    "apply_status_calculated": meta["apply_status_calculated"],
                    "error": str(exc),
                }

            record["run_started_at"] = run_started_at
            record["processed_at"] = processed_at

            filename = f"{code_version}.json"
            (records_dir / filename).write_text(
                json.dumps(record, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            expected_files.add(filename)

            registry_records.append(
                {
                    "crawl_index": meta["idx"],
                    "code": code,
                    "version": version,
                    "code_version": code_version,
                    "name": meta["name"],
                    "publish_date": meta["publish_date"],
                    "age_category": meta["age_category"],
                    "apply_status_calculated": meta["apply_status_calculated"],
                    "record_file": f"records/{filename}",
                    "view_url": f"https://cr.minzdrav.gov.ru/view-cr/{code_version}#doc_b",
                    "processed_at": processed_at,
                    "has_error": "error" in record,
                }
            )

            done += 1
            if done % max(1, args.progress_every) == 0:
                print(f"[detail] parsed {done}/{len(table_rows)}", file=sys.stderr)

    deleted_files: List[str] = []
    for old in records_dir.glob("*.json"):
        if old.name not in expected_files:
            old.unlink(missing_ok=True)
            deleted_files.append(old.name)

    registry_records.sort(key=lambda x: x["code_version"])
    run_finished_at = utc_now_iso()
    registry = {
        "run_started_at": run_started_at,
        "run_finished_at": run_finished_at,
        "records_total": len(registry_records),
        "deleted_stale_record_files": sorted(deleted_files),
        "records": registry_records,
    }
    registry_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[done] registry written: {registry_path}", file=sys.stderr)
    print(f"[done] records written to: {records_dir}", file=sys.stderr)
    if deleted_files:
        print(f"[cleanup] deleted stale files: {len(deleted_files)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
