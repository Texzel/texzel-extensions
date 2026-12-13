# WordPress for Texzel

Writes draft posts on your own [WordPress](https://wordpress.org) site, changes them, publishes them when you say so, and finds and reads posts. It is written for WordPress 6.9, was also tried on 7.2, and needs no plugin.

## Set up

[Build](../../README.md#build) and [install](../../README.md#install) the extension first.

1. In WordPress, open Users, then Profile. Under Application Passwords, type a name such as Texzel and press Add. Copy the password that WordPress shows once.
2. In Texzel, enter the Site address and sign in with your user name and that password.
3. Press Test. Texzel tells you which user it signed in as, and warns you when that user cannot publish.

WordPress allows application passwords only on an `https` site, or on a local test site.

## Settings

| Setting | Meaning |
|---|---|
| Site address | Your WordPress site. It must use `https` on port 443. A site in a folder works, for example `https://example.com/blog`. Required |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension. In chat, an action that changes data asks you first each time.

| Action | Changes data | What it does |
|---|---|---|
| `create_draft` | Yes | Adds a post as a draft, or as pending review. Markdown or HTML, an excerpt, categories and tags by name |
| `update_draft` | Yes | Changes the fields that you give, on a post that is still a draft or pending |
| `publish_post` | Yes | Makes a draft public now, or at a time that you give |
| `find_posts` | No | Looks for posts by words or by status |
| `get_post` | No | Gives one post with its text, categories and tags |

A workflow step that writes a draft:

```yaml
- id: write
  action: wordpress/create_draft
  with: {title: "Weekly notes", content: "# This week\n\nWe shipped the **budget report**.", categories: [News], tags: [weekly]}
```

A step that publishes it later. It is outward, so a workflow needs an Ask me first step before it:

```yaml
- id: publish
  action: wordpress/publish_post
  with: {id: 42}
```

`content` is Markdown unless `content_format` is `html`. A category or tag that does not exist is made. `update_draft` replaces the categories and tags of the post with the names that you give, and leaves every other field as it is. `publish_post` takes a `date` with a time zone, for example `2026-12-20T09:00:00+05:30`. A time more than a minute ahead schedules the post.

### Drafts and publishing

`create_draft` and `update_draft` never make a post public. Only `publish_post` reaches your readers, so a workflow needs an "Ask me first" step before it. To change a post that is already public, use WordPress.

## How it works

* **Markdown.** It becomes HTML. HTML inside Markdown is shown as plain text.
* **HTML.** With `content_format: html` it keeps text, headings, lists, quotes, code, tables, links and pictures. It removes scripts, styles, frames, forms and unsafe links, so text from an AI step cannot put a script in your site.
* **Repeats.** The address (slug) of a new draft ends in a short code, for example `weekly-notes-3fa9c2d1b0`. If Texzel tries a step again, it finds that draft and adds nothing twice. Change the slug before you publish if you want another address.

## Which role to use

Make a separate user for Texzel, and give it the role Author or Editor.

| Role | What works |
|---|---|
| Author | Everything except making new categories (an Author can use an existing category, and can make tags). Can publish only its own posts. WordPress filters the HTML of an Author |
| Editor | Everything, including new categories and the posts of other users |
| Contributor | Not enough. It can write drafts but cannot publish, and a pending post of a Contributor loses the marker that makes repeats safe |

The application password can do what the user can do. WordPress has no narrower password, so use a user with the lowest role that fits, and remove the password in WordPress to cut off the extension.

## Permissions

None from Texzel. It connects to the site that you type.

## Limits

* A draft that you move to the trash, or whose slug you change in WordPress, is not found by a later retry of the same step, and the retry makes a new draft.
* It works on posts only. It does not make pages, upload pictures or set a featured image.
* The site needs the REST API at `/wp-json/`. On a site with Plain permalinks that address may not exist, and the extension then says to check the address.
* `find_posts` with status `any` shows the posts that the user may see. An Author does not see the drafts of other users.
* The text of a post is limited to 50,000 characters.
* A multisite network was not tried.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`.
