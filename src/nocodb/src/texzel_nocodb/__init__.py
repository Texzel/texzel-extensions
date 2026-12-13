"""NocoDB: adds, finds and updates rows in the owner's own NocoDB server, and shows what each table holds.

Tables and rows use the v3 API (`/api/v3/meta/...` and `/api/v3/data/...`). The list of bases uses the v2 route, because the v3 route needs a workspace id that a self-hosted server does not give out.
NocoDB drops a column name that the table does not have, with no word. So every name is checked here first, against the table's own columns.
"""

import difflib
import json
import uuid
from urllib.parse import quote

import httpx
from texzel_ext import Extension, Health, NeedsSignIn, Option, RateLimited, Refused, TryAgain

ext = Extension()

TEXT_TYPES = {"SingleLineText", "LongText", "Email", "URL", "PhoneNumber"}
DATE_TYPES = {"Date", "DateTime", "CreatedTime", "LastModifiedTime"}
# NocoDB calculates these, or numbers them, and skips a value that is sent for one.
READ_ONLY = {"Formula", "QrCode", "Barcode", "Rollup", "Lookup", "CreatedTime", "LastModifiedTime", "CreatedBy", "LastModifiedBy", "Button", "ID", "AutoNumber"}
NO_VALUE = {"blank", "notblank", "checked", "notchecked"}
SEARCH_COLUMNS = 15  # keeps the `where` text short
PAGE_SIZE = 100
MAX_PAGES = 5
REMEMBERED = 300


class NoAnswer(TryAgain):
    """The request may have reached NocoDB, so a row may have been saved."""


def base_url(ctx) -> str:
    return ctx.settings["url"].strip().rstrip("/")


def call(ctx, method: str, path: str, *, params: dict | None = None, body=None) -> dict:
    try:
        r = ctx.http.request(method, base_url(ctx) + path, params=params, json=body)
    except httpx.TimeoutException:
        raise NoAnswer("NocoDB did not answer in time.") from None
    except httpx.ConnectError:
        raise TryAgain("NocoDB could not be reached. Check the server address in the settings, and that NocoDB is running.") from None
    except httpx.HTTPError:
        raise NoAnswer("The connection to NocoDB broke.") from None
    if r.status_code == 401:
        raise NeedsSignIn("NocoDB did not accept your API token. Make a new token in NocoDB and sign in again.")
    try:
        got = r.json()
    except ValueError:
        got = None
    said = ""
    if isinstance(got, dict):
        said = str(got.get("message") or got.get("msg") or got.get("error") or "")[:300]
    if r.status_code == 429:
        after = r.headers.get("retry-after", "")
        raise RateLimited(after=int(after) if after.isdigit() else 60)
    if r.status_code >= 500:
        raise NoAnswer(f"NocoDB answered {r.status_code}.")
    if r.status_code == 403:
        raise Refused(f"NocoDB says this token may not do this. {said}".strip())
    if r.status_code >= 300 and not isinstance(got, dict):
        raise Refused(f"NocoDB answered {r.status_code}. Check the server address in the settings.")
    if r.status_code >= 400:
        raise Refused(f"NocoDB refused this ({r.status_code}): {said or 'it gave no reason'}")
    if r.status_code >= 300 or not isinstance(got, dict):
        raise Refused("The answer did not come from NocoDB. Check the server address in the settings.")
    return got


def seg(text: str) -> str:
    return quote(str(text), safe="")


def base_path(ctx) -> str:
    base = (ctx.settings.get("base") or "").strip()
    if not base:
        raise Refused("Choose a base in the settings of the NocoDB extension.")
    return seg(base)


def bases(ctx) -> list[dict]:
    got = call(ctx, "GET", "/api/v2/meta/bases/").get("list")
    return [b for b in got if isinstance(b, dict) and b.get("id") and not b.get("deleted")] if isinstance(got, list) else []


def tables(ctx) -> list[dict]:
    got = call(ctx, "GET", f"/api/v3/meta/bases/{base_path(ctx)}/tables").get("list")
    return [t for t in got if isinstance(t, dict) and t.get("id")] if isinstance(got, list) else []


def schema_of(ctx, wanted: str | None) -> dict:
    """The table that the input names (by title or by id), with its columns."""
    wanted = (wanted or ctx.settings.get("table") or "").strip()
    if not wanted:
        raise Refused("Name a table, or choose a default table in the settings of the NocoDB extension.")
    rows = tables(ctx)
    hit = next((t for t in rows if t["id"] == wanted or t.get("title") == wanted), None)
    if hit is None:
        loose = [t for t in rows if str(t.get("title", "")).lower() == wanted.lower()]
        hit = loose[0] if len(loose) == 1 else None
    if hit is None:
        raise Refused(f"NocoDB has no table named {wanted!r} in this base. Tables: {names([t.get('title', '') for t in rows])}")
    got = call(ctx, "GET", f"/api/v3/meta/bases/{base_path(ctx)}/tables/{seg(hit['id'])}")
    if not isinstance(got.get("fields"), list):
        raise Refused("NocoDB gave no columns for this table.")
    return got


