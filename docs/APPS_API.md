# FlipDesk apps API (v1)

Used by FlipDesk for Windows and FlipDesk for Android (repo `flipdesk-native`). Available on
every FlipDesk server from **1.7.0** — the Docker image and FlipDesk Server for Windows alike.
API level 2 (server **1.8.0**) adds the items below marked *(api 2)*; API level 3 (server **1.9.0**) adds plugin
fields, marked *(api 3)*. `GET /server` reports the level as `api`.

All endpoints live under `/api/v1/`, speak JSON, allow any origin (CORS) and authenticate with
`Authorization: Bearer <token>` — never the browser session cookie.

## Pairing a device

| Endpoint | Body | Notes |
|---|---|---|
| `GET /api/v1/server` | — | Public. `{app, version, api, auth:{mode, pairing, password}}` |
| `POST /api/v1/auth/pair` | `{code, device_name, platform, app_version}` | One-time code from **My account → Apps & devices** (valid 10 min). Works for SSO and passkey-only accounts. |
| `POST /api/v1/auth/login` | `{username, password, code?, device_name, …}` | Local accounts. Returns `{mfa_required: true}` when an authenticator / recovery code is needed. |
| `POST /api/v1/auth/logout` | — | Revokes this device's token. |

Both sign-in calls return `{token, device, user, server, epoch}`. Only a SHA-256 of the token is
stored. Devices are listed (and can be disconnected) on the Account page; **Sign out other
sessions** and disabling the user disconnect every app too.

## Sync

Replicated entities: `locations`, `bulk_buys`, `items`, `listings` (read-only), `sales`,
`expenses`, `mileage`. Every row has a stable `uuid` (apps create rows offline with their own
uuid4) and a `version` that increases on each change. References are uuids
(`location_uuid`, `bulk_buy_uuid`, `item_uuid`).

* `GET /sync/state` → `{epoch, cursor, floor, entities}`
* `GET /sync/snapshot?entity=items&after=0&limit=500` → `{rows, next_after, done}` (page until `done`)
* `GET /sync/changes?since=<cursor>&epoch=<epoch>&limit=500` → `{cursor, more, changes:[{entity, uuid, op, record?}]}`
  — `410` means start over with a snapshot (server restored from a backup, or the app was offline
  longer than the 180-day tombstone window).
* `POST /sync/push` `{ops:[{id, entity, uuid, op: create|update|delete, base_version?, fields:{name:[old, new]}}]}`
  → `{results:[{id, status, record, conflicts?, error?, remap_to?}]}`

Push is a **three-way merge per field**: an edit applies when the server value still equals the
`old` value the app started from (or already equals `new`); otherwise the server keeps its value and
the field is listed in `conflicts`. Statuses: `applied`, `merged` (some fields conflicted),
`conflict`, `remapped` (a location with the same name already existed — use `remap_to`),
`deleted` (gone on the server), `rejected` (validation; see `error`). Deleting a row that changed
on the server since `base_version` returns `conflict` with the current record.

Server rules still apply: item status is computed from sales and listings (apps may only write an
item off or bring it back), eBay-synced sales only accept notes / other fees / cost of goods / item
link, and listings are read-only.

## Files and extras

* `PUT /items/{uuid}/photo`, `PUT /expenses/{uuid}/receipt` — multipart field `file`
* `GET /files/{path}` — photos and receipts (`photo_url` / `receipt_url` in records)
* `GET /meta` — currency symbol, expense categories, marketplaces, mileage rates; *(api 2)* also
  `store_categories` (`[{id, name}]`), `automations` (dry run, relist / reprice / promote switches,
  `tiers: {enabled, ids, slot, days, mode}`, `best_offer: {enabled, after_days, accept_pct, decline_pct}`)
  and `print` (label layouts, count-sheet scopes, sorts and papers)
* `GET /notifications`, `POST /notifications/read-all`
* `POST /actions/sync-ebay` — admins: run the eBay sync jobs now
* *(api 2)* `POST /actions/link` `{item_uuid, ebay_item_id}` — link an eBay listing to an item, with the
  web app's rules (an item FlipDesk auto-created for the listing is merged in). Returns `{message, item, listing}`;
  the merge reaches other devices through the change feed.
* *(api 2)* `POST /print-link` — `{kind: "labels", locations: [uuid…] | "all", layout, copies, skip, cut}` or
  `{kind: "reconcile", scope, sort, locations, unplaced, paper, orientation, signature}` → `{url, expires_in}`.
  The URL (`/print/<token>`, valid 5 minutes, no sign-in needed) opens the PDF in the system browser or PDF viewer.

## Fields added in api 2

* `items`: `tier_enabled`, `best_offer_enabled` (writable per-item automation switches), `tier_since` (read-only)
* `listings` (read-only): `duration`, `previous_ebay_item_id`, `relisted_as`, `store_cat_id`, `store_cat2_id`,
  `best_offer`, `pending_relist`

Apps should only send the api-2 item fields to api-2 servers: an older server rejects unknown fields.

## Plugin fields (api 3)

Server plugins (see [PLUGINS.md](PLUGINS.md)) can add fields to items. The apps show them without knowing the plugin:

* `GET /meta` → `custom_fields`: a list of sections
  `{plugin, title, description, fields: [{key, label, type, options, unit, help, placeholder, required, list_column, width}]}`.
  `key` is the full key (`"clothing.size"`); `type` is `text`, `textarea`, `number`, `integer`, `select`, `bool` or `date`.
  `GET /meta` → `plugins`: `[{id, name, version}]` of the plugins that are turned on.
* `items` → `custom` *(writable)*: the values as one object, `{"clothing.size": "M", "computers.ram_gb": 16}`. Empty values
  are left out; a `bool` is `true` or absent.
* Push it like any field (`{"custom": {"old": {…}, "new": {…}}}`): the server merges it **key by key** against `old`. A key
  that was also changed on the server is reported in `conflicts` as `custom.<plugin>.<field>` and keeps the server's
  value; other keys still apply (`status: "merged"`). Values are validated like the web form and every plugin's
  `item.before_save` hook runs, so a refused value rejects the operation with the plugin's message.
* Values of fields whose plugin is turned off are kept and returned; send them back unchanged.

Only send `custom` to api-3 servers.
