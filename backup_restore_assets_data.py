#!/usr/bin/env python3
"""
Backup and restore Atlassian JSM Assets *object data* (Cloud).

Companion to export_assets_schema_with_icons.py, which handles the schema
*definition*. This script handles the objects living inside a schema.

Everything is keyed by NAME (object type name, attribute name), never by the
numeric ids of the source workspace, so a backup taken from one schema can be
restored into:

  * the same schema (rollback / refresh)
  * a different schema on the same site
  * a different schema on a different site / workspace

Restore is a two-pass upsert: pass 1 writes every non-reference attribute (object
types are visited in dependency order so mandatory references resolve early),
pass 2 wires up the object references that could not be resolved yet.

Known limitation: the Assets Cloud REST API exposes no public endpoints for
object attachments (JSDCLOUD-10454), so attachments are NOT included.
"""

import argparse
import base64
import getpass
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import anyio
import httpx
from rich.console import Console
from rich.table import Table

from assets_env import (DEFAULT_ENV_FILENAME, add_env_file_argument, env_file_from_argv,
                        env_token, load_env_file)

console = Console()

# ===== Config =====
API_TIMEOUT = 60.0
USER_AGENT = "assets-data-backup-restore/1.0"
DEFAULT_PAGE_SIZE = 100
DEFAULT_MAX_WORKERS = 8
RETRY_BACKOFF = [1, 2, 4, 8]
PROGRESS_EVERY = 100
FORMAT_VERSION = 2
BACKUP_KIND = "jsm-assets-data-backup"

# Assets object type attribute "type" ids
T_DEFAULT = 0
T_REFERENCE = 1
T_USER = 2
T_CONFLUENCE = 3
T_GROUP = 4
T_PROJECT = 5
T_VERSION = 6
T_STATUS = 7

ATTR_TYPE_NAMES = {
    T_DEFAULT: "default",
    T_REFERENCE: "reference",
    T_USER: "user",
    T_CONFLUENCE: "confluence",
    T_GROUP: "group",
    T_PROJECT: "project",
    T_VERSION: "version",
    T_STATUS: "status",
}

# defaultType ids that carry a date/datetime payload
DATE_DEFAULT_TYPE_IDS = {4, 6}

LOG_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
_LOG_THRESHOLD = 20


# ===== Logging (loud by design: every phase reports start + progress + outcome) =====

def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def set_log_level(level: str) -> None:
    global _LOG_THRESHOLD
    _LOG_THRESHOLD = LOG_LEVELS.get(level.upper(), 20)


def log(level: str, msg: str) -> None:
    if LOG_LEVELS.get(level.upper(), 20) >= _LOG_THRESHOLD:
        console.print(f"[{iso_now()}] [{level}] {msg}", markup=False, highlight=False)


# ===== Auth / HTTP =====

class AssetsApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


def b64_basic(email: str, token: str) -> str:
    return base64.b64encode(f"{email}:{token}".encode()).decode()


def make_client(email: str, token: str, trace_http: bool = False) -> httpx.AsyncClient:
    headers = {
        "User-Agent": USER_AGENT,
        "Authorization": f"Basic {b64_basic(email, token)}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    hooks: Dict[str, List[Any]] = {}
    if trace_http:
        async def _req(request: httpx.Request) -> None:
            log("DEBUG", f"--> {request.method} {request.url}")

        async def _resp(response: httpx.Response) -> None:
            log("DEBUG", f"<-- {response.status_code} {response.request.method} {response.request.url}")

        hooks = {"request": [_req], "response": [_resp]}
    return httpx.AsyncClient(timeout=API_TIMEOUT, headers=headers, event_hooks=hooks)


async def request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    ok: Tuple[int, ...] = (200, 201, 204),
    idempotent: bool = True,
    **kwargs: Any,
) -> httpx.Response:
    """Issue a request with retry/backoff and 429 Retry-After handling.

    idempotent=False disables retries for transport errors and 5xx responses: the server
    may have committed the write before the response was lost, and replaying an object
    create would produce a duplicate. 429 is still retried, since a rate-limited request
    was never processed.
    """
    attempts = [0, *RETRY_BACKOFF]
    last_err = "unknown failure"
    for attempt, backoff in enumerate(attempts, start=1):
        if backoff:
            await anyio.sleep(backoff)
        try:
            r = await client.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as ex:
            last_err = f"transport error: {ex}"
            if attempt < len(attempts) and idempotent:
                log("WARN", f"{method} {url} -> {last_err}; retrying")
                continue
            if not idempotent:
                last_err += " (not retried: replaying this write could duplicate data)"
            raise AssetsApiError(0, last_err) from ex

        if r.status_code in ok:
            return r
        if r.status_code == 429:
            retry_after = r.headers.get("Retry-After")
            wait_s = float(retry_after) if (retry_after or "").replace(".", "", 1).isdigit() else (backoff or 2.0)
            log("WARN", f"Rate limited on {method} {url}; sleeping {wait_s}s")
            await anyio.sleep(wait_s)
            continue
        if r.status_code in (401, 403):
            raise AssetsApiError(r.status_code, f"auth/permission denied: {r.text[:500]}")
        if 400 <= r.status_code < 500 and r.status_code not in (408, 409):
            raise AssetsApiError(r.status_code, r.text[:1000])
        last_err = f"{r.status_code}: {r.text[:500]}"
        if attempt < len(attempts) and idempotent:
            log("WARN", f"{method} {url} -> {last_err}; retrying")
            continue
        raise AssetsApiError(r.status_code, last_err)
    raise AssetsApiError(0, last_err)


# ===== Assets API wrapper =====

