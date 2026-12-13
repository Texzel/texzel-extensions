"""WordPress: writes draft posts on the owner's own site, changes them, publishes them, and finds and reads posts.

It uses the REST API of WordPress (`<site>/wp-json/wp/v2`) and an application password. WordPress has no key for a repeat, so a new draft gets a slug that holds a short
hash of the idempotency key, and the extension looks for that slug before it makes the draft. Drafts keep a slug that the author sets (`wp_insert_post`), also for posts
that are still pending, when the author may publish.
"""

import hashlib
import html
import re
import unicodedata
from datetime import datetime, timezone
from html.parser import HTMLParser

from texzel_ext import Extension, Health, NeedsSignIn, RateLimited, Refused, TryAgain, text

ext = Extension()

CHECK_ADDRESS = "Check the site address in the settings."
EDITABLE = ("draft", "pending")
PUBLIC = ("publish", "future")


class Denied(Refused):
    """WordPress said no, and `code` is its own code for the reason, for example `rest_cannot_create` or `term_exists`."""

    def __init__(self, message: str, code: str = "", data: dict | None = None):
        super().__init__(message)
        self.code, self.data = code, data or {}


def root(ctx) -> str:
    base = ctx.settings["url"].strip().rstrip("/")
    for tail in ("/wp-json/wp/v2", "/wp-json"):
        base = base.removesuffix(tail)
    return base + "/wp-json/wp/v2"


def fetch(ctx, method: str, path: str, *, json=None, params=None):
    """One call. The answer is the JSON and the headers, because the pages of a list are counted in a header."""
    r = ctx.http.request(method, root(ctx) + path, json=json, params=params)
    code = r.status_code
    if code == 401:
        raise NeedsSignIn("WordPress did not accept your user name and application password. Make a new application password and sign in again.")
    if code == 429:
        after = r.headers.get("retry-after", "")
        raise RateLimited(after=int(after) if after.isdigit() else 60)
    if code >= 500:
        raise TryAgain(f"WordPress answered {code}.")
    if 300 <= code < 400:
        raise Refused(f"The site sent us somewhere else. {CHECK_ADDRESS}")
    try:
        body = r.json()
    except ValueError:
        body = None
    if code >= 400:
        if not isinstance(body, dict) or not body.get("code"):
            raise Refused(f"The site answered {code}, and the answer is not from the WordPress REST API. {CHECK_ADDRESS} The permalinks must not be set to Plain.")
        params = (body.get("data") or {}).get("params") if isinstance(body.get("data"), dict) else None
        if code == 400 and body.get("code") == "rest_invalid_param" and isinstance(params, dict) and "status" in params:
            # A wrong or revoked application password makes the request a visit without a sign in, and a visitor may not ask for the status of a post. Ask who we are.
            if ctx.http.request("GET", root(ctx) + "/users/me").status_code == 401:
                raise NeedsSignIn("WordPress did not accept your user name and application password. Make a new application password and sign in again.")
        message = html.unescape(re.sub(r"<[^>]+>", "", str(body.get("message") or "")))[:300]  # some messages have markup
        raise Denied(f"WordPress refused this: {message}", str(body["code"]), body.get("data") if isinstance(body.get("data"), dict) else None)
    if not isinstance(body, (dict, list)):
        raise Refused(f"The answer did not come from WordPress. {CHECK_ADDRESS}")
    return body, r.headers


def call(ctx, method: str, path: str, **kw):
    return fetch(ctx, method, path, **kw)[0]


def need_id(body) -> int:
    got = body.get("id") if isinstance(body, dict) else None
    if not isinstance(got, int):
        raise Refused("WordPress did not say which post it means.")
    return got


# ----- text -----

SAFE_TAGS = {"p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code", "em", "strong", "b", "i", "u", "s", "del", "ins", "sub",
             "sup", "a", "img", "table", "thead", "tbody", "tfoot", "tr", "th", "td", "figure", "figcaption", "span", "div"}
VOID = {"br", "hr", "img"}
DROP_WITH_CONTENT = {"script", "style", "iframe", "object", "embed", "svg", "math", "form", "template", "noscript", "head", "title", "textarea", "select", "button"}
SAFE_ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "title", "width", "height"}, "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}}
URL_ATTRS = {"href", "src"}
INVISIBLE = re.compile("[\x00-\x20\x7f-\x9f​-‏ - ⁠﻿]")  # a browser drops these inside a scheme: java\nscript: is javascript:


def safe_url(url: str) -> bool:
    """A link is kept when it is relative or its scheme is http, https, mailto or tel."""
    scheme = re.match(r"^([a-z][a-z0-9+.-]*):", INVISIBLE.sub("", url).lower())
    return scheme is None or scheme.group(1) in ("http", "https", "mailto", "tel")