def names(items: list, most: int = 25) -> str:
    shown = ", ".join(str(i) for i in items[:most])
    return shown + (f", and {len(items) - most} more" if len(items) > most else "") or "none"


def column(table: dict, name: str) -> dict:
    """One column by its exact name, or by its name in other letter case when only one column fits."""
    cols = [c for c in table["fields"] if isinstance(c, dict) and c.get("title")]
    hit = next((c for c in cols if c["title"] == name), None)
    if hit is None:
        loose = [c for c in cols if c["title"].lower() == name.lower()]
        hit = loose[0] if len(loose) == 1 else None
    if hit is None:
        close = difflib.get_close_matches(name, [c["title"] for c in cols], n=1)
        raise Refused(f"Table {table.get('title')!r} has no column named {name!r}." + (f" Did you mean {close[0]!r}?" if close else "") + f" Columns: {names([c['title'] for c in cols])}")
    return hit


def writable(table: dict, fields: dict) -> dict:
    """The values with each key changed to the exact column name. Anything that NocoDB would drop is refused here."""
    out = {}
    for key, value in fields.items():
        col = column(table, key)
        if col.get("type") in READ_ONLY:
            raise Refused(f"The column {col['title']!r} is of type {col['type']}. NocoDB fills it in, so it cannot be written.")
        if col["title"] in out:
            raise Refused(f"Two names in the values point to the column {col['title']!r}. Give each column once.")
        out[col["title"]] = value
    return out


def token(text: str) -> str:
    """One name or value for NocoDB's `where` language, always inside quote marks.

    The language splits on ( ) , and both kinds of quote mark. Its lexer lets a backslash hide a quote mark, and its parser never removes a backslash,
    so no escape can be trusted. A quote mark that the text lacks is used to wrap it. Text with both kinds, or with a backslash, is refused.
    """
    if "\\" in text or ("'" in text and '"' in text):
        raise Refused("A filter cannot hold a backslash, or text with both a single and a double quote mark. Take those out.")
    return f"'{text}'" if '"' in text else f'"{text}"'


def clause(col: dict, op: str, value: str | None) -> str:
    if op in NO_VALUE:
        if value:
            raise Refused(f"The filter {op} takes no value.")
        return f"({token(col['title'])},{op})"
    if value is None:
        raise Refused(f"The filter {op} on {col['title']!r} needs a value.")
    if col.get("type") in DATE_TYPES:
        if op in ("like", "nlike"):
            raise Refused(f"The column {col['title']!r} is a date. Use eq, neq, gt, ge, lt or le with a day such as 2026-12-01.")
        return f"({token(col['title'])},{op},exactDate,{token(value)})"
    return f"({token(col['title'])},{op},{token(value)})"


def where_of(table: dict, inputs: dict) -> str | None:
    parts = []
    if inputs.get("text"):
        cols = [c for c in table["fields"] if c.get("type") in TEXT_TYPES][:SEARCH_COLUMNS]
        if not cols:
            raise Refused("This table has no text column to search. Use filters instead.")
        any_text = "~or".join(clause(c, "like", inputs["text"]) for c in cols)
        parts.append(f"({any_text})" if len(cols) > 1 else any_text)
    parts += [clause(column(table, f["column"]), f["op"], f.get("value")) for f in inputs.get("filters") or []]
    return "~and".join(parts) or None


def cut(fields: dict) -> dict:
    return {k: (v[:1000] + "..." if isinstance(v, str) and len(v) > 1000 else v) for k, v in (fields or {}).items()}


def record(got: dict) -> dict:
    rec = next(iter(got.get("records") or []), None)
    if not isinstance(rec, dict) or rec.get("id") is None:
        raise Refused("NocoDB did not say which row it used. Look in the table before you try again.")
    return rec


def warnings(got: dict) -> list[str]:
    return [str(w)[:300] for w in (got.get("warnings") or [])[:5]]


def data_path(ctx, table: dict) -> str:
    return f"/api/v3/data/{base_path(ctx)}/{seg(table['id'])}/records"


@ext.test
def test(ctx) -> Health:
    rows = bases(ctx)
    chosen = (ctx.settings.get("base") or "").strip()
    if chosen and chosen not in {b["id"] for b in rows}:
        return Health.misconfigured("NocoDB answered, but this token cannot see the base that you chose. Choose a base again.")
    return Health.ok(f"NocoDB answered. This token can see {len(rows)} base(s).")


@ext.options("base")
def base_menu(ctx) -> list[Option]:
    return [Option(value=str(b["id"]), label=str(b.get("title") or b["id"])) for b in bases(ctx)]