class Assets:
    def __init__(self, client: httpx.AsyncClient, site: str, workspace_id: str):
        self.client = client
        self.site = site
        self.workspace_id = workspace_id
        self.base = f"https://api.atlassian.com/jsm/assets/workspace/{workspace_id}/v1"

    @classmethod
    async def connect(cls, client: httpx.AsyncClient, site: str) -> "Assets":
        log("INFO", f"Discovering Assets workspace for {site} …")
        r = await request(client, "GET", f"https://{site}/rest/servicedeskapi/assets/workspace", ok=(200,))
        data = r.json()
        values = data.get("values") if isinstance(data, dict) else data
        if not values:
            raise RuntimeError(f"No Assets workspace found for {site}")
        ws = values[0]["workspaceId"]
        log("INFO", f"workspaceId={ws} ({site})")
        return cls(client, site, ws)

    async def get_schema(self, schema_id: str) -> Dict[str, Any]:
        r = await request(self.client, "GET", f"{self.base}/objectschema/{schema_id}", ok=(200,))
        return r.json() or {}

    async def list_object_types(self, schema_id: str) -> List[Dict[str, Any]]:
        r = await request(self.client, "GET", f"{self.base}/objectschema/{schema_id}/objecttypes/flat", ok=(200,))
        return r.json() or []

    async def get_object_type_attributes(self, type_id: str) -> List[Dict[str, Any]]:
        r = await request(self.client, "GET", f"{self.base}/objecttype/{type_id}/attributes", ok=(200,))
        return r.json() or []

    async def list_status_types(self) -> List[Dict[str, Any]]:
        try:
            r = await request(self.client, "GET", f"{self.base}/config/statustype", ok=(200,))
            return r.json() or []
        except AssetsApiError as ex:
            log("WARN", f"Could not list status types: {ex}")
            return []

    async def list_global_icons(self) -> List[Dict[str, Any]]:
        try:
            r = await request(self.client, "GET", f"{self.base}/icon/global", ok=(200,))
            return r.json() or []
        except AssetsApiError as ex:
            log("WARN", f"Could not list global icons: {ex}")
            return []

    async def list_schema_icons(self, schema_id: str) -> List[Dict[str, Any]]:
        try:
            r = await request(self.client, "GET", f"{self.base}/objectschema/{schema_id}/icons", ok=(200,))
            return r.json() or []
        except AssetsApiError:
            return []

    async def list_reference_types(self) -> List[Dict[str, Any]]:
        try:
            r = await request(self.client, "GET", f"{self.base}/config/referencetype", ok=(200,))
            return r.json() or []
        except AssetsApiError as ex:
            log("WARN", f"Could not list reference types: {ex}")
            return []

    async def create_object_type(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        r = await request(self.client, "POST", f"{self.base}/objecttype/create", ok=(200, 201),
                          idempotent=False, json=payload)
        return r.json() or {}

    async def create_object_type_attribute(self, type_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        r = await request(self.client, "POST", f"{self.base}/objecttypeattribute/{type_id}", ok=(200, 201),
                          idempotent=False, json=payload)
        return r.json() or {}

    async def aql_page(self, ql_query: str, start_at: int, max_results: int) -> Dict[str, Any]:
        r = await request(
            self.client,
            "POST",
            f"{self.base}/object/aql",
            ok=(200,),
            params={"startAt": start_at, "maxResults": max_results, "includeAttributes": "true"},
            json={"qlQuery": ql_query},
        )
        return r.json() or {}

    async def _offset_scan(
        self, ql_query: str, page_size: int, collected: Dict[str, Dict[str, Any]], label: str
    ) -> Tuple[int, bool]:
        """Walk one AQL query with startAt/maxResults offsets.

        Returns (objects added, capped). `capped` means the server said there were more
        results but stopped handing out new ones, which is what the Assets result cap
        looks like from the client side.
        """
        start_at = 0
        added = 0
        last_has_more = False
        while True:
            page = await self.aql_page(ql_query, start_at, page_size)
            values = page.get("values") or []
            has_more = bool(page.get("hasMoreResults"))
            is_last = bool(page.get("isLast") or page.get("last"))

            new = 0
            for v in values:
                oid = str(v.get("id"))
                if oid not in collected:
                    collected[oid] = v
                    new += 1
            added += new
            if values and label:
                log("INFO", f"    {label}: fetched {len(collected)}")

            if not values:
                # the query is exhausted; if the last populated page still advertised more
                # results, the server capped this query rather than running out of data
                return added, last_has_more
            last_has_more = has_more
            if new == 0:
                # the page repeated objects we already have: either the end, or the cap
                return added, (has_more or not is_last)
            if is_last and not has_more:
                return added, False
            start_at += len(values)

    async def fetch_all(self, ql_query: str, page_size: int, label: str = "") -> List[Dict[str, Any]]:
        """Page an AQL query to exhaustion, logging steady progress.

        Offset paging is capped server-side (historically at 1000 results), so when a scan
        reports it was capped we continue with keyset paging on objectId. Never trust the
        reported `total` for termination: it is capped too.
        """
        collected: Dict[str, Dict[str, Any]] = {}
        added, capped = await self._offset_scan(ql_query, page_size, collected, label)
        if not capped:
            return list(collected.values())

        what = label or ql_query
        log("INFO", f"    {what}: server capped this query at {len(collected)} result(s); "
                    f"switching to keyset paging on objectId")

        # Keyset paging is only sound if the server returns rows in objectId order, so the
        # scan restarts with an explicit ordering rather than continuing from the unordered
        # first page (which could leave gaps below the highest id seen).
        ordered_ql = f"({ql_query}) order by objectId"
        try:
            await self.aql_page(ordered_ql, 0, 1)
        except AssetsApiError as ex:
            log("WARN", f"{what}: the server capped this query at {len(collected)} object(s) and does not accept "
                        f"'order by objectId' ({ex}), so the remainder cannot be paged safely. THIS EXPORT IS "
                        f"INCOMPLETE for this object type -- split it with --aql (e.g. a date or status predicate).")
            return list(collected.values())

        collected.clear()
        cursor: Optional[int] = None
        for round_no in range(1, 201):
            current_ql = ordered_ql if cursor is None else f"({ql_query}) AND objectId > {cursor} order by objectId"
            added, capped = await self._offset_scan(current_ql, page_size, collected, label)
            if added == 0 or not capped:
                break
            numeric_ids = [int(i) for i in collected if i.isdigit()]
            if not numeric_ids:
                log("WARN", f"{what}: cannot continue keyset paging (no numeric object ids); export may be incomplete")
                break
            cursor = max(numeric_ids)
            log("INFO", f"    {what}: {len(collected)} so far; continuing from objectId > {cursor} "
                        f"(round {round_no + 1})")
        else:
            log("WARN", f"{what}: stopped after 200 keyset rounds; export may be incomplete")
        return list(collected.values())

    async def create_object(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        r = await request(self.client, "POST", f"{self.base}/object/create", ok=(200, 201),
                          idempotent=False, json=payload)
        return r.json() or {}

    async def update_object(self, object_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        r = await request(self.client, "PUT", f"{self.base}/object/{object_id}", ok=(200, 201), json=payload)
        return r.json() or {}

    async def delete_object(self, object_id: str) -> None:
        await request(self.client, "DELETE", f"{self.base}/object/{object_id}", ok=(200, 204, 404))


# ===== Helpers =====

def aql_quote(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def attr_type_name(attr_def: Dict[str, Any]) -> str:
    return ATTR_TYPE_NAMES.get(attr_def.get("type"), f"unknown({attr_def.get('type')})")


def parent_type_id(raw_type: Dict[str, Any]) -> Optional[str]:
    pid = raw_type.get("parentObjectTypeId")
    if not pid and isinstance(raw_type.get("parentObjectType"), dict):
        pid = raw_type["parentObjectType"].get("id")
    return str(pid) if pid else None


def norm(name: Optional[str], ignore_case: bool) -> str:
    s = (name or "").strip()
    return s.lower() if ignore_case else s


def is_writable(attr_def: Dict[str, Any]) -> bool:
    """System attributes (Key/Created/Updated) and non-editable attributes are rejected on write."""
    return bool(attr_def.get("editable", True)) and not bool(attr_def.get("system", False))


def ask_if_missing(args: argparse.Namespace) -> argparse.Namespace:
    if not args.site:
        args.site = input("Site (e.g. yourcompany.atlassian.net): ").strip()
    if not args.schema_id:
        args.schema_id = input("Schema ID: ").strip()
    if not args.email:
        args.email = input("Email: ").strip()
    if not args.api_token:
        args.api_token = getpass.getpass("API token: ").strip()
    return args


async def bounded_gather(items: List[Any], worker, max_workers: int) -> None:
    """Run `worker(item)` over items with bounded concurrency."""
    if not items:
        return
    sem = anyio.Semaphore(max(1, max_workers))
    async with anyio.create_task_group() as tg:
        for item in items:
            await sem.acquire()

            async def run(it=item):
                try:
                    await worker(it)
                finally:
                    sem.release()

            tg.start_soon(run)


# ===== Schema snapshot (shared by backup and restore) =====

class SchemaSnapshot:
    """Object types + attribute definitions of one schema, indexed for lookup."""

    def __init__(self, schema: Dict[str, Any], types: List[Dict[str, Any]], attrs_by_type: Dict[str, List[Dict[str, Any]]]):
        self.schema = schema
        self.types = types
        self.attrs_by_type = attrs_by_type
        self.type_by_id: Dict[str, Dict[str, Any]] = {str(t["id"]): t for t in types}
        self.attr_by_id: Dict[str, Dict[str, Any]] = {}
        for defs in attrs_by_type.values():
            for d in defs:
                self.attr_by_id[str(d["id"])] = d

    @classmethod
    async def load(cls, api: Assets, schema_id: str, max_workers: int) -> "SchemaSnapshot":
        log("INFO", f"Loading schema {schema_id} definition from {api.site} …")
        schema = await api.get_schema(schema_id)
        log("INFO", f"Schema: {schema.get('name')!r} (key={schema.get('objectSchemaKey')}, id={schema_id})")

        types = await api.list_object_types(schema_id)
        log("INFO", f"Found {len(types)} object type(s); fetching attribute definitions …")

        attrs_by_type: Dict[str, List[Dict[str, Any]]] = {}
        done = 0

        async def load_attrs(t: Dict[str, Any]) -> None:
            nonlocal done
            tid = str(t["id"])
            attrs_by_type[tid] = await api.get_object_type_attributes(tid)
            done += 1
            if done % 10 == 0 or done == len(types):
                log("INFO", f"  attribute definitions {done}/{len(types)}")

        await bounded_gather(types, load_attrs, max_workers)
        log("INFO", f"Schema definition loaded: {len(types)} type(s), {len(attrs_by_type)} attribute set(s)")
        return cls(schema, types, attrs_by_type)

    def type_name(self, type_id: str) -> str:
        return (self.type_by_id.get(str(type_id)) or {}).get("name") or f"type_{type_id}"

    def serialize_attr_def(self, d: Dict[str, Any],
                           status_name_by_id: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        ref_type_id = d.get("referenceObjectTypeId") or (d.get("referenceObjectType") or {}).get("id")
        status_names = None
        if d.get("type") == T_STATUS:
            names = status_name_by_id or {}
            status_names = [names.get(str(i)) for i in (d.get("typeValueMulti") or [])]
            status_names = [n for n in status_names if n]
        return {
            "name": d.get("name"),
            "type": d.get("type"),
            "typeName": attr_type_name(d),
            "dataType": (d.get("defaultType") or {}).get("name"),
            "dataTypeId": (d.get("defaultType") or {}).get("id"),
            "referenceObjectTypeName": self.type_name(ref_type_id) if ref_type_id else None,
            "referenceTypeName": (d.get("referenceType") or {}).get("name"),
            "minimumCardinality": d.get("minimumCardinality"),
            "maximumCardinality": d.get("maximumCardinality"),
            "editable": d.get("editable"),
            "system": d.get("system"),
            "label": d.get("label"),
            "unique": d.get("uniqueAttribute"),
            "hidden": d.get("hidden"),
            "options": d.get("options"),
            # everything below exists so --create-missing-types can rebuild the attribute
            "statusTypeNames": status_names,
            "suffix": d.get("suffix"),
            "regexValidation": d.get("regexValidation"),
            "qlQuery": d.get("qlQuery"),
            "summable": d.get("summable"),
            "includeChildObjectTypes": d.get("includeChildObjectTypes"),
        }


def select_types(
    types: List[Dict[str, Any]],
    include: List[str],
    exclude: List[str],
) -> List[Dict[str, Any]]:
    inc = {s.strip().lower() for s in include if s.strip()}
    exc = {s.strip().lower() for s in exclude if s.strip()}
    out = []
    for t in types:
        name = (t.get("name") or "").strip().lower()
        if inc and name not in inc:
            continue
        if name in exc:
            continue
        out.append(t)
    return out


# ===== Object (de)serialisation =====

def serialize_object(obj: Dict[str, Any], snapshot: SchemaSnapshot) -> Dict[str, Any]:
    """Turn a raw Assets object into a name-keyed, workspace-independent record."""
    ot = obj.get("objectType") or {}
    record: Dict[str, Any] = {
        "id": str(obj.get("id")),
        "objectKey": obj.get("objectKey"),
        "label": obj.get("label"),
        "objectTypeName": ot.get("name") or snapshot.type_name(str(ot.get("id"))),
        "created": obj.get("created"),
        "updated": obj.get("updated"),
        "attributes": {},
    }

    for attr in obj.get("attributes") or []:
        attr_id = str(attr.get("objectTypeAttributeId"))
        d = snapshot.attr_by_id.get(attr_id) or attr.get("objectTypeAttribute") or {}
        name = d.get("name")
        if not name:
            log("DEBUG", f"Object {record['objectKey']}: unknown attribute id {attr_id}; skipped")
            continue

        a_type = d.get("type")
        values: List[Any] = []
        for v in attr.get("objectAttributeValues") or []:
            if a_type == T_REFERENCE:
                ref = v.get("referencedObject") or {}
                values.append({
                    "objectKey": ref.get("objectKey"),
                    "id": str(ref["id"]) if ref.get("id") is not None else None,
                    "label": ref.get("label") or v.get("displayValue"),
                    "objectTypeName": (ref.get("objectType") or {}).get("name"),
                })
            elif a_type == T_USER:
                # Assets Cloud returns the Atlassian account id in user.key (and searchValue);
                # there is no accountId field on this payload.
                u = v.get("user") or {}
                values.append({
                    "accountId": (u.get("accountId") or u.get("key")
                                  or v.get("searchValue") or v.get("value")),
                    "displayName": u.get("displayName") or u.get("name") or v.get("displayValue"),
                    "emailAddress": u.get("emailAddress"),
                })
            elif a_type == T_STATUS:
                s = v.get("status") or {}
                values.append({
                    "id": str(s["id"]) if s.get("id") is not None else None,
                    "name": s.get("name") or v.get("displayValue"),
                })
            elif a_type == T_GROUP:
                values.append({"name": v.get("value") or v.get("displayValue")})
            elif a_type in (T_PROJECT, T_VERSION, T_CONFLUENCE):
                # these carry a nested Jira/Confluence entity rather than a plain value
                nested = v.get("project") or v.get("version") or v.get("confluencePage") or {}
                values.append({
                    "value": v.get("value"),
                    "display": v.get("displayValue"),
                    "id": str(nested["id"]) if nested.get("id") is not None else None,
                    "key": nested.get("key"),
                    "name": nested.get("name") or nested.get("title"),
                })
            else:
                values.append({"value": v.get("value"), "display": v.get("displayValue")})

        if not values:
            continue
        record["attributes"][name] = {
            "type": a_type,
            "typeName": attr_type_name(d),
            "dataTypeId": (d.get("defaultType") or {}).get("id"),
            "values": values,
        }
    return record


# ===== BACKUP =====

async def cmd_backup(args: argparse.Namespace) -> int:
    args = ask_if_missing(args)
    out_path = Path(args.out)
    fmt = args.format
    if fmt == "auto":
        fmt = "jsonl" if out_path.suffix.lower() in (".jsonl", ".ndjson") else "json"

    log("INFO", f"BACKUP started: site={args.site} schema={args.schema_id} out={out_path} format={fmt}")

    async with make_client(args.email, args.api_token, args.trace_http) as client:
        api = await Assets.connect(client, args.site)
        snapshot = await SchemaSnapshot.load(api, args.schema_id, args.max_workers)

        source_statuses = await api.list_status_types()
        status_name_by_id = {str(st.get("id")): st.get("name") for st in source_statuses if st.get("name")}
        log("INFO", f"Source status types: {len(status_name_by_id)}")

        types = select_types(snapshot.types, args.include_type, args.exclude_type)
        if args.include_type or args.exclude_type:
            log("INFO", f"Type filter applied: {len(types)}/{len(snapshot.types)} object type(s) selected")
        types = sorted(types, key=lambda t: (t.get("name") or "").lower())

        manifest: Dict[str, Any] = {
            "formatVersion": FORMAT_VERSION,
            "kind": BACKUP_KIND,
            "exportedAt": iso_now(),
            "source": {
                "site": args.site,
                "workspaceId": api.workspace_id,
                "schemaId": str(args.schema_id),
                "schemaName": snapshot.schema.get("name"),
                "schemaKey": snapshot.schema.get("objectSchemaKey"),
            },
            "filters": {
                "aql": args.aql,
                "includeTypes": args.include_type,
                "excludeTypes": args.exclude_type,
            },
            "objectTypes": [
                {
                    "id": str(t["id"]),
                    "name": t.get("name"),
                    "description": t.get("description"),
                    "parentName": snapshot.type_name(parent_type_id(t)) if parent_type_id(t) else None,
                    "abstract": bool(t.get("abstractObjectType")),
                    "inherited": bool(t.get("inherited")),
                    "position": t.get("position"),
                    "icon": {
                        "id": str((t.get("icon") or {}).get("id")) if (t.get("icon") or {}).get("id") is not None else None,
                        "name": (t.get("icon") or {}).get("name"),
                    },
                    "attributes": [snapshot.serialize_attr_def(d, status_name_by_id)
                                   for d in snapshot.attrs_by_type.get(str(t["id"]), [])],
                }
                for t in types
            ],
            "counts": {"objectTypes": len(types), "objects": 0},
        }

        if args.dry_run:
            log("INFO", "[dry-run] Skipping object fetch; counting only.")
            for i, t in enumerate(types, start=1):
                log("INFO", f"[dry-run] would export {t.get('name')} ({i}/{len(types)}), reported objectCount={t.get('objectCount')}")
            log("INFO", f"[dry-run] would write {out_path}")
            return 0

        out_path.parent.mkdir(parents=True, exist_ok=True)
        stream = out_path.open("w", encoding="utf-8") if fmt == "jsonl" else None
        if stream:
            stream.write(json.dumps({"_meta": manifest}) + "\n")

        all_objects: List[Dict[str, Any]] = []
        grand_total = 0
        per_type_counts: List[Tuple[str, int]] = []
        incomplete_types: List[Tuple[str, int, int]] = []

        try:
            for i, t in enumerate(types, start=1):
                tid = str(t["id"])
                tname = t.get("name") or f"type_{tid}"
                if t.get("abstractObjectType"):
                    log("INFO", f"[{i}/{len(types)}] {tname}: abstract object type, no objects to export")
                    per_type_counts.append((tname, 0))
                    continue

                ql = f"objectTypeId = {tid}"
                if args.aql:
                    ql = f"({ql}) AND ({args.aql})"
                log("INFO", f"[{i}/{len(types)}] {tname}: fetching objects …")
                try:
                    objs = await api.fetch_all(ql, args.page_size, label=tname)
                except AssetsApiError as ex:
                    log("WARN", f"[{i}/{len(types)}] {tname}: AQL by objectTypeId failed ({ex}); retrying by name")
                    ql = f"objectSchemaId = {args.schema_id} AND objectType = {aql_quote(tname)}"
                    if args.aql:
                        ql = f"({ql}) AND ({args.aql})"
                    objs = await api.fetch_all(ql, args.page_size, label=tname)

                records = [serialize_object(o, snapshot) for o in objs]
                expected = t.get("objectCount")
                if isinstance(expected, int) and expected > len(records):
                    log("WARN", f"[{i}/{len(types)}] {tname}: schema reports {expected} object(s) but only "
                                f"{len(records)} were exported. THIS OBJECT TYPE IS INCOMPLETE in the backup -- "
                                f"re-run with --aql to split it into smaller queries.")
                    incomplete_types.append((tname, expected, len(records)))
                grand_total += len(records)
                per_type_counts.append((tname, len(records)))
                if stream:
                    for rec in records:
                        stream.write(json.dumps(rec) + "\n")
                else:
                    all_objects.extend(records)
                log("INFO", f"[{i}/{len(types)}] {tname}: {len(records)} object(s) captured (running total {grand_total})")
        finally:
            if stream:
                stream.close()

        manifest["counts"]["objects"] = grand_total

        if fmt == "jsonl":
            # Rewrite the leading _meta line now that the counts are known, streaming the
            # object lines through so a multi-GB backup never has to fit in memory.
            tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
            with out_path.open("r", encoding="utf-8") as src, tmp_path.open("w", encoding="utf-8") as dst:
                src.readline()  # discard the placeholder _meta line
                dst.write(json.dumps({"_meta": manifest}) + "\n")
                shutil.copyfileobj(src, dst)
            tmp_path.replace(out_path)
        else:
            manifest["objects"] = all_objects
            out_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        table = Table(title="Backup summary")
        table.add_column("Object type")
        table.add_column("Objects", justify="right")
        for name, count in per_type_counts:
            table.add_row(name, str(count))
        table.add_row("[bold]TOTAL[/bold]", f"[bold]{grand_total}[/bold]")
        console.print(table)

        size_kb = out_path.stat().st_size / 1024 if out_path.exists() else 0
        log("INFO", f"BACKUP done: {grand_total} object(s) across {len(types)} type(s) -> {out_path} ({size_kb:.1f} KiB)")
        log("INFO", "Note: object attachments are not included (no public Assets Cloud API for them).")
        if incomplete_types:
            for tname, expected, got in incomplete_types:
                log("ERROR", f"INCOMPLETE: {tname} exported {got}/{expected} object(s)")
            log("ERROR", f"{len(incomplete_types)} object type(s) are incomplete in this backup; do not rely on it "
                         f"for a full restore until you re-export them with a narrower --aql.")
            return 2
    return 0


# ===== Backup file loading =====

def load_backup(path: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    log("INFO", f"Reading backup file {path} …")
    if not path.exists():
        raise RuntimeError(f"Backup file not found: {path}")

    with path.open("r", encoding="utf-8") as fh:
        first = fh.readline()
        try:
            head = json.loads(first)
        except json.JSONDecodeError:
            head = None

        if isinstance(head, dict) and "_meta" in head:
            manifest = head["_meta"]
            objects = []
            for line_no, line in enumerate(fh, start=2):
                line = line.strip()
                if not line:
                    continue
                try:
                    objects.append(json.loads(line))
                except json.JSONDecodeError as ex:
                    raise RuntimeError(f"{path}:{line_no}: invalid JSONL record: {ex}") from ex
        else:
            fh.seek(0)
            manifest = json.load(fh)
            objects = manifest.pop("objects", []) or []

    if manifest.get("kind") != BACKUP_KIND:
        log("WARN", f"Backup 'kind' is {manifest.get('kind')!r}, expected {BACKUP_KIND!r}; continuing anyway")
    src = manifest.get("source") or {}
    log(
        "INFO",
        f"Backup loaded: {len(objects)} object(s), {len(manifest.get('objectTypes') or [])} type(s), "
        f"from site={src.get('site')} schema={src.get('schemaId')} ({src.get('schemaName')}) at {manifest.get('exportedAt')}",
    )
    return manifest, objects


def load_map_file(path: Optional[str]) -> Dict[str, Any]:
    if not path:
        return {"objectTypes": {}, "attributes": {}}
    log("INFO", f"Loading name mapping file {path} …")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    mapping = {
        "objectTypes": data.get("objectTypes") or {},
        "attributes": data.get("attributes") or {},
    }
    log(
        "INFO",
        f"Mapping file: {len(mapping['objectTypes'])} object type rename(s), "
        f"{sum(len(v) for v in mapping['attributes'].values())} attribute rename(s)",
    )
    return mapping


# ===== RESTORE =====

class RestoreContext:
    def __init__(self) -> None:
        self.created = 0
        self.updated = 0
        self.skipped = 0
        self.failed = 0
        self.deleted = 0
        self.refs_linked = 0
        self.refs_unresolved = 0
        self.unmatchable = 0
        self.failures: List[Dict[str, Any]] = []
        self.unresolved: List[Dict[str, Any]] = []
        self.key_map: Dict[str, str] = {}          # backup objectKey -> target object id
        self.label_map: Dict[Tuple[str, str], str] = {}  # (type name lower, label lower) -> target id


def build_dependency_order(
    manifest_types: List[Dict[str, Any]],
    ignore_case: bool,
) -> List[str]:
    """Order object types so that mandatory reference targets are created first.

    Cycles are broken arbitrarily; the two-pass restore still repairs those links.
    """
    names = [t.get("name") for t in manifest_types if t.get("name")]
    key = lambda n: norm(n, ignore_case)
    deps: Dict[str, Set[str]] = {key(n): set() for n in names}
    display = {key(n): n for n in names}

    for t in manifest_types:
        tn = key(t.get("name"))
        if tn not in deps:
            continue
        for a in t.get("attributes") or []:
            if a.get("type") != T_REFERENCE:
                continue
            if not (a.get("minimumCardinality") or 0):
                continue
            ref = key(a.get("referenceObjectTypeName"))
            if ref and ref in deps and ref != tn:
                deps[tn].add(ref)

    ordered: List[str] = []
    remaining = dict(deps)
    while remaining:
        ready = sorted([n for n, d in remaining.items() if not (d & set(remaining))])
        if not ready:
            leftovers = sorted(remaining)
            log("WARN", f"Circular mandatory references between object types: {', '.join(display[n] for n in leftovers)}; ordering arbitrarily")
            ready = leftovers
        for n in ready:
            ordered.append(display[n])
            remaining.pop(n, None)
    return ordered


def find_match_collisions(
    objects_by_type: Dict[str, List[Dict[str, Any]]], match_by: str
) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
    """Backed-up objects that share a --match-by value, grouped by object type.

    Two records with the same match value resolve to the same target object, so the second
    overwrites the first instead of creating its own. That is silent data loss, and it is a
    pure property of the backup plus the chosen --match-by -- knowable before any writes.
    """
    out: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for type_name, records in objects_by_type.items():
        seen: Dict[str, List[Dict[str, Any]]] = {}
        for rec in records:
            mv = match_value_for(rec, match_by)
            if mv is None:
                continue
            seen.setdefault(str(mv).strip().lower(), []).append(rec)
        dupes = {k: v for k, v in seen.items() if len(v) > 1}
        if dupes:
            out[type_name] = dupes
    return out


def structure_creation_order(manifest_types: List[Dict[str, Any]], ignore_case: bool) -> List[Dict[str, Any]]:
    """Order object types so a parent is always created before its children."""
    by_name = {norm(t.get("name"), ignore_case): t for t in manifest_types if t.get("name")}
    ordered: List[Dict[str, Any]] = []
    done: Set[str] = set()

    def visit(t: Dict[str, Any], stack: Set[str]) -> None:
        key = norm(t.get("name"), ignore_case)
        if key in done:
            return
        if key in stack:
            log("WARN", f"Object type inheritance cycle at {t.get('name')!r}; creating it as a root type")
        else:
            parent = norm(t.get("parentName"), ignore_case)
            if parent and parent in by_name:
                visit(by_name[parent], stack | {key})
        done.add(key)
        ordered.append(t)

    for t in manifest_types:
        if t.get("name"):
            visit(t, set())
    return ordered


def match_value_for(record: Dict[str, Any], match_by: str) -> Optional[str]:
    if match_by == "key":
        return record.get("objectKey")
    if match_by == "label":
        return record.get("label")
    attr_name = match_by.split(":", 1)[1]
    a = (record.get("attributes") or {}).get(attr_name)
    if not a or not a.get("values"):
        return None
    v = a["values"][0]
    return v.get("value") or v.get("label") or v.get("name") or v.get("displayName")


def match_value_for_target(obj: Dict[str, Any], match_by: str, match_attr_id: Optional[str]) -> Optional[str]:
    """Read the match value off a live target object.

    For attribute matching the caller resolves the *target* attribute id up front, so
    --map-file renames and --ignore-case are honoured instead of comparing raw names.
    """
    if match_by == "key":
        return obj.get("objectKey")
    if match_by == "label":
        return obj.get("label")
    if not match_attr_id:
        return None
    for attr in obj.get("attributes") or []:
        if str(attr.get("objectTypeAttributeId")) != match_attr_id:
            continue
        vals = attr.get("objectAttributeValues") or []
        if vals:
            return vals[0].get("value") or vals[0].get("displayValue")
    return None


async def resolve_user_by_email(
    client: httpx.AsyncClient, site: str, email: str, cache: Dict[str, Optional[str]]
) -> Optional[str]:
    if email in cache:
        return cache[email]
    try:
        r = await request(client, "GET", f"https://{site}/rest/api/3/user/search", ok=(200,), params={"query": email})
        users = r.json() or []
        account_id = users[0]["accountId"] if users else None
    except AssetsApiError as ex:
        log("WARN", f"User lookup for {email} failed: {ex}")
        account_id = None
    cache[email] = account_id
    if account_id:
        log("DEBUG", f"Resolved {email} -> {account_id}")
    else:
        log("WARN", f"No target user found for {email}")
    return account_id


class Restorer:
    def __init__(self, args, api: Assets, target: SchemaSnapshot, manifest: Dict[str, Any], objects: List[Dict[str, Any]]):
        self.args = args
        self.api = api
        self.target = target
        self.manifest = manifest
        self.objects = objects
        self.ctx = RestoreContext()
        self.ignore_case = args.ignore_case
        self.mapping = load_map_file(args.map_file)
        self.status_by_name: Dict[str, str] = {}
        self.user_cache: Dict[str, Optional[str]] = {}
        self.type_map: Dict[str, str] = {}            # backup type name -> target type id
        self.attr_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.missing_types: List[str] = []
        self.missing_attrs: List[Tuple[str, str]] = []
        self.existing_index: Dict[str, Dict[str, str]] = {}  # target type id -> {match value lower: object id}
        self.objects_by_type: Dict[str, List[Dict[str, Any]]] = {}
        self.deferred_records: List[Tuple[Dict[str, Any], str]] = []
        self._warned: Set[str] = set()
        self.icon_by_name: Dict[str, str] = {}
        self.fallback_icon_id: Optional[str] = None
        self.reference_type_by_name: Dict[str, str] = {}
        self.types_created = 0
        self.attributes_created = 0
        self.structure_failures: List[Dict[str, Any]] = []
        self.match_attr_id_by_type: Dict[str, Optional[str]] = {}  # target type id -> attr id for --match-by
        self.cross_site = ((manifest.get("source") or {}).get("site") or "").lower() != (args.site or "").lower()

    # --- mapping -------------------------------------------------------

    def mapped_type_name(self, name: str) -> str:
        return self.mapping["objectTypes"].get(name, name)

    def mapped_attr_name(self, type_name: str, attr_name: str) -> str:
        per_type = self.mapping["attributes"].get(type_name) or {}
        return per_type.get(attr_name, self.mapping["attributes"].get("*", {}).get(attr_name, attr_name))

    def reset_maps(self) -> None:
        self.type_map = {}
        self.attr_map = {}
        self.missing_types = []
        self.missing_attrs = []

    def build_maps(self) -> None:
        log("INFO", "Mapping backup object types and attributes onto the target schema …")
        target_types = {norm(t.get("name"), self.ignore_case): str(t["id"]) for t in self.target.types}

        for bt in self.manifest.get("objectTypes") or []:
            bname = bt.get("name")
            if not bname:
                continue
            tname = self.mapped_type_name(bname)
            tid = target_types.get(norm(tname, self.ignore_case))
            if not tid:
                self.missing_types.append(bname)
                continue
            self.type_map[bname] = tid

            target_attrs = {
                norm(d.get("name"), self.ignore_case): d
                for d in self.target.attrs_by_type.get(tid, [])
            }
            for ba in bt.get("attributes") or []:
                ba_name = ba.get("name")
                if not ba_name:
                    continue
                mapped = self.mapped_attr_name(bname, ba_name)
                d = target_attrs.get(norm(mapped, self.ignore_case))
                if not d:
                    if is_writable_backup_attr(ba):
                        self.missing_attrs.append((bname, ba_name))
                    continue
                self.attr_map[(bname, ba_name)] = d

        log(
            "INFO",
            f"Mapped {len(self.type_map)} object type(s); "
            f"{len(self.missing_types)} missing in target; {len(self.missing_attrs)} writable attribute(s) missing",
        )

    def print_plan(self) -> None:
        table = Table(title="Restore plan (backup -> target schema)")
        table.add_column("Backup object type")
        table.add_column("Target type id")
        table.add_column("Objects", justify="right")
        table.add_column("Status")
        for bt in self.manifest.get("objectTypes") or []:
            name = bt.get("name")
            count = len(self.objects_by_type.get(name, []))
            if name in self.type_map:
                table.add_row(name, self.type_map[name], str(count), "mapped")
            else:
                table.add_row(name, "—", str(count), "MISSING IN TARGET")
        console.print(table)

        if self.missing_attrs:
            at = Table(title="Attributes present in backup but missing in target (values will be dropped)")
            at.add_column("Object type")
            at.add_column("Attribute")
            for tn, an in self.missing_attrs[:200]:
                at.add_row(tn, an)
            console.print(at)
            if len(self.missing_attrs) > 200:
                log("WARN", f"… and {len(self.missing_attrs) - 200} more missing attribute(s)")

    # --- schema structure creation --------------------------------------

    async def load_structure_lookups(self) -> None:
        if not self.status_by_name:
            statuses = await self.api.list_status_types()
            self.status_by_name = {str(st.get("name", "")).lower(): str(st.get("id"))
                                   for st in statuses if st.get("name")}
            log("INFO", f"Target status types available: {len(self.status_by_name)}")
        icons = await self.api.list_global_icons()
        icons += await self.api.list_schema_icons(str(self.args.schema_id))
        for ic in icons:
            name = (ic.get("name") or "").strip().lower()
            if name and name not in self.icon_by_name:
                self.icon_by_name[name] = str(ic.get("id"))
        if icons:
            self.fallback_icon_id = str(icons[0].get("id"))
        log("INFO", f"Target icons available: {len(self.icon_by_name)}")

        for rt in await self.api.list_reference_types():
            name = (rt.get("name") or "").strip().lower()
            if name:
                self.reference_type_by_name[name] = str(rt.get("id"))
        log("INFO", f"Target reference types available: {len(self.reference_type_by_name)}")

    def resolve_icon_id(self, backup_type: Dict[str, Any]) -> Optional[str]:
        icon = backup_type.get("icon") or {}
        name = (icon.get("name") or "").strip().lower()
        if name and name in self.icon_by_name:
            return self.icon_by_name[name]
        if name:
            self.warn_once(f"icon:{name}", f"Icon {icon.get('name')!r} does not exist in the target; "
                                           f"affected object types get a default icon")
        return self.fallback_icon_id

    async def create_missing_types(self) -> None:
        wanted = [t for t in (self.manifest.get("objectTypes") or []) if t.get("name")]
        existing = {norm(t.get("name"), self.ignore_case) for t in self.target.types}
        todo = [t for t in structure_creation_order(wanted, self.ignore_case)
                if norm(t.get("name"), self.ignore_case) not in existing]
        if not todo:
            log("INFO", "All backup object types already exist in the target")
            return

        log("INFO", f"Creating {len(todo)} missing object type(s), parents first …")
        # name -> target id, grows as we go so children can point at their new parent
        by_name = {norm(t.get("name"), self.ignore_case): str(t["id"]) for t in self.target.types}

        for i, bt in enumerate(todo, start=1):
            name = bt["name"]
            payload: Dict[str, Any] = {
                "name": name,
                "objectSchemaId": str(self.args.schema_id),
                "iconId": self.resolve_icon_id(bt),
            }
            if bt.get("description"):
                payload["description"] = bt["description"]
            if bt.get("abstract"):
                payload["abstractObjectType"] = True
            if bt.get("inherited"):
                payload["inherited"] = True
            parent = norm(bt.get("parentName"), self.ignore_case)
            if parent:
                parent_id = by_name.get(parent)
                if parent_id:
                    payload["parentObjectTypeId"] = parent_id
                else:
                    log("WARN", f"{name}: parent {bt.get('parentName')!r} not found in target; creating as a root type")
            if not payload["iconId"]:
                log("WARN", f"{name}: no icon available in target; skipping (iconId is required by the API)")
                self.structure_failures.append({"objectType": name, "phase": "create-type", "error": "no icon available"})
                continue

            if self.args.dry_run:
                log("INFO", f"[dry-run] [{i}/{len(todo)}] would CREATE object type {name!r}"
                            f"{' under ' + str(bt.get('parentName')) if payload.get('parentObjectTypeId') else ''}")
                fake_id = f"dry-run-type-{i}"
                by_name[norm(name, self.ignore_case)] = fake_id
                # graft a stand-in onto the snapshot so attribute and object previews work
                stand_in = {"id": fake_id, "name": name,
                            "abstractObjectType": bool(bt.get("abstract")),
                            "parentObjectTypeId": payload.get("parentObjectTypeId")}
                self.target.types.append(stand_in)
                self.target.type_by_id[fake_id] = stand_in
                self.target.attrs_by_type.setdefault(fake_id, [])
                self.types_created += 1
                continue
            try:
                created = await self.api.create_object_type(payload)
                by_name[norm(name, self.ignore_case)] = str(created.get("id"))
                self.types_created += 1
                log("INFO", f"[{i}/{len(todo)}] created object type {name!r} -> id {created.get('id')}")
            except AssetsApiError as ex:
                self.structure_failures.append({"objectType": name, "phase": "create-type", "error": str(ex)})
                log("WARN", f"[{i}/{len(todo)}] FAILED creating object type {name!r}: {ex}")

    def build_attribute_payload(self, ba: Dict[str, Any], types_by_name: Dict[str, str],
                                owner: str) -> Optional[Dict[str, Any]]:
        a_type = ba.get("type")
        payload: Dict[str, Any] = {"name": ba["name"], "type": a_type}
        if ba.get("description"):
            payload["description"] = ba["description"]
        if ba.get("label"):
            payload["label"] = True
        for field in ("minimumCardinality", "maximumCardinality"):
            if ba.get(field) is not None:
                payload[field] = ba[field]
        for flag in ("summable", "hidden", "includeChildObjectTypes"):
            if ba.get(flag):
                payload[flag] = True
        if ba.get("unique"):
            payload["uniqueAttribute"] = True

        if a_type == T_DEFAULT:
            payload["defaultTypeId"] = ba.get("dataTypeId") if ba.get("dataTypeId") is not None else 0
            for src, dst in (("options", "options"), ("suffix", "suffix"), ("regexValidation", "regexValidation")):
                if ba.get(src):
                    payload[dst] = ba[src]
        elif a_type == T_REFERENCE:
            ref_name = ba.get("referenceObjectTypeName")
            ref_id = types_by_name.get(norm(self.mapped_type_name(ref_name or ""), self.ignore_case)) \
                or types_by_name.get(norm(ref_name or "", self.ignore_case))
            if not ref_id:
                log("WARN", f"{owner}.{ba['name']}: referenced object type {ref_name!r} does not exist "
                            f"in the target; attribute skipped")
                return None
            payload["typeValue"] = ref_id
            rt_name = (ba.get("referenceTypeName") or "").strip().lower()
            payload["additionalValue"] = self.reference_type_by_name.get(rt_name) or \
                (next(iter(self.reference_type_by_name.values())) if self.reference_type_by_name else "1")
            if rt_name and rt_name not in self.reference_type_by_name:
                self.warn_once(f"reftype:{rt_name}",
                               f"Reference type {ba.get('referenceTypeName')!r} missing in target; using a default")
            if ba.get("qlQuery"):
                payload["iql"] = ba["qlQuery"]
        elif a_type == T_STATUS:
            ids = [self.status_by_name[n.strip().lower()]
                   for n in (ba.get("statusTypeNames") or [])
                   if n and n.strip().lower() in self.status_by_name]
            if ids:
                payload["typeValueMulti"] = ids
        return payload

    async def create_missing_attributes(self) -> None:
        types_by_name = {norm(t.get("name"), self.ignore_case): str(t["id"]) for t in self.target.types}
        planned: List[Tuple[str, str, Dict[str, Any]]] = []

        for bt in self.manifest.get("objectTypes") or []:
            tname = bt.get("name")
            tid = types_by_name.get(norm(self.mapped_type_name(tname or ""), self.ignore_case))
            if not tid:
                continue
            have = {norm(d.get("name"), self.ignore_case) for d in self.target.attrs_by_type.get(tid, [])}
            for ba in bt.get("attributes") or []:
                if not ba.get("name") or ba.get("system"):
                    continue  # Key/Created/Updated are created by Assets itself
                target_name = self.mapped_attr_name(tname, ba["name"])
                if norm(target_name, self.ignore_case) in have:
                    continue
                payload = self.build_attribute_payload({**ba, "name": target_name}, types_by_name, tname)
                if payload:
                    planned.append((tname, tid, payload))

        if not planned:
            log("INFO", "All backup attributes already exist in the target")
            return

        log("INFO", f"Creating {len(planned)} missing attribute(s) across {len({p[0] for p in planned})} object type(s) …")
        for i, (tname, tid, payload) in enumerate(planned, start=1):
            if self.args.dry_run:
                log("INFO", f"[dry-run] [{i}/{len(planned)}] would CREATE attribute "
                            f"{tname}.{payload['name']} (type={ATTR_TYPE_NAMES.get(payload['type'])})")
                stand_in = {
                    "id": f"dry-run-attr-{i}", "name": payload["name"], "type": payload["type"],
                    "editable": True, "system": False, "label": payload.get("label", False),
                    "minimumCardinality": payload.get("minimumCardinality", 0),
                    "maximumCardinality": payload.get("maximumCardinality", 1),
                    "defaultType": ({"id": payload["defaultTypeId"], "name": ""}
                                    if payload.get("defaultTypeId") is not None else None),
                    "referenceObjectTypeId": payload.get("typeValue"),
                }
                self.target.attrs_by_type.setdefault(tid, []).append(stand_in)
                self.target.attr_by_id[stand_in["id"]] = stand_in
                self.attributes_created += 1
                continue
            try:
                await self.api.create_object_type_attribute(tid, payload)
                self.attributes_created += 1
                if i % 25 == 0 or i == len(planned):
                    log("INFO", f"  attributes {i}/{len(planned)} created")
            except AssetsApiError as ex:
                self.structure_failures.append({"objectType": tname, "attribute": payload["name"],
                                                "phase": "create-attribute", "error": str(ex)})
                log("WARN", f"[{i}/{len(planned)}] FAILED creating {tname}.{payload['name']}: {ex}")

    async def create_missing_structure(self) -> None:
        log("INFO", "STRUCTURE — creating object types and attributes missing from the target")
        if (self.manifest.get("formatVersion") or 1) < 2:
            log("WARN", "This backup predates schema-structure capture (formatVersion < 2): it has no icon "
                        "names and no status value names. Object types will get a default icon and status "
                        "attributes will be created with no allowed values. Re-run the backup to capture them.")
        await self.load_structure_lookups()
        await self.create_missing_types()
        if not self.args.dry_run and self.types_created:
            self.target = await SchemaSnapshot.load(self.api, str(self.args.schema_id), self.args.max_workers)
        await self.create_missing_attributes()
        if not self.args.dry_run and self.attributes_created:
            self.target = await SchemaSnapshot.load(self.api, str(self.args.schema_id), self.args.max_workers)
        log("INFO", f"STRUCTURE done: {self.types_created} object type(s), "
                    f"{self.attributes_created} attribute(s) created, {len(self.structure_failures)} failure(s)")

    # --- target state --------------------------------------------------

    async def load_target_state(self) -> None:
        statuses = await self.api.list_status_types()
        self.status_by_name = {str(s.get("name", "")).lower(): str(s.get("id")) for s in statuses if s.get("name")}
        log("INFO", f"Target status types available: {len(self.status_by_name)}")

        log("INFO", f"Indexing existing target objects (match-by={self.args.match_by}) …")
        mapped = sorted(self.type_map.items(), key=lambda kv: kv[0].lower())

        match_attr_name = self.args.match_by.split(":", 1)[1] if self.args.match_by.startswith("attribute:") else None
        for bname, tid in mapped:
            if not match_attr_name:
                self.match_attr_id_by_type[tid] = None
                continue
            d = self.attr_map.get((bname, match_attr_name))
            if not d:
                log("WARN", f"{bname}: no target attribute for --match-by {self.args.match_by!r}; "
                            f"objects of this type cannot be matched and will be created")
            self.match_attr_id_by_type[tid] = str(d["id"]) if d else None

        for i, (bname, tid) in enumerate(mapped, start=1):
            tname = self.target.type_name(tid)
            if str(tid).startswith("dry-run-"):
                self.existing_index[tid] = {}
                continue
            existing = await self.api.fetch_all(f"objectTypeId = {tid}", self.args.page_size, label=f"{tname} (existing)")
            index: Dict[str, str] = {}
            for obj in existing:
                oid = str(obj.get("id"))
                label = (obj.get("label") or "").strip().lower()
                if label:
                    self.ctx.label_map.setdefault((norm(bname, True), label), oid)
                    self.ctx.label_map.setdefault((norm(tname, True), label), oid)
                mv = match_value_for_target(obj, self.args.match_by, self.match_attr_id_by_type.get(tid))
                if mv is None:
                    continue
                k = str(mv).strip().lower()
                if k in index:
                    log("WARN", f"{tname}: duplicate match value {mv!r} in target; keeping object {index[k]}")
                    continue
                index[k] = oid
            self.existing_index[tid] = index
            log("INFO", f"[{i}/{len(mapped)}] {tname}: {len(existing)} existing object(s) indexed")

        # Reference targets that live outside the backup (excluded types, pre-existing data)
        # still need to be resolvable, so index those target types by label as well.
        indexed = set(self.type_map.values())
        referenced: Set[str] = set()
        for d in self.attr_map.values():
            if d.get("type") != T_REFERENCE:
                continue
            rid = d.get("referenceObjectTypeId") or (d.get("referenceObjectType") or {}).get("id")
            if rid and str(rid) not in indexed and not str(rid).startswith("dry-run-"):
                referenced.add(str(rid))
        if referenced:
            log("INFO", f"Indexing {len(referenced)} referenced target type(s) not present in the backup …")
            for rid in sorted(referenced):
                tname = self.target.type_name(rid)
                try:
                    objs = await self.api.fetch_all(f"objectTypeId = {rid}", self.args.page_size,
                                                    label=f"{tname} (reference target)")
                except AssetsApiError as ex:
                    log("WARN", f"Could not index referenced type {tname}: {ex}")
                    continue
                for obj in objs:
                    label = (obj.get("label") or "").strip().lower()
                    if label:
                        self.ctx.label_map.setdefault((norm(tname, True), label), str(obj.get("id")))
                log("INFO", f"  {tname}: {len(objs)} object(s) available as reference targets")

    # --- payload building ----------------------------------------------

    def warn_once(self, key: str, message: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log("WARN", message)

    async def value_for(
        self,
        backup_attr: Dict[str, Any],
        target_def: Dict[str, Any],
        record: Dict[str, Any],
        attr_name: str,
        defer_refs: bool,
        unresolved: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Optional[List[Dict[str, str]]], bool]:
        """Return (objectAttributeValues, deferred). None means 'do not send'."""
        a_type = target_def.get("type")
        out: List[Dict[str, str]] = []
        deferred = False

        for v in backup_attr.get("values") or []:
            if a_type == T_REFERENCE:
                if defer_refs:
                    deferred = True
                    continue
                target_id = self.resolve_reference(v, target_def, record, attr_name)
                if target_id is None:
                    deferred = True
                    if unresolved is not None:
                        unresolved.append({
                            "objectKey": record.get("objectKey"),
                            "objectType": record.get("objectTypeName"),
                            "attribute": attr_name,
                            "referencedObjectKey": v.get("objectKey"),
                            "referencedLabel": v.get("label"),
                            "referencedObjectType": v.get("objectTypeName"),
                        })
                    continue
                out.append({"value": target_id})
            elif a_type == T_USER:
                account_id = v.get("accountId")
                if self.args.resolve_users_by_email and v.get("emailAddress"):
                    resolved = await resolve_user_by_email(self.api.client, self.args.site, v["emailAddress"], self.user_cache)
                    account_id = resolved or account_id
                if account_id:
                    out.append({"value": account_id})
            elif a_type == T_STATUS:
                sname = str(v.get("name") or "").lower()
                sid = self.status_by_name.get(sname)
                if sid:
                    out.append({"value": sid})
                else:
                    log("WARN", f"{record.get('objectKey')}: status {v.get('name')!r} not found in target; attribute {attr_name} dropped")
            elif a_type == T_GROUP:
                if v.get("name"):
                    out.append({"value": v["name"]})
            elif a_type in (T_PROJECT, T_VERSION, T_CONFLUENCE):
                raw = v.get("value") or v.get("id") or v.get("key")
                if raw:
                    out.append({"value": str(raw)})
                    if self.cross_site:
                        self.warn_once(
                            f"{attr_name}:{a_type}",
                            f"Attribute {attr_name!r} is a {ATTR_TYPE_NAMES.get(a_type)} reference. Its id is "
                            f"specific to the source site, so it may not resolve on {self.args.site}; "
                            f"check these values after the restore.",
                        )
            else:
                raw = v.get("value")
                if self.args.date_source == "display" and target_def.get("type") == T_DEFAULT and (target_def.get("defaultType") or {}).get("id") in DATE_DEFAULT_TYPE_IDS:
                    raw = v.get("display") or raw
                if raw is None:
                    continue
                out.append({"value": str(raw)})

        max_card = target_def.get("maximumCardinality")
        if isinstance(max_card, int) and max_card > 0 and len(out) > max_card:
            log("WARN", f"{record.get('objectKey')}: attribute {attr_name} has {len(out)} value(s) but target allows {max_card}; truncating")
            out = out[:max_card]

        if not out and deferred:
            return None, True
        return out, deferred

    def resolve_reference(
        self,
        value: Dict[str, Any],
        target_def: Dict[str, Any],
        record: Dict[str, Any],
        attr_name: str,
    ) -> Optional[str]:
        key = value.get("objectKey")
        if key and key in self.ctx.key_map:
            return self.ctx.key_map[key]
        ref_type_name = value.get("objectTypeName")
        label = (value.get("label") or "").strip().lower()
        if ref_type_name and label:
            # try the backup's name for the referenced type and, for renamed schemas, the
            # target's name for it -- objects outside the backup are indexed under the latter
            for candidate in {ref_type_name, self.mapped_type_name(ref_type_name)}:
                hit = self.ctx.label_map.get((norm(candidate, True), label))
                if hit:
                    return hit
        return None

    async def build_payload(
        self,
        record: Dict[str, Any],
        target_type_id: str,
        *,
        defer_refs: bool,
        for_update: bool,
        only_refs: bool = False,
        unresolved: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        bt_name = record.get("objectTypeName")
        attributes: List[Dict[str, Any]] = []
        any_deferred = False
        backup_attrs = record.get("attributes") or {}

        for attr_name, backup_attr in backup_attrs.items():
            target_def = self.attr_map.get((bt_name, attr_name))
            if not target_def or not is_writable(target_def):
                continue
            if only_refs and target_def.get("type") != T_REFERENCE:
                continue
            values, deferred = await self.value_for(backup_attr, target_def, record, attr_name,
                                                    defer_refs, unresolved)
            any_deferred = any_deferred or deferred
            if values is None:
                continue
            if not values and not for_update:
                continue
            attributes.append({"objectTypeAttributeId": str(target_def["id"]), "objectAttributeValues": values})

        if for_update and not only_refs and not self.args.no_clear:
            # Attributes present in target but absent from the backup record get cleared, so a
            # restore reproduces the backed-up state rather than merging into whatever is there.
            mapped_ids = {
                str(self.attr_map[(bt_name, a)]["id"])
                for a in backup_attrs
                if (bt_name, a) in self.attr_map
            }
            for target_def in self.target.attrs_by_type.get(target_type_id, []):
                if not is_writable(target_def) or (target_def.get("minimumCardinality") or 0) > 0:
                    continue
                if str(target_def["id"]) in mapped_ids:
                    continue
                attributes.append({"objectTypeAttributeId": str(target_def["id"]), "objectAttributeValues": []})

        return {"objectTypeId": str(target_type_id), "attributes": attributes}, any_deferred

    # --- passes ---------------------------------------------------------

    async def pass_one(self) -> None:
        order = build_dependency_order(self.manifest.get("objectTypes") or [], self.ignore_case)
        order = [n for n in order if n in self.type_map]
        log("INFO", f"PASS 1/2 — writing objects across {len(order)} object type(s), resolving references where possible")

        for i, bname in enumerate(order, start=1):
            records = self.objects_by_type.get(bname, [])
            tid = self.type_map[bname]
            if not records:
                log("INFO", f"[{i}/{len(order)}] {bname}: no objects in backup")
                continue
            # Group by match value first: two records that resolve to the same target object
            # must be handled in sequence, otherwise both see "not present" and both create.
            groups: Dict[str, List[Dict[str, Any]]] = {}
            for n, rec in enumerate(records):
                mv = match_value_for(rec, self.args.match_by)
                gk = str(mv).strip().lower() if mv is not None else f"\x00unmatchable-{n}"
                groups.setdefault(gk, []).append(rec)
            log("INFO", f"[{i}/{len(order)}] {bname}: restoring {len(records)} object(s) "
                        f"in {len(groups)} group(s) into target type {tid} …")
            done = 0

            async def handle(group: List[Dict[str, Any]], _tid=tid, _bname=bname, _total=len(records), _i=i) -> None:
                nonlocal done
                for record in group:
                    await self.restore_one(record, _tid, _bname)
                    done += 1
                    if done % PROGRESS_EVERY == 0 or done == _total:
                        log("INFO", f"[{_i}/{len(order)}] {_bname}: {done}/{_total} processed "
                                    f"(created={self.ctx.created} updated={self.ctx.updated} skipped={self.ctx.skipped} failed={self.ctx.failed})")

            await bounded_gather(list(groups.values()), handle, self.args.max_workers)

        if self.ctx.unmatchable:
            log("WARN", f"{self.ctx.unmatchable} object(s) carry no value for --match-by {self.args.match_by!r}; "
                        f"they cannot be matched against the target and are created on every run. "
                        f"Pick a different --match-by to make the restore idempotent for them.")
        log("INFO", f"PASS 1/2 done: created={self.ctx.created} updated={self.ctx.updated} "
                    f"skipped={self.ctx.skipped} failed={self.ctx.failed}; {len(self.deferred_records)} object(s) need reference linking")

    async def restore_one(self, record: Dict[str, Any], target_type_id: str, bname: str) -> None:
        match_val = match_value_for(record, self.args.match_by)
        index = self.existing_index.setdefault(target_type_id, {})
        if match_val is None:
            self.ctx.unmatchable += 1
            log("DEBUG", f"{record.get('objectKey')}: no value for --match-by {self.args.match_by}; "
                         f"cannot be matched, will always be created")
        existing_id = index.get(str(match_val).strip().lower()) if match_val is not None else None

        try:
            if existing_id and self.args.on_existing == "skip":
                self.ctx.skipped += 1
                if record.get("objectKey"):
                    self.ctx.key_map[record["objectKey"]] = existing_id
                self.register_label(record, existing_id)
                log("DEBUG", f"{record.get('objectKey')}: exists as {existing_id}; skipped")
                return

            if existing_id and self.args.on_existing == "update":
                payload, deferred = await self.build_payload(record, target_type_id, defer_refs=False, for_update=True)
                if self.args.dry_run:
                    log("INFO", f"[dry-run] would UPDATE {bname}/{match_val!r} -> object {existing_id} ({len(payload['attributes'])} attribute(s))")
                else:
                    await self.api.update_object(existing_id, payload)
                self.ctx.updated += 1
                new_id = existing_id
            else:
                payload, deferred = await self.build_payload(record, target_type_id, defer_refs=False, for_update=False)
                if self.args.dry_run:
                    log("INFO", f"[dry-run] would CREATE {bname}/{match_val!r} ({len(payload['attributes'])} attribute(s))")
                    new_id = f"dry-run-{record.get('objectKey') or match_val}"
                else:
                    created = await self.api.create_object(payload)
                    new_id = str(created.get("id"))
                self.ctx.created += 1
                if match_val is not None:
                    index[str(match_val).strip().lower()] = new_id

            if record.get("objectKey"):
                self.ctx.key_map[record["objectKey"]] = new_id
            self.register_label(record, new_id)
            if deferred:
                self.deferred_records.append((record, target_type_id))

        except AssetsApiError as ex:
            self.ctx.failed += 1
            self.ctx.failures.append({
                "objectKey": record.get("objectKey"),
                "objectType": bname,
                "phase": "write",
                "error": str(ex),
            })
            log("WARN", f"FAILED {bname}/{record.get('objectKey')}: {ex}")
            if self.args.fail_fast:
                raise

    def register_label(self, record: Dict[str, Any], object_id: str) -> None:
        label = (record.get("label") or "").strip().lower()
        tname = record.get("objectTypeName")
        if label and tname:
            self.ctx.label_map[(norm(tname, True), label)] = object_id

    async def pass_two(self) -> None:
        pending = self.deferred_records
        if not pending:
            log("INFO", "PASS 2/2 — no object references to link")
            return
        log("INFO", f"PASS 2/2 — linking object references for {len(pending)} object(s)")
        done = 0

        async def link(item: Tuple[Dict[str, Any], str]) -> None:
            nonlocal done
            record, target_type_id = item
            key = record.get("objectKey")
            object_id = self.ctx.key_map.get(key) if key else None
            done += 1
            if not object_id:
                self.ctx.refs_unresolved += 1
                self.ctx.unresolved.append({"objectKey": key, "objectType": record.get("objectTypeName"),
                                            "reason": "target object id unknown (its write failed or it was skipped)"})
                return
            try:
                still_unresolved: List[Dict[str, Any]] = []
                payload, _ = await self.build_payload(record, target_type_id, defer_refs=False,
                                                      for_update=True, only_refs=True,
                                                      unresolved=still_unresolved)
                sendable = [a for a in payload["attributes"] if a["objectAttributeValues"]]
                if still_unresolved:
                    # A partially resolved multi-value reference is written as a partial list,
                    # which replaces the attribute -- so record exactly what was lost.
                    self.ctx.refs_unresolved += len(still_unresolved)
                    for u in still_unresolved:
                        u["reason"] = "referenced object not found in target"
                    self.ctx.unresolved.extend(still_unresolved)
                    log("WARN", f"{key}: {len(still_unresolved)} reference value(s) could not be resolved "
                                f"in the target and are not restored")
                if not sendable:
                    return
                payload["attributes"] = sendable
                if self.args.dry_run:
                    log("INFO", f"[dry-run] would LINK {key} -> object {object_id} ({len(sendable)} reference attribute(s))")
                else:
                    await self.api.update_object(object_id, payload)
                self.ctx.refs_linked += 1
            except AssetsApiError as ex:
                self.ctx.failed += 1
                self.ctx.failures.append({
                    "objectKey": key,
                    "objectType": record.get("objectTypeName"),
                    "phase": "link-references",
                    "error": str(ex),
                })
                log("WARN", f"FAILED linking {key}: {ex}")
                if self.args.fail_fast:
                    raise
            finally:
                if done % PROGRESS_EVERY == 0 or done == len(pending):
                    log("INFO", f"PASS 2/2: {done}/{len(pending)} processed (linked={self.ctx.refs_linked} unresolved={self.ctx.refs_unresolved})")

        await bounded_gather(pending, link, self.args.max_workers)
        log("INFO", f"PASS 2/2 done: linked={self.ctx.refs_linked} unresolved={self.ctx.refs_unresolved}")

    async def delete_extra(self) -> None:
        if not self.args.delete_extra:
            return
        wanted: Dict[str, Set[str]] = {}
        for bname, tid in self.type_map.items():
            vals = set()
            for rec in self.objects_by_type.get(bname, []):
                mv = match_value_for(rec, self.args.match_by)
                if mv is not None:
                    vals.add(str(mv).strip().lower())
            wanted[tid] = vals

        victims: List[Tuple[str, str, str]] = []
        for tid, index in self.existing_index.items():
            for mv, oid in index.items():
                if mv not in wanted.get(tid, set()):
                    victims.append((tid, mv, oid))

        if not victims:
            log("INFO", "--delete-extra: no target objects outside the backup; nothing to delete")
            return

        log("WARN", f"--delete-extra: {len(victims)} target object(s) are NOT in the backup and will be DELETED")
        for tid, mv, oid in victims[:50]:
            log("WARN", f"  would delete {self.target.type_name(tid)} / {mv!r} (object {oid})")
        if len(victims) > 50:
            log("WARN", f"  … and {len(victims) - 50} more")

        if self.args.dry_run:
            log("INFO", "[dry-run] no deletions performed")
            return
        if not self.args.yes:
            answer = input(f"Delete {len(victims)} object(s) from the target schema? (type 'delete' to confirm): ")
            if answer.strip().lower() != "delete":
                log("INFO", "Deletion cancelled by user")
                return

        # Objects still referenced by others can refuse deletion, so sweep repeatedly:
        # each round frees references for the next one. Stop when a round makes no progress.
        pending = list(victims)
        for round_no in range(1, 4):
            done = 0
            blocked: List[Tuple[str, str, str]] = []
            log("INFO", f"delete-extra round {round_no}: {len(pending)} object(s) to delete")

            async def kill(item: Tuple[str, str, str], _total=len(pending), _round=round_no) -> None:
                nonlocal done
                tid, mv, oid = item
                try:
                    await self.api.delete_object(oid)
                    self.ctx.deleted += 1
                except AssetsApiError as ex:
                    blocked.append(item)
                    log("WARN", f"round {_round}: could not delete {oid} ({mv!r}): {ex}")
                finally:
                    done += 1
                    if done % PROGRESS_EVERY == 0 or done == _total:
                        log("INFO", f"delete-extra round {_round}: {done}/{_total} processed (deleted={self.ctx.deleted})")

            await bounded_gather(pending, kill, self.args.max_workers)
            if not blocked or len(blocked) == len(pending):
                pending = blocked
                break
            pending = blocked

        for tid, mv, oid in pending:
            self.ctx.failed += 1
            self.ctx.failures.append({
                "objectKey": mv,
                "objectType": self.target.type_name(tid),
                "phase": "delete",
                "error": "still blocked after 3 deletion rounds (likely referenced by another object)",
            })
        if pending:
            log("WARN", f"--delete-extra: {len(pending)} object(s) could not be deleted")
        log("INFO", f"--delete-extra done: deleted={self.ctx.deleted} blocked={len(pending)}")


def is_writable_backup_attr(backup_attr_def: Dict[str, Any]) -> bool:
    return bool(backup_attr_def.get("editable", True)) and not bool(backup_attr_def.get("system", False))


async def cmd_restore(args: argparse.Namespace) -> int:
    args = ask_if_missing(args)
    manifest, objects = load_backup(Path(args.input))

    log("INFO", f"RESTORE started: -> site={args.site} schema={args.schema_id} "
                f"match-by={args.match_by} on-existing={args.on_existing} dry-run={args.dry_run}")

    async with make_client(args.email, args.api_token, args.trace_http) as client:
        api = await Assets.connect(client, args.site)
        target = await SchemaSnapshot.load(api, args.schema_id, args.max_workers)

        restorer = Restorer(args, api, target, manifest, objects)

        keep = select_types([{"name": t.get("name")} for t in (manifest.get("objectTypes") or [])],
                            args.include_type, args.exclude_type)
        keep_names = {t["name"] for t in keep}
        if args.include_type or args.exclude_type:
            log("INFO", f"Type filter applied: {len(keep_names)}/{len(manifest.get('objectTypes') or [])} backup type(s) selected")
            manifest["objectTypes"] = [t for t in (manifest.get("objectTypes") or []) if t.get("name") in keep_names]
            objects = [o for o in objects if o.get("objectTypeName") in keep_names]
            restorer.objects = objects

        for o in objects:
            restorer.objects_by_type.setdefault(o.get("objectTypeName"), []).append(o)

        restorer.build_maps()
        restorer.print_plan()

        collisions = find_match_collisions(restorer.objects_by_type, args.match_by)
        if collisions:
            lost = sum(len(v) - 1 for d in collisions.values() for v in d.values())
            ct = Table(title=f"Objects sharing a --match-by {args.match_by!r} value")
            ct.add_column("Object type")
            ct.add_column("Shared value")
            ct.add_column("Objects", justify="right")
            shown = 0
            for tname, dupes in sorted(collisions.items()):
                for value, recs in sorted(dupes.items(), key=lambda kv: -len(kv[1])):
                    if shown < 25:
                        ct.add_row(tname, value[:70], str(len(recs)))
                        shown += 1
            console.print(ct)
            if shown < sum(len(d) for d in collisions.values()):
                log("WARN", f"… and {sum(len(d) for d in collisions.values()) - shown} more shared value(s)")
            log("ERROR" if not args.allow_match_collisions else "WARN",
                f"{lost} object(s) would be written onto an object that already took their "
                f"--match-by value, and would not exist in the target.")
            if not args.allow_match_collisions:
                log("ERROR", "Nothing has been written. Use --match-by key for a fresh or same-schema "
                             "restore (object keys are unique), --match-by attribute:<Name> if you have a "
                             "business key, or --allow-match-collisions to accept the loss.")
                return 2

        if args.create_missing_types:
            await restorer.create_missing_structure()
            restorer.reset_maps()
            restorer.build_maps()
            if not args.dry_run:
                restorer.print_plan()

        empty_missing = [t for t in restorer.missing_types if not restorer.objects_by_type.get(t)]
        lossy_missing = [t for t in restorer.missing_types if restorer.objects_by_type.get(t)]
        if empty_missing:
            log("WARN", f"{len(empty_missing)} object type(s) missing in target but empty in the backup "
                        f"(harmless): {', '.join(empty_missing[:20])}")
        if lossy_missing and not args.skip_missing_types and not (args.create_missing_types and args.dry_run):
            dropped = sum(len(restorer.objects_by_type.get(t, [])) for t in lossy_missing)
            log("ERROR", f"{len(lossy_missing)} object type(s) holding {dropped} backed-up object(s) do not exist "
                         f"in the target schema: {', '.join(lossy_missing[:20])}")
            log("ERROR", "Create them first (see export_assets_schema_with_icons.py) or re-run with --skip-missing-types.")
            return 2
        if lossy_missing:
            dropped = sum(len(restorer.objects_by_type.get(t, [])) for t in lossy_missing)
            log("WARN", f"Skipping {len(lossy_missing)} unmapped object type(s), dropping {dropped} object(s): "
                        f"{', '.join(lossy_missing[:20])}")

        await restorer.load_target_state()
        await restorer.pass_one()
        await restorer.pass_two()
        await restorer.delete_extra()

        ctx = restorer.ctx
        table = Table(title="Restore summary")
        table.add_column("Metric")
        table.add_column("Count", justify="right")
        for name, value in [
            ("object types created", restorer.types_created),
            ("attributes created", restorer.attributes_created),
            ("objects in backup", len(objects)),
            ("created", ctx.created),
            ("updated", ctx.updated),
            ("skipped (already existed)", ctx.skipped),
            ("reference links written", ctx.refs_linked),
            ("references unresolved", ctx.refs_unresolved),
            ("deleted (--delete-extra)", ctx.deleted),
            ("failed", ctx.failed),
        ]:
            table.add_row(name, str(value))
        console.print(table)

        if args.report:
            report = {
                "finishedAt": iso_now(),
                "dryRun": args.dry_run,
                "source": manifest.get("source"),
                "target": {"site": args.site, "workspaceId": api.workspace_id, "schemaId": str(args.schema_id),
                           "schemaName": target.schema.get("name")},
                "options": {"matchBy": args.match_by, "onExisting": args.on_existing,
                            "ignoreCase": args.ignore_case, "deleteExtra": args.delete_extra},
                "typeMapping": {k: v for k, v in restorer.type_map.items()},
                "missingTypes": restorer.missing_types,
                "missingAttributes": [{"objectType": t, "attribute": a} for t, a in restorer.missing_attrs],
                "counts": {
                    "backupObjects": len(objects), "created": ctx.created, "updated": ctx.updated,
                    "skipped": ctx.skipped, "failed": ctx.failed, "deleted": ctx.deleted,
                    "referencesLinked": ctx.refs_linked, "referencesUnresolved": ctx.refs_unresolved,
                    "unmatchable": ctx.unmatchable,
                    "objectTypesCreated": restorer.types_created,
                    "attributesCreated": restorer.attributes_created,
                },
                "structureFailures": restorer.structure_failures,
                "failures": ctx.failures,
                "unresolvedReferences": ctx.unresolved,
            }
            Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
            log("INFO", f"Wrote restore report to {args.report}")

        incomplete = ctx.refs_unresolved > 0 and not args.allow_unresolved_references
        if ctx.refs_unresolved:
            log("WARN", f"{ctx.refs_unresolved} reference value(s) were not restored because the referenced "
                        f"object does not exist in the target. See --report for the full list"
                        + ("" if incomplete else " (accepted via --allow-unresolved-references)"))
        if restorer.structure_failures:
            log("WARN", f"{len(restorer.structure_failures)} schema structure item(s) could not be created; "
                        f"see --report for details")
        clean = ctx.failed == 0 and not incomplete and not restorer.structure_failures
        status = "SUCCESS" if clean else ("PARTIAL" if (ctx.created or ctx.updated) else "FAILED")
        log("INFO", f"RESTORE done: status={status} created={ctx.created} updated={ctx.updated} "
                    f"skipped={ctx.skipped} linked={ctx.refs_linked} unresolved={ctx.refs_unresolved} "
                    f"failed={ctx.failed}")
        return 0 if clean else 2


# ===== CLI =====

def add_target_args(p: argparse.ArgumentParser, label: str) -> None:
    add_env_file_argument(p)
    p.add_argument("--site", default=os.getenv("ATLASSIAN_SITE"), help=f"{label} site, e.g. yourcompany.atlassian.net")
    p.add_argument("--schema-id", dest="schema_id", default=None, help=f"{label} Assets schema ID")
    p.add_argument("--email", default=os.getenv("ATLASSIAN_EMAIL"), help="Atlassian account email")
    p.add_argument("--pat-token", "--api-token", dest="api_token",
                   default=env_token(),
                   help="Personal Access Token")
    p.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE, help=f"AQL page size (default {DEFAULT_PAGE_SIZE})")
    p.add_argument("--max-workers", type=int, default=DEFAULT_MAX_WORKERS, help=f"Concurrency (default {DEFAULT_MAX_WORKERS})")
    p.add_argument("--include-type", action="append", default=[], help="Only this object type name (repeatable)")
    p.add_argument("--exclude-type", action="append", default=[], help="Skip this object type name (repeatable)")
    p.add_argument("--dry-run", action="store_true", help="Plan only; make no changes")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARN", "ERROR"])
    p.add_argument("--trace-http", action="store_true", help="Log every HTTP request/response")


def main() -> int:
    # must happen before the parser is built: the argument defaults read os.getenv()
    try:
        load_env_file(env_file_from_argv(sys.argv[1:]), log=log,
                      start_dir=Path(__file__).resolve().parent)
    except (RuntimeError, OSError) as ex:
        log("ERROR", str(ex))
        return 1

    ap = argparse.ArgumentParser(
        description="Backup and restore JSM Assets object data (Cloud), into the same or a different schema.",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    b = sub.add_parser("backup", help="Export all objects of a schema to a portable JSON/JSONL file")
    add_target_args(b, "Source")
    b.add_argument("--out", required=True, help="Output file (.json or .jsonl)")
    b.add_argument("--format", choices=["auto", "json", "jsonl"], default="auto",
                   help="auto picks jsonl for .jsonl/.ndjson, json otherwise")
    b.add_argument("--aql", default=None, help="Extra AQL predicate ANDed onto each object type query")

    r = sub.add_parser("restore", help="Import a backup file into a schema (same or different)")
    add_target_args(r, "Target")
    r.add_argument("--in", dest="input", required=True, help="Backup file produced by the backup command")
    r.add_argument("--match-by", default="label",
                   help="How to match existing target objects: key | label | attribute:<Name> (default label; "
                        "use key only when restoring into the same schema)")
    r.add_argument("--on-existing", choices=["update", "skip", "create"], default="update",
                   help="What to do when a matching object already exists (default update)")
    r.add_argument("--ignore-case", action="store_true", help="Match object type and attribute names case-insensitively")
    r.add_argument("--map-file", default=None,
                   help='JSON renames: {"objectTypes":{"Old":"New"},"attributes":{"Type":{"Old":"New"}}}')
    r.add_argument("--create-missing-types", action="store_true",
                   help="Create object types and attributes that the backup needs but the target lacks, "
                        "including reference attributes. Lets you restore into a completely empty schema.")
    r.add_argument("--skip-missing-types", action="store_true",
                   help="Continue when backup object types are absent from the target schema")
    r.add_argument("--no-clear", action="store_true",
                   help="On update, leave target attributes that are absent from the backup untouched")
    r.add_argument("--resolve-users-by-email", action="store_true",
                   help="Re-resolve user attributes against the target site by email address")
    r.add_argument("--date-source", choices=["value", "display"], default="value",
                   help="Which backed-up representation to send for Date/DateTime attributes (default value)")
    r.add_argument("--delete-extra", action="store_true",
                   help="DANGEROUS: delete target objects that are not present in the backup")
    r.add_argument("--yes", action="store_true", help="Skip the --delete-extra confirmation prompt")
    r.add_argument("--allow-match-collisions", action="store_true",
                   help="Proceed even when backed-up objects share a --match-by value and would "
                        "collapse into one target object (default: refuse before writing anything)")
    r.add_argument("--allow-unresolved-references", action="store_true",
                   help="Exit 0 even when some object references could not be resolved in the target "
                        "(default: an incomplete restore exits 2)")
    r.add_argument("--fail-fast", action="store_true", help="Abort on the first write error (default: continue)")
    r.add_argument("--report", default=None, help="Write a JSON restore report to this path")

    args = ap.parse_args()
    set_log_level(args.log_level)

    if args.command == "restore" and args.match_by not in ("key", "label") and not args.match_by.startswith("attribute:"):
        ap.error("--match-by must be 'key', 'label' or 'attribute:<Name>'")

    try:
        if args.command == "backup":
            return anyio.run(cmd_backup, args)
        return anyio.run(cmd_restore, args)
    except KeyboardInterrupt:
        log("ERROR", "Interrupted by user")
        return 130
    except EOFError:
        log("ERROR", "No credentials supplied and no interactive terminal to prompt on. "
                     "Pass --site/--email/--api-token, export ATLASSIAN_*, or fill in a .env file.")
        return 1
    except (AssetsApiError, RuntimeError) as ex:
        log("ERROR", str(ex))
        return 1


if __name__ == "__main__":
    sys.exit(main())


"""
Example usage:

# 1. Back up every object in schema 27
python backup_restore_assets_data.py backup \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --email "you@company.com" \
  --api-token "ATLTOKEN..." \
  --out ./backups/schema27.json

# 2. Preview a restore into a DIFFERENT schema on another site
python backup_restore_assets_data.py restore \
  --site "othercompany.atlassian.net" \
  --schema-id 42 \
  --email "you@company.com" \
  --api-token "ATLTOKEN..." \
  --in ./backups/schema27.json \
  --match-by label \
  --ignore-case \
  --dry-run

# 3. Roll a schema back onto itself (same schema; objectKey is stable there)
python backup_restore_assets_data.py restore \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --in ./backups/schema27.json \
  --match-by key \
  --report ./restore-report.json
"""
