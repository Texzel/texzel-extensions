"""The NocoDB extension against a small stand-in for NocoDB. Its answers have the shape that the NocoDB v3 and v2 API files give.

The stand-in does what NocoDB does with a bad column name: it drops it and says nothing. It also reads `where` with the same lexer rules as NocoDB's own source.
"""

import json
import re
from pathlib import Path

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness

from texzel_nocodb import ext, token

ROOT = Path(__file__).resolve().parent.parent
URL = "https://data.example.test"

# The lexer of NocoDB's `where` language (query-filter-lexer.ts and common-token.ts), in the order that it tries each token.
OPERATORS = ("eq|neq|not|like|nlike|empty|notempty|null|notnull|checked|notchecked|blank|notblank|allof|anyof|nallof|nanyof|gt|lt|gte|lte|ge|le|in|isnot|is|isWithin|btw|nbtw"
             "|isblank|is_blank|isnotblank|is_not_blank|is_notblank|gb_eq|gb_null")
LEXER = [("ws", r"[ \t\n\r]+"), ("op", rf"\b({OPERATORS})\b"), ("not", r"~not"), ("(", r"\("), (")", r"\)"), (",", ","),
         ("empty", r"''|\"\"|``"), ("quoted", r"'(?:\\'|[^'])+'"), ("quoted", r'"(?:\\"|[^"])+"'), ("id", r"[^()'\",]+")]


def lex(text: str) -> list[tuple[str, str]]:
    out, at = [], 0
    while at < len(text):
        for kind, pattern in LEXER:
            m = re.compile(pattern).match(text, at)
            if not m:
                continue
            if kind == "op" and (longer := re.compile(r"[^()'\",]+").match(text, at)) and longer.end() > m.end():
                kind, m = "id", longer
            if kind != "ws":
                out.append((kind, m.group(0)))
            at = m.end()
            break
        else:
            raise ValueError(f"cannot read {text[at:at + 10]!r}")
    return out