class Cleaner(HTMLParser):
    """Keeps a small set of tags and attributes. A site owner with the right `unfiltered_html` (an Editor) has no filter in WordPress, so this one is the filter."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in DROP_WITH_CONTENT:
            self.skip += 1
        elif tag in SAFE_TAGS and not self.skip:
            kept = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in attrs
                           if v is not None and k in SAFE_ATTRS.get(tag, ()) and (k not in URL_ATTRS or safe_url(v)))
            self.out.append(f"<{tag}{kept}>")
            if tag not in VOID:
                self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in VOID:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in DROP_WITH_CONTENT:
            self.skip = max(0, self.skip - 1)
        elif tag in self.open and not self.skip:
            while self.open:
                last = self.open.pop()
                self.out.append(f"</{last}>")
                if last == tag:
                    break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))

    def result(self) -> str:
        return "".join(self.out) + "".join(f"</{t}>" for t in reversed(self.open))


def to_html(content: str, fmt: str) -> str:
    if fmt != "html":
        return text.to_html(content)  # raw HTML in Markdown is escaped
    cleaner = Cleaner()
    cleaner.feed(content)
    cleaner.close()
    return cleaner.result()


def plain(field) -> str:
    """The `raw` text of a field in the edit view, or its `rendered` HTML as plain text in the view that an Author gets for the post of someone else."""
    if not isinstance(field, dict):
        return ""
    return str(field["raw"]) if isinstance(field.get("raw"), str) else text.to_plain(str(field.get("rendered") or ""))


def html_of(field) -> str:
    return "" if not isinstance(field, dict) else str(field["raw"] if isinstance(field.get("raw"), str) else field.get("rendered") or "")


def title_of(post: dict) -> str:
    t = post.get("title") if isinstance(post.get("title"), dict) else {}
    return t["raw"] if isinstance(t.get("raw"), str) else html.unescape(str(t.get("rendered") or ""))


def slug_for(title: str, key: str) -> str:
    """A slug that reads like the title and ends in a hash of the key, so that one try always makes the same slug."""
    words = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    words = re.sub(r"[^a-z0-9]+", "-", words).strip("-")[:40].strip("-") or "post"
    return f"{words}-{hashlib.sha256(f'texzel:{key}'.encode()).hexdigest()[:10]}"


# ----- terms -----

def term_ids(ctx, kind: str, names: list[str]) -> list[int]:
    ids = []
    for name in {n.strip().casefold(): n.strip() for n in names}.values():  # one of each, whatever the case
        found = next((t["id"] for t in call(ctx, "GET", f"/{kind}", params={"search": name, "per_page": 100}) if isinstance(t, dict) and isinstance(t.get("id"), int)
                      and html.unescape(str(t.get("name") or "")).casefold() == name.casefold()), None)
        if found is None:
            try:
                found = need_id(call(ctx, "POST", f"/{kind}", json={"name": name}))
            except Denied as e:
                if e.code == "term_exists" and isinstance(e.data.get("term_id"), int):
                    found = e.data["term_id"]  # made by someone else a moment ago
                elif e.code == "rest_cannot_create":
                    raise Refused(f"The {'category' if kind == 'categories' else 'tag'} {name} does not exist, and this account may not make new ones. An Editor can.") from None
                else:
                    raise
        ids.append(found)
    return ids


def term_names(ctx, kind: str, ids) -> list[str]:
    ids = [i for i in ids or [] if isinstance(i, int)]
    if not ids:
        return []
    rows = call(ctx, "GET", f"/{kind}", params={"include": ",".join(map(str, ids)), "per_page": 100})
    return [html.unescape(str(t.get("name") or "")) for t in rows if isinstance(t, dict)]


# ----- posts -----

def brief(p: dict) -> dict:
    date = str(p.get("date_gmt") or "")
    return {"id": p["id"], "title": title_of(p), "status": str(p.get("status") or ""), "slug": str(p.get("slug") or ""), "link": str(p.get("link") or ""),
            **({"date": date + ("" if date.endswith("Z") or "+" in date else "+00:00")} if date else {})}


def read(ctx, post_id: int) -> dict:
    got = call(ctx, "GET", f"/posts/{post_id}", params={"context": "edit"})
    need_id(got)
    return got


def changes(ctx, inputs: dict) -> dict:
    body = {}
    if "title" in inputs:
        body["title"] = inputs["title"].strip()
    if "content" in inputs:
        body["content"] = to_html(inputs["content"], inputs.get("content_format", "markdown"))
    for key in ("excerpt", "status"):
        if key in inputs:
            body[key] = inputs[key]
    for key in ("categories", "tags"):
        if key in inputs:
            body[key] = term_ids(ctx, key, inputs[key])
    return body


@ext.test
def check(ctx) -> Health:
    me = call(ctx, "GET", "/users/me", params={"context": "edit"})
    caps = me.get("capabilities") if isinstance(me, dict) and isinstance(me.get("capabilities"), dict) else {}
    if not caps.get("edit_posts"):
        return Health.misconfigured("This user cannot write posts. Use an Author or an Editor.")
    return Health.ok(f"Signed in as {me.get('name', '')}." + ("" if caps.get("publish_posts") else " This user cannot publish posts."))


@ext.action("create_draft")
def create_draft(ctx, inputs: dict) -> dict:
    slug = slug_for(inputs["title"], ctx.idempotency_key)
    before = call(ctx, "GET", "/posts", params={"slug": slug, "status": "any", "context": "edit"})
    earlier = next((p for p in before if isinstance(p, dict) and p.get("slug") == slug and isinstance(p.get("id"), int)), None)
    if earlier:
        return brief(earlier) | {"saved": False, "message": "This draft was already on the site. Nothing was added."}
    made = call(ctx, "POST", "/posts", json={"status": "draft", "content": "", "slug": slug} | changes(ctx, inputs))
    need_id(made)
    return brief(made) | {"saved": True, "message": f"Saved the draft {inputs['title'].strip()}."}


@ext.action("update_draft")
def update_draft(ctx, inputs: dict) -> dict:
    post = read(ctx, inputs["id"])
    if post.get("status") not in EDITABLE:
        raise Refused(f"This post is {post.get('status')}, so it is public or scheduled, or in the trash. Change it in WordPress.")
    body = changes(ctx, {k: v for k, v in inputs.items() if k != "id"})
    if not body:
        raise Refused("Give at least one field to change.")
    made = call(ctx, "POST", f"/posts/{inputs['id']}", json=body)  # WordPress changes only the fields that are in the request
    need_id(made)
    return brief(made) | {"message": "Changed the draft."}


@ext.action("publish_post")
def publish_post(ctx, inputs: dict) -> dict:
    post = read(ctx, inputs["id"])
    status = post.get("status")
    if status in PUBLIC:
        return brief(post) | {"saved": False, "message": f"This post was already {'public' if status == 'publish' else 'scheduled'}. Nothing was changed."}
    if status not in (*EDITABLE, "private"):
        raise Refused(f"This post is {status}, so it cannot be published.")
    body = {"status": "publish"}
    if inputs.get("date"):
        try:
            body["date_gmt"] = datetime.fromisoformat(inputs["date"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            raise Refused("The date must look like 2026-12-20T09:00:00+05:30.") from None
    made = call(ctx, "POST", f"/posts/{inputs['id']}", json=body)  # WordPress makes it `future` by itself when the time is more than a minute ahead
    need_id(made)
    out = brief(made)
    return out | {"saved": True, "message": "Published the post." if out["status"] == "publish" else "Scheduled the post."}


@ext.action("find_posts")
def find_posts(ctx, inputs: dict) -> dict:
    limit, found = inputs.get("limit", 20), []
    params = {"context": "edit", "status": inputs.get("status", "any"), "per_page": min(limit, 100)} | ({"search": inputs["text"]} if inputs.get("text") else {})
    for page in range(1, 6):
        rows, headers = fetch(ctx, "GET", "/posts", params=params | {"page": page})
        batch = [p for p in rows if isinstance(p, dict) and isinstance(p.get("id"), int)] if isinstance(rows, list) else []
        found += batch
        pages = headers.get("x-wp-totalpages", "")
        if len(found) >= limit or not batch or (pages.isdigit() and page >= int(pages)):
            break
    return {"posts": [brief(p) | {"excerpt": plain(p.get("excerpt")).strip()} for p in found[:limit]]}


@ext.action("get_post")
def get_post(ctx, inputs: dict) -> dict:
    try:
        post = read(ctx, inputs["id"])
    except Denied as e:  # an Author may read the public posts of others, but not in the edit view
        if e.code != "rest_forbidden_context":
            raise
        post = call(ctx, "GET", f"/posts/{inputs['id']}")
        need_id(post)
    return brief(post) | {"excerpt": plain(post.get("excerpt")).strip(), "content": html_of(post.get("content")),
                          "categories": term_names(ctx, "categories", post.get("categories")), "tags": term_names(ctx, "tags", post.get("tags"))}
