# NocoDB for Texzel

Adds, finds and updates rows in your own [NocoDB](https://github.com/nocodb/nocodb) server, and shows what each table holds. NocoDB is a self-hosted database with a spreadsheet view. This was built against NocoDB 2026.10.2.

## Set up

[Build](../../README.md#build) and [install](../../README.md#install) the extension first.

1. In NocoDB, open Account settings, then Tokens, and add an API token.
2. In Texzel, enter the address of your NocoDB server and sign in with the token.
3. Choose the base. The list shows the bases that the token can see.
4. Choose a default table, if most steps use one table.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your NocoDB server. It must use `https` on port 443. A path after the host is fine, for example `https://tools.example.com/nocodb`. Required |
| Base | The NocoDB base that the actions work in. Choose it after you sign in |
| Default table | The table that an action uses when it names none. Choose the base first |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension. In chat, an action that changes data asks you first each time.

| Action | Changes data | What it does |
|---|---|---|
| `add_row` | Yes | Adds one row |
| `find_rows` | No | Looks up rows by text, by column filters, or both. It can sort and limit |
| `update_row` | Yes | Changes the columns that you name in one row. Every other column stays as it is |
| `list_tables` | No | Gives the name and id of each table in the base |
| `describe_table` | No | Gives each column with its type, whether it can be written, and the choices of a select column |

A workflow step that adds a lead:

```yaml
- id: add
  action: nocodb/add_row
  with:
    table: Leads
    fields: {Name: "{{ trigger.payload.text }}", Status: New}
    marker_column: Key
```

A step that changes a row. `add_row` and `find_rows` give the row id:

```yaml
- id: won
  action: nocodb/update_row
  with: {table: Leads, id: "42", fields: {Status: Won}}
```

A search:

```yaml
- id: look
  action: nocodb/find_rows
  with:
    table: Leads
    text: alice
    filters: [{column: Status, op: eq, value: New}]
    sort: [{column: Name, direction: asc}]
    limit: 10
```

`op` is one of `eq`, `neq`, `like` (contains), `nlike`, `gt`, `ge`, `lt`, `le`, `blank`, `notblank`, `checked` and `notchecked`. The last four take no value. On a date column, the value is a day such as `2026-12-01`.

## How it works

* **Column names.** A name that the table does not have is refused, and you see the closest one. NocoDB itself would drop the value and say nothing.
* **Columns that NocoDB fills in**, such as formulas, lookups and numbers, cannot be written. `describe_table` shows them as `writable: false`.
* **Repeats.** If Texzel tries a step again after it saved the row, it finds that row and adds nothing twice. If NocoDB does not answer, Texzel cannot know whether the row was saved. It then stops and asks you to look in the table.
* **Marker column.** Give `marker_column` the name of an empty text column (type SingleLineText) of your table. Each new row then gets a marker there, so Texzel can safely try again by itself when NocoDB does not answer.

## Permissions

It reads nothing from Texzel, and connects to the server that you type. A NocoDB token can do what its user can do in NocoDB. This extension never deletes a row or changes a table.

## Limits

* `text` looks in at most 15 text columns. Use `filters` for other columns.
* A filter cannot hold a backslash, or both kinds of quote mark at once.
* A search gives at most 200 rows. `more` is true when there are more.
* A long text is cut to 1,000 characters in the answer.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`.