def parse(text: str):
    """The tree of a `where` text: ('call', column, op, args) and ('group', [first, (logic, node), ...])."""
    toks, pos = lex(text), [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else ("end", "")

    def take(kind=None):
        t = peek()
        if kind and t[0] != kind:
            raise ValueError(f"expected {kind}, got {t}")
        pos[0] += 1
        return t

    def var():
        kind, image = take()
        if kind in ("id", "op", "not"):
            return image
        if kind == "quoted":
            return image[1:-1]
        raise ValueError(f"bad name {image!r}")

    def paren():
        take("(")
        node = multi() if peek()[0] in ("(", "not") else call()
        take(")")
        return node

    def call():
        column = var()
        take(",")
        op = take("op")[1]
        args = []
        if peek()[0] == ",":
            take(",")
            while peek()[0] not in (")", "end"):
                args.append(var())
                if peek()[0] == ",":
                    take(",")
        return ("call", column, op, args)

    def multi():
        first = [paren()] if peek()[0] == "(" else [("not", (take("not"), paren())[1])]
        while peek()[0] == "id":
            first.append((take("id")[1], paren()))
        return ("group", first)

    tree = multi()
    if peek()[0] != "end":
        raise ValueError("text after the end")
    return tree


def leaves(node) -> list[tuple]:
    """Each ('call', column, op, args) in a tree, in order."""
    if node[0] == "call":
        return [node]
    if node[0] == "not":
        return leaves(node[1])
    return [leaf for item in node[1] for leaf in leaves(item[1] if item[0].startswith("~") else item)]


def holds(node, row: dict) -> bool:
    kind = node[0]
    if kind == "group":
        head, *rest = node[1]
        result = holds(head, row)
        for logic, nxt in rest:
            result = (result and holds(nxt, row)) if logic == "~and" else (result or holds(nxt, row))
        return result
    if kind == "not":
        return not holds(node[1], row)
    _, column, op, args = node
    cell = row.get(column)
    if op in ("blank", "notblank"):
        return (cell in (None, "")) == (op == "blank")
    if op in ("checked", "notchecked"):
        return bool(cell) == (op == "checked")
    want = args[-1] if args else ""
    cell = "" if cell is None else str(cell)
    if op == "like":
        return want.lower() in cell.lower()
    if op == "nlike":
        return want.lower() not in cell.lower()
    return {"eq": cell == want, "neq": cell != want, "gt": cell > want, "ge": cell >= want, "lt": cell < want, "le": cell <= want}[op]


def field(title, type_, id_=None, **more):
    return {"id": id_ or "c_" + title.lower(), "title": title, "type": type_} | more


LEADS = {"id": "m_leads", "title": "Leads", "base_id": "p_crm", "display_field_id": "c_name", "fields": [
    field("Id", "ID"), field("Name", "SingleLineText"), field("Email", "Email"),
    field("Status", "SingleSelect", options={"choices": [{"id": "s1", "title": "New"}, {"id": "s2", "title": "Won"}]}),
    field("Notes", "LongText"), field("Due", "Date"), field("Done", "Checkbox"), field("Total", "Formula"), field("Key", "SingleLineText"), field("Size", "Number")]}
NOTES = {"id": "m_notes", "title": "Notes", "base_id": "p_crm", "display_field_id": "c_text", "fields": [field("Text", "SingleLineText", "c_text")]}
SIZES = {"id": "m_sizes", "title": "Sizes", "base_id": "p_crm", "display_field_id": "c_n", "fields": [field("N", "Number", "c_n")]}
SCHEMAS = {s["id"]: s for s in (LEADS, NOTES, SIZES)}
BASES = [{"id": "p_crm", "title": "CRM"}, {"id": "p_old", "title": "Old", "deleted": True}]


class FakeNocoDB:
    def __init__(self, prefix: str = ""):
        self.calls, self.prefix, self.answer, self.fail = [], prefix, None, None  # the harness writes each request to `calls`
        self.rows: dict[str, list[dict]] = {"m_leads": [], "m_notes": [], "m_sizes": []}
        self.writes, self.reads, self.next_id = [], [], 1
        self.page_cap = 1000
        self.forget_rows = False  # a write that NocoDB did not report back

    def add(self, **fields) -> int:
        row = {"id": self.next_id, "fields": fields}
        self.rows["m_leads"].append(row)
        self.next_id += 1
        return row["id"]

    def match(self, request: httpx.Request) -> httpx.Response:
        if self.fail is not None:
            raise self.fail
        if self.answer is not None:
            return self.answer
        path = request.url.path
        assert path.startswith(self.prefix + "/api/"), path
        path = path.removeprefix(self.prefix)
        assert request.headers["xc-token"] == "tok-123"
        q = dict(request.url.params)
        if path == "/api/v2/meta/bases/":
            return httpx.Response(200, json={"list": BASES, "pageInfo": {"totalRows": 2}})
        m = re.fullmatch(r"/api/v3/meta/bases/(\w+)/tables", path)
        if m:
            return httpx.Response(200, json={"list": [{"id": s["id"], "title": s["title"], "base_id": m[1]} for s in SCHEMAS.values()]})
        m = re.fullmatch(r"/api/v3/meta/bases/(\w+)/tables/(\w+)", path)
        if m:
            return httpx.Response(200, json=SCHEMAS[m[2]])
        m = re.fullmatch(r"/api/v3/data/(\w+)/(\w+)/records", path)
        assert m, path
        rows = self.rows[m[2]]
        if request.method == "GET":
            self.reads.append(q)
            hits = [r for r in rows if "where" not in q or holds(parse(q["where"]), r["fields"])]
            for s in reversed(json.loads(q.get("sort", "[]"))):
                hits.sort(key=lambda r: str(r["fields"].get(s["field"], "")), reverse=s["direction"] == "desc")
            size, page = min(int(q.get("pageSize", 25)), self.page_cap), int(q.get("page", 1))
            chunk = hits[(page - 1) * size:page * size]
            nxt = "https://elsewhere.example.test/next" if page * size < len(hits) else None
            return httpx.Response(200, json={"records": chunk, "next": nxt, "prev": None})
        body = json.loads(request.content)
        self.writes.append((request.method, body))
        titles = {c["title"]: c for c in SCHEMAS[m[2]]["fields"]}
        if request.method == "POST":
            kept = {k: v for k, v in body["fields"].items() if k in titles}  # an unknown name is dropped without a word, as in NocoDB
            row = {"id": self.next_id, "fields": kept}
            self.next_id += 1
            rows.append(row)
            return httpx.Response(200, json={"records": [] if self.forget_rows else [row]})
        row = next((r for r in rows if str(r["id"]) == str(body["id"])), None)
        if row is None:
            return httpx.Response(404, json={"error": "ERR_RECORD_NOT_FOUND", "message": f"Record '{body['id']}' not found"})
        row["fields"] |= {k: v for k, v in body["fields"].items() if k in titles}  # a merge: other columns stay
        return httpx.Response(200, json={"records": [row]})


@pytest.fixture
def nc():
    return FakeNocoDB()


def harness(nc, **settings) -> Harness:
    h = Harness(ext, root=ROOT, settings={"url": URL, "base": "p_crm", "table": "m_leads", **settings}, secrets={"auth": "tok-123"})
    h.http = nc
    return h


def once(h, action: str, inputs: dict, key: str):
    """One try of a step with a fixed key. The state that the handler saved stays for the next try, as in Texzel."""
    ctx = h._ctx(key)
    out = ext.action_handlers[action](ctx, inputs)
    h._commit(ctx, True)
    return out


ALICE = {"fields": {"Name": "Alice", "Status": "New"}}


def test_add_row_sends_the_values_to_the_chosen_table(nc):
    h = harness(nc)
    out = h.action("add_row", ALICE)
    assert out == {"id": "1", "saved": True, "table": "Leads", "message": "Added a row to Leads (id 1).", "warnings": []}
    assert nc.writes == [("POST", {"fields": {"Name": "Alice", "Status": "New"}})]
    assert h.http.calls[0].headers["xc-token"] == "tok-123"  # the harness acts as the proxy
    assert h.logs == []


def test_a_table_by_name_wins_over_the_default_and_letter_case_does_not_matter(nc):
    harness(nc).action("add_row", {"table": "notes", "fields": {"text": "Call Priya"}})
    assert nc.rows["m_notes"][0]["fields"] == {"Text": "Call Priya"}


def test_a_wrong_column_name_is_refused_and_nothing_is_written(nc):
    with pytest.raises(Refused) as e:
        harness(nc).action("add_row", {"fields": {"Name": "Alice", "Statuss": "New"}})
    assert "'Statuss'" in str(e.value) and "Did you mean 'Status'" in str(e.value) and "Columns: Id, Name" in str(e.value)
    assert nc.writes == []


def test_the_fake_really_drops_a_wrong_name_so_the_check_matters(nc):
    nc.add(Name="x")
    harness(nc).action("update_row", {"id": "1", "fields": {"Status": "Won"}})
    assert nc.writes[0][1]["fields"] == {"Status": "Won"}
    assert FakeNocoDB().match(httpx.Request("POST", URL + "/api/v3/data/p_crm/m_leads/records", headers={"xc-token": "tok-123"}, json={"fields": {"Nope": 1}})).json()["records"][0]["fields"] == {}


@pytest.mark.parametrize("name, why", [("Total", "Formula"), ("Id", "ID")])
def test_a_column_that_nocodb_fills_in_is_refused(nc, name, why):
    with pytest.raises(Refused, match=why):
        harness(nc).action("add_row", {"fields": {name: 1}})
    assert nc.writes == []


def test_two_names_for_one_column_are_refused(nc):
    with pytest.raises(Refused, match="Two names"):
        harness(nc).action("add_row", {"fields": {"Name": "A", "name": "B"}})


def test_a_second_try_of_the_same_step_adds_no_second_row(nc):
    h = harness(nc)
    first, second = (once(h, "add_row", ALICE, "run-1/step-1") for _ in range(2))
    assert (first["saved"], second["saved"], first["id"] == second["id"]) == (True, False, True) and len(nc.rows["m_leads"]) == 1
    assert once(h, "add_row", ALICE, "run-1/step-2")["saved"] is True and len(nc.rows["m_leads"]) == 2


def test_the_marker_column_finds_the_row_even_when_texzel_lost_the_answer(nc):
    inputs = ALICE | {"marker_column": "Key"}
    first = once(harness(nc), "add_row", inputs, "run-1/step-1")
    stored = nc.rows["m_leads"][0]["fields"]
    assert stored["Key"].startswith("texzel-") and first["saved"] is True
    second = once(harness(nc), "add_row", inputs, "run-1/step-1")  # a new process with no saved state
    assert second == {"id": first["id"], "saved": False, "table": "Leads", "message": "This row was already added. Nothing new was added."}
    assert len(nc.rows["m_leads"]) == 1 and len(nc.writes) == 1


@pytest.mark.parametrize("lost", [httpx.ReadTimeout("slow"), 502])
def test_a_row_that_may_be_saved_is_tried_again_only_with_a_marker(nc, monkeypatch, lost):
    real = nc.match

    def saves_but_the_answer_is_lost(request):
        answer = real(request)
        if request.method != "POST":
            return answer
        if isinstance(lost, int):
            return httpx.Response(lost)
        raise lost

    monkeypatch.setattr(nc, "match", saves_but_the_answer_is_lost)
    with pytest.raises(Refused, match="may have been saved"):
        harness(nc).action("add_row", ALICE)
    marked = ALICE | {"marker_column": "Key"}
    with pytest.raises(TryAgain):
        once(harness(nc), "add_row", marked, "run-1/step-2")
    before = len(nc.rows["m_leads"])
    assert once(harness(nc), "add_row", marked, "run-1/step-2")["saved"] is False
    assert len(nc.rows["m_leads"]) == before


def test_the_marker_column_must_be_a_single_line_text_that_the_values_leave_free(nc):
    with pytest.raises(Refused, match="SingleLineText"):
        harness(nc).action("add_row", ALICE | {"marker_column": "Size"})
    with pytest.raises(Refused, match="marker column"):
        harness(nc).action("add_row", {"fields": {"Key": "mine"}, "marker_column": "Key"})
    with pytest.raises(Refused, match="no column named 'Nope'"):
        harness(nc).action("add_row", ALICE | {"marker_column": "Nope"})
    assert nc.writes == []


def test_update_row_changes_only_the_named_columns(nc):
    row = nc.add(Name="Alice", Email="alice@example.test", Status="New", Notes="Call back")
    out = harness(nc).action("update_row", {"id": str(row), "fields": {"status": "Won"}})
    assert nc.writes == [("PATCH", {"id": "1", "fields": {"Status": "Won"}})]
    assert nc.rows["m_leads"][0]["fields"] == {"Name": "Alice", "Email": "alice@example.test", "Status": "Won", "Notes": "Call back"}
    assert out["message"] == "Updated row 1 in Leads: Status." and out["fields"]["Notes"] == "Call back"


def test_update_row_refuses_a_wrong_column_and_a_missing_row(nc):
    nc.add(Name="Alice")
    with pytest.raises(Refused, match="no column named 'Stat'"):
        harness(nc).action("update_row", {"id": "1", "fields": {"Stat": "Won"}})
    assert nc.writes == []
    with pytest.raises(Refused, match="Record '9' not found"):
        harness(nc).action("update_row", {"id": "9", "fields": {"Status": "Won"}})


def test_a_long_text_is_cut_in_the_answer(nc):
    nc.add(Name="Alice", Notes="x" * 5000)
    out = harness(nc).action("find_rows", {})
    assert len(out["rows"][0]["fields"]["Notes"]) == 1003


def test_find_rows_with_text_looks_in_every_text_column(nc):
    nc.add(Name="Alice Smith", Email="a@example.test", Status="New")
    nc.add(Name="Priya", Email="priya@example.test", Status="New")
    out = harness(nc).action("find_rows", {"text": "alice"})
    assert [r["id"] for r in out["rows"]] == ["1"] and out["more"] is False and out["table"] == "Leads"
    assert [c[1] for c in leaves(parse(nc.reads[0]["where"]))] == ["Name", "Email", "Notes", "Key"]  # the text columns, not Status or Size


def test_find_rows_with_filters_and_sort(nc):
    nc.add(Name="Bob", Status="New", Size="3")
    nc.add(Name="Alice", Status="New", Size="5")
    nc.add(Name="Cy", Status="Won", Size="9")
    out = harness(nc).action("find_rows", {"filters": [{"column": "status", "op": "eq", "value": "New"}, {"column": "Name", "op": "notblank"}],
                                           "sort": [{"column": "name", "direction": "asc"}]})
    assert [r["fields"]["Name"] for r in out["rows"]] == ["Alice", "Bob"]
    assert nc.reads[0]["sort"] == '[{"field": "Name", "direction": "asc"}]'
    assert parse(nc.reads[0]["where"]) == ("group", [("call", "Status", "eq", ["New"]), ("~and", ("call", "Name", "notblank", []))])


def test_text_and_filters_together(nc):
    nc.add(Name="Alice", Status="New")
    nc.add(Name="Alicia", Status="Won")
    out = harness(nc).action("find_rows", {"text": "ali", "filters": [{"column": "Status", "op": "eq", "value": "Won"}]})
    assert [r["fields"]["Name"] for r in out["rows"]] == ["Alicia"]


def test_a_date_filter_names_the_day(nc):
    nc.add(Name="A", Due="2026-12-01")
    harness(nc).action("find_rows", {"filters": [{"column": "Due", "op": "ge", "value": "2026-12-01"}]})
    assert parse(nc.reads[0]["where"]) == ("group", [("call", "Due", "ge", ["exactDate", "2026-12-01"])])
    with pytest.raises(Refused, match="is a date"):
        harness(nc).action("find_rows", {"filters": [{"column": "Due", "op": "like", "value": "2026"}]})


def test_a_filter_with_a_wrong_column_or_a_wrong_value_shape_is_refused_before_any_search(nc):
    with pytest.raises(Refused, match="no column named 'Nme'"):
        harness(nc).action("find_rows", {"filters": [{"column": "Nme", "op": "eq", "value": "x"}]})
    with pytest.raises(Refused, match="needs a value"):
        harness(nc).action("find_rows", {"filters": [{"column": "Name", "op": "eq"}]})
    with pytest.raises(Refused, match="takes no value"):
        harness(nc).action("find_rows", {"filters": [{"column": "Done", "op": "checked", "value": "yes"}]})
    with pytest.raises(Refused, match="no text column"):
        harness(nc).action("find_rows", {"table": "Sizes", "text": "x"})
    assert nc.reads == []


HOSTILE = ['x") ~or (Name,like,"y', "x'), (Status,eq,'Won", "a,b", "(", ")", "'", '"', "eq", "~and", "~not", "a)~or(Name,like,b", "  padded  ", "a b c", "%", "back`tick", "é中"]


@pytest.mark.parametrize("value", HOSTILE)
def test_a_value_cannot_break_out_of_the_where_text(nc, value):
    nc.add(Name="Alice", Status="Won")
    harness(nc).action("find_rows", {"filters": [{"column": "Name", "op": "eq", "value": value}, {"column": "Status", "op": "eq", "value": "Won"}]})
    # the same two clauses, and the value arrives whole: no extra clause, no changed column or operator
    assert parse(nc.reads[0]["where"]) == ("group", [("call", "Name", "eq", [value]), ("~and", ("call", "Status", "eq", ["Won"]))])


@pytest.mark.parametrize("value", HOSTILE)
def test_the_search_text_cannot_break_out_either(nc, value):
    harness(nc).action("find_rows", {"text": value})
    assert [leaf[2:] for leaf in leaves(parse(nc.reads[0]["where"]))] == [("like", [value])] * 4


@pytest.mark.parametrize("value", ["a\\", "x\\\" ) ~or (Name,like,\"y", "both ' and \""])
def test_text_that_cannot_be_held_safely_is_refused_before_any_call(nc, value):
    with pytest.raises(Refused, match="backslash"):
        harness(nc).action("find_rows", {"filters": [{"column": "Name", "op": "eq", "value": value}]})
    with pytest.raises(Refused, match="backslash"):
        harness(nc).action("find_rows", {"text": value})
    assert nc.reads == []


def test_why_a_backslash_is_refused_the_lexer_lets_it_hide_the_closing_quote():
    assert lex('(A,eq,"x")~and(B,eq,"y")')[5][1] == '"x"'
    with pytest.raises(ValueError):  # the quote after the backslash does not close the value, so the token runs on into the next clause
        lex('(A,eq,"x\\")~and(B,eq,"y")')
    assert lex('(A,eq,"x\\")~and(B,eq,"y")~and(C,eq,"')[5][1] == '"x\\")~and(B,eq,"'  # and with one more quote it reads as a different filter


def test_the_quote_chosen_is_one_that_the_text_lacks():
    assert (token("plain"), token("it's"), token('say "hi"'), token("a,b")) == ('"plain"', '"it\'s"', "'say \"hi\"'", '"a,b"')


def test_find_rows_follows_the_pages_and_never_goes_to_the_next_link(nc):
    for i in range(130):
        nc.add(Name=f"n{i:03}")
    out = harness(nc).action("find_rows", {"limit": 120})
    assert len(out["rows"]) == 120 and out["more"] is True
    assert [r["page"] for r in nc.reads] == ["1", "2"] and {r["pageSize"] for r in nc.reads} == {"100"}
    assert {c.url.split("/")[2] for c in nc.calls if "/records" in c.url} == {"data.example.test"}


def test_find_rows_stops_at_the_last_page_and_at_the_page_limit(nc):
    for i in range(3):
        nc.add(Name=f"n{i}")
    assert harness(nc).action("find_rows", {"limit": 10}) == {"table": "Leads", "rows": [{"id": str(i), "fields": {"Name": f"n{i - 1}"}} for i in (1, 2, 3)], "more": False}
    nc.reads.clear()
    nc.page_cap = 1
    for i in range(20):
        nc.add(Name=f"m{i}")
    out = harness(nc).action("find_rows", {"limit": 200})
    assert len(nc.reads) == 5 and len(out["rows"]) == 5 and out["more"] is True


def test_the_limit_defaults_to_twenty(nc):
    for i in range(25):
        nc.add(Name=f"n{i}")
    out = harness(nc).action("find_rows", {})
    assert len(out["rows"]) == 20 and out["more"] is True


def test_list_tables_and_describe_table(nc):
    h = harness(nc)
    assert h.action("list_tables", {})["tables"][0] == {"id": "m_leads", "title": "Leads", "description": ""}
    out = h.action("describe_table", {})
    assert (out["id"], out["title"], out["main_column"]) == ("m_leads", "Leads", "Name")
    by = {c["name"]: c for c in out["columns"]}
    assert by["Status"] == {"name": "Status", "type": "SingleSelect", "writable": True, "choices": ["New", "Won"]}
    assert by["Total"]["writable"] is False and by["Id"]["writable"] is False and by["Name"]["writable"] is True
    assert h.action("describe_table", {"table": "Notes"})["columns"] == [{"name": "Text", "type": "SingleLineText", "writable": True}]


def test_an_unknown_table_lists_the_tables(nc):
    with pytest.raises(Refused, match=r"no table named 'Nope'.*Leads, Notes"):
        harness(nc).action("describe_table", {"table": "Nope"})


def test_no_base_and_no_table_say_what_to_choose(nc):
    with pytest.raises(Refused, match="Choose a base"):
        harness(nc, base="").action("list_tables", {})
    with pytest.raises(Refused, match="Name a table"):
        harness(nc, table="").action("describe_table", {})
    assert nc.calls == []


def test_the_menus(nc):
    h = harness(nc)
    assert [(o.value, o.label) for o in h.options("base")] == [("p_crm", "CRM")]  # a deleted base is left out
    assert [(o.value, o.label) for o in h.options("table")] == [("m_leads", "Leads"), ("m_notes", "Notes"), ("m_sizes", "Sizes")]
    assert harness(nc, base="").options("table") == []


def test_the_address_may_end_with_a_slash_and_hold_a_path(nc):
    nc.prefix = "/tools/nocodb"
    h = harness(nc, url=URL + "/tools/nocodb/")
    h.action("add_row", ALICE)
    h.action("find_rows", {})
    assert all(c.url.startswith(URL + "/tools/nocodb/api/") for c in nc.calls) and len(nc.calls) >= 6


def test_the_test_button(nc):
    h = harness(nc)
    out = h.test()
    assert out.state == "ok" and "1 base" in out.detail
    assert harness(nc, base="p_old").test().state == "misconfigured"
    nc.answer = httpx.Response(401, json={"msg": "Unauthorized"})
    assert h.test().state == "needs_auth"


@pytest.mark.parametrize("answer, error", [
    (httpx.Response(401, json={"msg": "Unauthorized"}), NeedsSignIn), (httpx.Response(403, json={"error": "ERR_FORBIDDEN", "message": "no"}), Refused),
    (httpx.Response(429, headers={"retry-after": "7"}), RateLimited), (httpx.Response(429), RateLimited), (httpx.Response(503), TryAgain),
    (httpx.Response(404, json={"error": "NOT_FOUND", "message": "Cannot GET /api/v2/meta/bases/"}), Refused),
    (httpx.Response(422, json={"error": "ERR_X", "message": "z" * 900}), Refused), (httpx.Response(400, text="plain"), Refused),
    (httpx.Response(302, headers={"location": "/login"}), Refused), (httpx.Response(200, text="<html>"), Refused), (httpx.Response(200, json=[]), Refused)])
def test_each_failure_says_what_to_do(nc, answer, error):
    nc.answer = answer
    with pytest.raises(error) as e:
        harness(nc).action("list_tables", {})
    assert len(str(e.value)) < 420
    if error is Refused and answer.status_code in (302, 200):
        assert "server address" in str(e.value)


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("slow"), httpx.ConnectError("refused")])
def test_a_network_failure_is_a_try_again_and_not_a_crash(nc, failure):
    nc.fail = failure
    with pytest.raises(TryAgain):
        harness(nc).action("list_tables", {})