@ext.options("table")
def table_menu(ctx) -> list[Option]:
    if not (ctx.settings.get("base") or "").strip():
        return []
    return [Option(value=str(t["id"]), label=str(t.get("title") or t["id"])) for t in tables(ctx)]


@ext.action("list_tables")
def list_tables(ctx, inputs: dict) -> dict:
    return {"tables": [{"id": str(t["id"]), "title": str(t.get("title") or ""), "description": str(t.get("description") or "")} for t in tables(ctx)]}


@ext.action("describe_table")
def describe_table(ctx, inputs: dict) -> dict:
    table = schema_of(ctx, inputs.get("table"))
    cols = []
    for c in table["fields"]:
        if not isinstance(c, dict) or not c.get("title"):
            continue
        item = {"name": str(c["title"]), "type": str(c.get("type") or ""), "writable": c.get("type") not in READ_ONLY}
        choices = [str(x["title"]) for x in (c.get("options") or {}).get("choices") or [] if isinstance(x, dict) and x.get("title")]
        cols.append(item | ({"choices": choices} if choices else {}))
    main = next((c["title"] for c in table["fields"] if isinstance(c, dict) and c.get("id") == table.get("display_field_id")), "")
    return {"id": str(table["id"]), "title": str(table.get("title") or ""), "main_column": str(main), "columns": cols}


@ext.action("find_rows")
def find_rows(ctx, inputs: dict) -> dict:
    table = schema_of(ctx, inputs.get("table"))
    limit = inputs.get("limit", 20)
    params = {"pageSize": min(limit, PAGE_SIZE)}
    if where := where_of(table, inputs):
        params["where"] = where
    if inputs.get("sort"):
        params["sort"] = json.dumps([{"field": column(table, s["column"])["title"], "direction": s.get("direction", "asc")} for s in inputs["sort"]])
    rows, more = [], False
    for page in range(1, MAX_PAGES + 1):  # NocoDB sends a `next` link. It is not followed, because its host is the server's own idea of its address.
        got = call(ctx, "GET", data_path(ctx, table), params=params | {"page": page})
        rows += [r for r in got.get("records") or [] if isinstance(r, dict) and r.get("id") is not None]
        more = bool(got.get("next"))
        if len(rows) >= limit or not more:
            break
    more = more or len(rows) > limit
    return {"table": str(table.get("title") or ""), "rows": [{"id": str(r["id"]), "fields": cut(r.get("fields"))} for r in rows[:limit]], "more": more}


@ext.action("add_row")
def add_row(ctx, inputs: dict) -> dict:
    table = schema_of(ctx, inputs.get("table"))
    title = str(table.get("title") or "")
    fields = writable(table, inputs["fields"])
    key = ctx.idempotency_key or uuid.uuid4().hex
    marker = f"texzel-{uuid.uuid5(uuid.NAMESPACE_URL, 'texzel:' + key)}"
    remembered = ctx.state.get("added", {})
    again = "This row was already added. Nothing new was added."
    if marker in remembered:
        return {"id": str(remembered[marker]), "saved": False, "table": title, "message": again}
    if inputs.get("marker_column"):
        col = column(table, inputs["marker_column"])
        if col.get("type") != "SingleLineText":
            raise Refused(f"The marker column {col['title']!r} must be of type SingleLineText.")
        if col["title"] in fields:
            raise Refused(f"The column {col['title']!r} is the marker column. Do not give a value for it.")
        found = call(ctx, "GET", data_path(ctx, table), params={"where": clause(col, "eq", marker), "pageSize": 1}).get("records") or []
        if found and isinstance(found[0], dict) and found[0].get("id") is not None:
            return {"id": str(found[0]["id"]), "saved": False, "table": title, "message": again}
        fields[col["title"]] = marker
    try:
        got = call(ctx, "POST", data_path(ctx, table), body={"fields": fields})
    except NoAnswer as e:
        if inputs.get("marker_column"):
            raise  # the next try looks for the marker first
        raise Refused(f"{e} The row may have been saved. Look in the table before you add it again.") from None
    made = record(got)
    ctx.state.set("added", dict(list((remembered | {marker: made["id"]}).items())[-REMEMBERED:]))
    return {"id": str(made["id"]), "saved": True, "table": title, "message": f"Added a row to {title} (id {made['id']}).", "warnings": warnings(got)}


@ext.action("update_row")
def update_row(ctx, inputs: dict) -> dict:
    table = schema_of(ctx, inputs.get("table"))
    title = str(table.get("title") or "")
    fields = writable(table, inputs["fields"])
    got = call(ctx, "PATCH", data_path(ctx, table), body={"id": inputs["id"], "fields": fields})
    after = next(iter(got.get("records") or []), {})  # NocoDB leaves a row out of this answer when the token may not read it
    return {"id": inputs["id"], "table": title, "message": f"Updated row {inputs['id']} in {title}: {', '.join(fields)}.",
            "fields": cut(after.get("fields") if isinstance(after, dict) else {}), "warnings": warnings(got)}