def test_a_rate_limit_keeps_the_wait_time(nc):
    nc.answer = httpx.Response(429, headers={"retry-after": "7"})
    with pytest.raises(RateLimited) as e:
        harness(nc).action("list_tables", {})
    assert e.value.after == 7


def test_odd_answers_never_leak_a_key_error(nc):
    for body in ({"list": [{"title": "no id"}]}, {"list": "x"}, {}, {"list": [None]}):
        nc.answer = httpx.Response(200, json=body)
        assert harness(nc).action("list_tables", {}) == {"tables": []}
    nc.answer = None
    nc.forget_rows = True
    with pytest.raises(Refused, match="did not say which row"):
        harness(nc).action("add_row", ALICE)


@pytest.mark.parametrize("action, bad", [
    ("add_row", {"fields": {}}), ("add_row", {}), ("add_row", ALICE | {"extra": 1}), ("add_row", {"fields": "Name=Alice"}), ("add_row", ALICE | {"table": ""}),
    ("update_row", {"fields": {"Name": "x"}}), ("update_row", {"id": "", "fields": {"Name": "x"}}), ("update_row", {"id": "1", "fields": {}}),
    ("find_rows", {"limit": 0}), ("find_rows", {"limit": 500}), ("find_rows", {"text": ""}), ("find_rows", {"text": "x" * 201}),
    ("find_rows", {"filters": [{"column": "Name", "op": "drop"}]}), ("find_rows", {"filters": [{"column": "Name", "op": "eq", "extra": 1}]}),
    ("find_rows", {"sort": [{"column": "Name", "direction": "up"}]}), ("find_rows", {"filters": [{"column": "Name", "op": "eq", "value": "x"}] * 11}),
    ("list_tables", {"table": "x"}), ("describe_table", {"id": "x"})])
def test_bad_inputs_never_reach_nocodb(nc, action, bad):
    with pytest.raises(Exception, match="do not match"):
        harness(nc).action(action, bad)
    assert nc.calls == []
