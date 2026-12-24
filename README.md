<img width="128" height="128" alt="swap-logo-128x128" src="https://raw.githubusercontent.com/Smith-Mountain-Lake-Resale/flipdesk/main/app/static/icons/icon-512.png" />

# FlipDesk 



Self-hosted inventory and accounting for eBay resellers: eBay sync, real profit per sale, shelf locations with QR labels, relist / repricing / sale-tier / Best Offer automations, expenses, mileage and Schedule C–style tax reports. Runs in Docker or as a Windows service, with offline Windows and Android apps. Your own eBay keys, no license fees.

See: https://github.com/Smith-Mountain-Lake-Resale/flipdesk/issues/12 for Google Play Store Beta testing

See: https://github.com/Smith-Mountain-Lake-Resale/flipdesk-ebay-lister for eBay Listing plugin (Still under development)

## Windows & Android apps

Every FlipDesk server from 1.8.0 can sync with **FlipDesk for Windows** and **FlipDesk for Android**. The apps keep a full copy of your inventory, sales, expenses, mileage and shelf locations on the device and work offline: add items with photos at a sale, record sales, log trips. They sync when they can reach the server, and simultaneous edits are merged field by field.

The apps have the same menu and search as the web app. They show each listing's sale tier and Best Offer status, link eBay listings to inventory, and print shelf labels and count sheets through the server.

Connect an app with a one-time pairing code (or QR code) from **My account → Apps & devices**, or by signing in with a local account. Disconnect devices from the same page. The JSON API they use is documented in [docs/APPS_API.md](docs/APPS_API.md).

There is also **FlipDesk Server for Windows**: a Windows installer that runs this same app as a service. It can get a Let's Encrypt certificate, forward router ports with UPnP and keep a DuckDNS / Cloudflare name updated, so eBay can deliver notifications to a home PC.

## Repository layout

Everything is in this one repo:

| Folder | What's in it |
|---|---|
| `app/`, `tests/`, `docs/`, `Dockerfile`, `docker-compose*.yml` | The FlipDesk server and web app (Python / FastAPI): the Docker image. |
| `native/windows-server/` | **FlipDesk Server for Windows**: runs the same `app/` as a Windows service, with a manager window, HTTPS, UPnP and dynamic DNS. |
| `native/windows-client/` | **FlipDesk for Windows**: the offline-capable app in a native window. |
| `native/android/` | **FlipDesk for Android**. |
| `native/shared-app/` | The offline app's screens, shared by the Windows and Android apps. |
| `native/windows-installer/`, `native/build/`, `native/internal/` | The Windows installers, build script and shared Go code. |

See [native/README.md](native/README.md) for building the apps. One workflow (`.github/workflows/build.yml`) tests everything and builds the Docker image, both Windows installers and the APK. Everything is free and open source (MIT): no license keys.

**One version for everything.** The `VERSION` file at the repo root is the release number for the server, the Docker image and every app (the Windows server, the Windows app and Android). The Windows build and the Android build read it. `python tests/test_versions.py` fails if any hardcoded copy disagrees, and CI refuses a `v*` tag that doesn't match it. To release, change `VERSION`, move the **Unreleased** notes in [CHANGELOG.md](CHANGELOG.md) under the new version, fix what the test reports, and tag `v<VERSION>`. That version's changelog section becomes the GitHub release notes, and `CHANGELOG.md` is attached to the release and installed with both Windows apps.

> This application uses the eBay API but is not endorsed or certified by eBay, Inc. The tax report organizes your records; it isn't tax advice.

## Live demo


Try FlipDesk in your browser before installing it: <a href="https://demo.flipdesk.me/" target="_blank" rel="noopener noreferrer"><strong>demo.flipdesk.me</strong></a> ↗



<img width="1906" height="714" alt="image" src="https://github.com/user-attachments/assets/b0378289-c277-47d4-bdb2-32a730f1598f" />


## Install with the prebuilt Docker image (recommended)

Ready-made images are published to the GitHub Container Registry with every release — no need to clone the repo or build anything:

**[`ghcr.io/smith-mountain-lake-resale/flipdesk`](https://github.com/Smith-Mountain-Lake-Resale/flipdesk/pkgs/container/flipdesk)**

| Tag | Use it for |
|---|---|
| `latest` | The newest release. |
| `v1.5.0`, `v1.4.0`, … | Pin an exact version so updates only happen when you choose. See the [package page](https://github.com/Smith-Mountain-Lake-Resale/flipdesk/pkgs/container/flipdesk) for every tag. |

### Docker Compose (built-in SQLite)

Create a folder with this `docker-compose.yml`:

```yaml
services:
  flipdesk:
    image: ghcr.io/smith-mountain-lake-resale/flipdesk:latest
    container_name: flipdesk
    restart: unless-stopped
    ports:
      - "8080:8080"
    environment:
      TZ: America/New_York
      PUID: 1000              # owner of files written to ./data and ./config
      PGID: 1000
      PUBLIC_URL: https://flip.example.com   # the HTTPS address eBay will redirect to
    volumes:
      - ./data:/data          # database, photos, receipts, backups
      - ./config:/config      # config.yml (optional) + secret.key (auto-generated, keep it!)
```

Then start it:

```bash
mkdir -p data config
docker compose pull
docker compose up -d
```

Open `http://<host>:8080`, create the admin account, then follow **eBay connection** in the sidebar.

### Plain `docker run`

```bash
docker run -d --name flipdesk -p 8080:8080 \
  -e PUBLIC_URL=https://flip.example.com -e TZ=America/New_York -e PUID=1000 -e PGID=1000 \
  -v /srv/flipdesk/data:/data -v /srv/flipdesk/config:/config \
  --restart unless-stopped ghcr.io/smith-mountain-lake-resale/flipdesk:latest
```

### PostgreSQL or MariaDB/MySQL

The bundled `docker-compose.postgres.yml` and `docker-compose.mariadb.yml` work with the prebuilt image too: replace `build: .` and `image: flipdesk:latest` in the `flipdesk` service with `image: ghcr.io/smith-mountain-lake-resale/flipdesk:latest`, then run `docker compose -f docker-compose.postgres.yml up -d`. All the other settings in [Environment variables](#environment-variables) apply unchanged.

### Updating

```bash
docker compose pull
docker compose up -d
```

Your data lives in `./data`, `./config` (and your external database, if used), so replacing the container loses nothing. Tables are upgraded automatically on start. Take a backup (*Import · export · backup → Download full export*) before jumping several versions, and if you've pinned a version tag, change it to the new one first.


## Getting around

The menu is grouped into **Inventory**, **Money**, **Automations** and **Settings**. Groups fold away and remember it, and on a computer the ⟨ button shrinks the menu to icons. Press **Ctrl K** (⌘K on a Mac) or **/** anywhere to search items, eBay listings, locations, sales and pages, and use **+ New** in the top bar to add an item, record a sale, add an expense, log a trip or make a location. On a phone, the bar along the bottom has Home · Inventory · Scan · Sales · More.

## What it does

| Area | Features |
|---|---|
| **eBay sync** | Active listings (Trading API), orders with a 2-year backfill (Fulfillment API), fees, shipping labels, ad fees, credits and store subscriptions (Finances API). Runs on a schedule; “Sync now” buttons too. |
| **Profit** | Per-sale net profit = price + shipping − fees − ads − label − refunds − cost of goods. Promoted Listings ad fees (and their credits) are matched to the order they were charged for; only charges with no matching order (store subscription, insertion fees, ads on orders outside the sync window) go to Expenses. Margin, ROI, avg days to list / sell. |
| **Inventory** | Listed, unlisted (“death pile”) and sold items with cost, source, purchase date, storage location, photos. One item keeps its history across relisted item IDs (product timeline). Quick-edit grid for filling in costs fast. Auto-links when the eBay SKU matches. |
| **Shelf labels & scanning** | Locations (shelves, bins, totes) with printable QR labels — 4, 6 or 8 per 4×6 thermal label with cut lines, one big label per 4×6, small-roll labels (4×2, 2.25×1.25, 2×1) or Letter sheets — each with the location name and code in plain text. Scan a label with the in-app camera scanner or your phone's camera to see what's on that shelf, put items away, or set an item's location. |
| **Link listings ⇄ inventory** | Type to search instead of pasting eBay item numbers: from the inventory list or an item, find the eBay listing by title, SKU or item #; from the eBay listings page, find the inventory item by title, SKU, location or #id. Suggested matches appear before you type. Items FlipDesk auto-created from eBay are merged into the one you pick. |
| **Inventory reconciliation** | Printable count sheet (PDF) of what's listed on eBay — item, SKU/eBay #, location, expected qty, tick box, counted-qty box and notes — grouped shelf by shelf so you can confirm everything is really there. |
| **Bulk buys** | Track a lot / storage unit as one purchase, split the cost evenly or by value, watch ROI over time. |
| **Any marketplace** | Record Amazon, Poshmark, Mercari, Etsy, Facebook, in-person sales alongside eBay. |
| **Automations** | End & relist GTC listings just before the 30-day auto-renew; reprice by % per relist with a max reduction and per-item floor; delayed promotion into a Promoted Listings campaign after N days unsold; **store-category sale tiers** that move aging listings up your markdown-sale categories (Not on Sale → 10% Off → 15% Off…) instead of cutting the price; **Best Offer** turned on after N days, with optional auto-accept/decline limits. Dry-run mode on by default, failed relists retried automatically. |
| **Auto-reconciliation** | Cancellations, full and partial refunds applied to sales; optional restock. |
| **Error detection** | Duplicate shipping-label charges, label adjustments, fee credits, failed relists, sync and token problems. |
| **Alerts** | “Sold — it's on Shelf B3” alerts in-app and via ntfy, Discord, generic webhook (Home Assistant, n8n…) or email. |
| **Books** | Expense ledger by Schedule C category (with receipts), mileage log at the IRS rate (2026: 72.5¢), income statement by marketplace, tax report (accrual/inventory or cash) with guided data checks and CSV export. |
| **Plugins** | Add your own item fields, checks, pages, dashboard cards, settings and scheduled jobs without touching FlipDesk's code. Bundled: **Clothing & shoes** (sizes, measurements, flaws, a measurement block and title ideas), **Computers & parts** (CPU, RAM, storage, GPU, battery, locks, testing, spec sheet and title ideas) and **ChatGPT listing assistant** (titles and descriptions from your item details and photo; works with OpenAI or a local Ollama). Plugin fields also show and sync in the Windows and Android apps. Turn them on in **Settings → Plugins**; write your own with [docs/PLUGINS.md](docs/PLUGINS.md). |
| **Data** | CSV import/export, full JSON export/restore (also migrates SQLite ⇄ PostgreSQL/MySQL), nightly backups. |
| **Installable app** | Progressive Web App: install it from the browser on Android, iPhone/iPad or desktop for a full-screen app with its own icon, home-screen shortcuts (Add item, Record a sale) and an offline notice. Phone-friendly layout with a slide-out menu. |
| **Security** | Passkeys (Face ID, Touch ID, Windows Hello, Android, security keys) for passwordless sign-in or as a second factor; local accounts with TOTP two-factor (Google Authenticator, Authy, 1Password…) and single-use recovery codes, an admin switch to require MFA for everyone, OpenID Connect single sign-on with automatic user creation and group-based access/admin rules, admin vs. regular users, brute-force throttling, sign-out-everywhere. |

## Where data lives

Nothing stateful lives in the image. Destroying the container loses nothing.

| Host path | Container path | Contents |
|---|---|---|
| `./data` | `/data` | `flipdesk.db` (when using the built-in SQLite DB), `uploads/` (photos, receipts), `backups/` |
| `./config` | `/config` | `secret.key` (auto-generated — **back it up**, it encrypts stored eBay tokens/secrets), optional `config.yml` |
| external DB | — | All tables when `DB_TYPE=postgres` or `mysql` |

Settings precedence: **environment variable › `/config/config.yml` › value saved in the web UI › default.** Values set by env/file show as locked in the UI.

## Quick start (built-in SQLite)

```bash
mkdir -p data config
docker compose up -d --build        # uses docker-compose.yml
```

Open `http://<host>:8080`, create the admin account, then follow **eBay connection** in the sidebar.

External database instead: `docker compose -f docker-compose.postgres.yml up -d --build` (or `docker-compose.mariadb.yml`), or point at an existing server with `DB_TYPE`, `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` — or a single `DATABASE_URL` (`postgresql+psycopg://…` / `mysql+pymysql://…`). Tables are created and upgraded automatically.

Plain `docker run`:

```bash
docker build -t flipdesk .
docker run -d --name flipdesk -p 8080:8080 \
  -e PUBLIC_URL=https://flip.example.com -e TZ=America/New_York -e PUID=1000 -e PGID=1000 \
  -v /srv/flipdesk/data:/data -v /srv/flipdesk/config:/config \
  --restart unless-stopped flipdesk
```

## eBay developer setup (also walked through in the app)

1. **Developer account & keyset** — sign up at developer.ebay.com and create a Production keyset in Application Keys.
2. **Public HTTPS URL** — put FlipDesk behind your reverse proxy or a Cloudflare Tunnel and set `PUBLIC_URL`. Only `/ebay/*` and `/privacy` need to be internet-reachable.
3. **Marketplace Account Deletion** (required before eBay activates production keys) — in *Alerts & Notifications*, paste the endpoint `PUBLIC_URL/ebay/account-deletion` and the verification token shown in the app. FlipDesk answers eBay's SHA-256 challenge, verifies notification signatures, and redacts matching buyer data.
4. **RuName** — in *User Tokens → Get a Token from eBay via Your Application → Add eBay Redirect URL*, paste the privacy, accepted (`/ebay/callback`) and declined URLs from the app, tick *OAuth Enabled*, copy the RuName.
5. **Keys** — enter App ID, Cert ID and RuName in the app (or as `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, `EBAY_RUNAME`). Click *Test*.
6. **Connect** — click *Connect eBay*. If eBay can't redirect back to you, paste the URL from the browser address bar into the fallback box. The first sync backfills up to two years.

Scopes requested: `sell.inventory`, `sell.account`, `sell.fulfillment`, `sell.finances`, `sell.marketing`, `commerce.identity.readonly`.

## Automations — how to roll out safely

1. Leave **Dry-run** on, enable relist/reprice/promote, and watch the automation log for a few days.
2. Set per-item minimum prices or turn automation off for specific items on their edit page.
3. Turn dry-run off. Relists run every 20 minutes for listings inside the window; promotion runs every 6 hours.

### Store-category sale tiers

For eBay Stores that run **markdown sale events by store category**: make categories such as *Not on Sale*, *10% Off*, *15% Off*, *20% Off*, and attach a sale event to each discount category so it includes the listings in that category.

1. **Automations → Store-category sale tiers → Load my store categories from eBay.**
2. Pick the tiers in order, lowest discount first. The first tier is where listings start.
3. Choose which store category holds the tier (**secondary** by default; the other one is never changed), the days in a tier before moving up (default 90), and when to move:
   - **As soon as it's due** revises the live listing, so it keeps its item number, watchers and sales history.
   - **Only at end & relist** moves the tier in the relist call instead of cutting the price.
4. Check the **Next tier moves** list and the dry-run log, then turn dry-run off.

Listings on the ladder are never repriced. Listings in a category that isn't a tier, or already in the last tier, are left alone, and a listing never moves back down. FlipDesk reads every active listing's store categories from eBay every few hours. If you move a listing yourself in Seller Hub, its time in the new tier starts that day. Turn **Allow store-category sale tiers** off on an item to skip it.

### Best Offer after N days

**Automations → Best Offer**: once a fixed-price listing is N days old (counted from when the item was first listed, across relists) and doesn't have Best Offer, FlipDesk turns it on. Optional auto-accept and auto-decline limits are set as a percentage of the listing's price at that moment. eBay doesn't apply automatic responses to listings in a markdown sale event, so offers on those come to you. If eBay refuses the limits for a listing, Best Offer is turned on without them. Categories that don't allow Best Offer (cell phones, tablets, motors…) show as errors in the log. Turn **Allow Best Offer automation** off on an item to skip it.

## Install it as an app (PWA)

FlipDesk can be installed from the browser like a native app. **Browsers only allow this over HTTPS**, so open it through your reverse proxy / `PUBLIC_URL` rather than `http://<ip>:8080`.

- **Android** (Chrome, Edge, Samsung Internet): tap **Install app** in the FlipDesk menu or on the sign-in page, or browser menu ⋮ → *Install app*.
- **iPhone / iPad** (Safari): Share → **Add to Home Screen**. The in-app *Install app* button shows these steps.
- **Desktop** (Chrome / Edge): the install icon at the right of the address bar, or *Install app* in the menu.

Long-press the installed icon for shortcuts to **Add item** and **Record a sale**. Only static files (styles, scripts, icons) are cached on the device; pages with your financial data are always loaded live from your server, and a short “You're offline” screen appears if it can't be reached. After an upgrade, the app picks up the new version on its next launch.

## Shelf locations, QR labels and scanning

**Locations.** Every place you store things (shelf, bin, tote, closet) is a location with a short code like `L0007`. Create them under **Locations & labels**: one per line, and ranges such as `Tote 1-20` or `Shelf A01-A12` make one each. Locations are also created automatically when you type a new one on an item, and existing free-text locations were converted on upgrade.

**Printing labels.** Tick locations → **Print selected** (or **Print all**), or use **Add & print labels**. Choose a layout:

| Layout | Labels | QR size |
|---|---|---|
| 4×6 — 4 per label | 2″×3″ each, cut in quarters (default) | 1.75″ |
| 4×6 — 6 per label | 2″×2″ each | 1.25″ |
| 4×6 — 8 per label | 2″×1.5″, QR beside the text | 0.95″ |
| 4×6 — 1 per label | one large label | 3.7″ |
| 4″×2″, 2.25″×1.25″, 2″×1″ | one per label, for small label rolls | 0.85–1.75″ |
| Letter sheet | 30 per page (Avery 5160-style) | 0.85″ |

Each label shows the location name in large bold text plus the code (and an optional description). Multi-up labels have dashed cut lines. Use **Copies** for duplicates, and **Skip spots** to use up a partly used 4-up/6-up label or sheet. Print from the browser (paper size 4×6, margins none, scale 100%) or download the exact-size **PDF**, which is the most reliable route for thermal printers such as Rollo, Zebra, MUNBYN and Dymo 4XL. Renaming a location doesn't invalidate printed labels, because the QR holds the code.

**Scanning.**
- **📷 Scan shelf label** (sidebar, phone top bar, or long-press the app icon): live camera scanner in the browser (needs HTTPS). It also offers **Scan a photo** and typing the code by hand.
- Your phone's **normal camera app** works too: each label is a link to `PUBLIC_URL/l/CODE`, which opens that location.
- **See what's on a shelf:** scan → location page with everything stored there.
- **Put items away:** on a location page, **Put items here** lists in-stock items with no location (or search), tick and move.
- **Set an item's location:** on the item page, **📷 Scan shelf** then scan the label. (Starting it in FlipDesk and then using the phone camera app within 5 minutes also works.)
- Every move is recorded on the item's timeline, and sale alerts tell you which shelf to pull from.

Set **Public URL** before printing so the QR links point at the address your phone uses.

## Linking eBay listings to inventory

When a sync finds an eBay listing it can't match by SKU, FlipDesk creates a bare item for it. Link it to the item you logged when you bought it (with its cost, source and shelf) from either side:

- **From inventory:** in the **eBay #** column, **🔗 Link eBay** on any in-stock item without a listing (or **🔗 Link an eBay listing** on the item page). Start typing part of the title, any words in any order, or a SKU or item number.
- **From eBay listings:** the **Inventory item** column shows the linked item's #, cost and 📍 shelf, or **🔗 Link to inventory** if there isn't one. Search by title, SKU, location or `#id`. **↻ change** moves a listing to a different item.
- **Suggested matches** with similar titles are shown as soon as you open the box. Use ↑ ↓ and Enter, or tap a result; on phones it opens as a bottom sheet.
- **What happens:** if the listing belonged to an item FlipDesk auto-created, that item is merged into yours: earlier relisted item numbers, sales and timeline all move over, and your cost and location are kept. If it belonged to one of your real items, only the listing (and its sales) moves, and the old item goes back to unlisted. Sold items and auto-created items are left out of the inventory search.

## Inventory reconciliation (shelf count)

**Inventory → Reconciliation sheet** prints a PDF to take round your shelves and confirm that what's listed on eBay is actually there.

- **What's on it:** a row per item with a tick box, the item title (plus SKU, eBay item #, price), its location and code, the expected quantity, a box for the counted quantity, and space for notes. Expected quantity is flagged when eBay shows a different available quantity.
- **Grouped by location** (default): one block per shelf, so you can walk one shelf at a time. Items with no location are listed last so you can find and place them. A shelf that runs onto the next page repeats its heading marked "(continued)". You can switch to alphabetical order.
- **Scope:** active eBay listings (default), everything in stock, or unlisted only. You can limit it to chosen locations, and optionally include items with no location.
- **Paper:** Letter or A4, portrait or landscape (landscape gives wider notes). The sheet has "Counted by / Checked by" lines, a section for things found that aren't on the list, and page numbers.
- **Single shelf:** each location page has a **🧾 Count sheet** button for just that shelf.

## Users, two-factor and single sign-on

**Two-factor (TOTP).** Each user turns it on under **My account → Set up authenticator**: scan the QR code, enter a code, save the 10 recovery codes. Codes can't be reused (replay protection) and wrong guesses are rate-limited. Admins can reset a user's two-factor from **Settings → Users**.

**Passkeys.** Local accounts can add passkeys under **My account → Passkeys** (Face ID / Touch ID, Windows Hello, Android, iCloud Keychain, Google Password Manager, 1Password, Bitwarden or a hardware security key). Then:
- **Sign in with just a passkey**: the *Sign in with a passkey* button, or pick it from the username field's autofill suggestions. Because a passkey needs your device *and* its PIN/biometric, no extra code is asked for.
- **Or use it as your second step** after a password, instead of an authenticator code.
- Adding your first passkey gives you recovery codes, same as the authenticator app.

Passkeys are tied to the site's address, so they need **HTTPS** and a correct **Public URL** (`PUBLIC_URL`). If you change the domain, existing passkeys stop working and users add new ones. SSO users don't get passkeys in FlipDesk; their identity provider handles that. Admins can turn passkeys off (**Settings → Security & MFA**) or remove a user's passkeys from **Settings → Users**; there's also `python -m app.cli reset-passkeys <username>`.

**Require MFA.** **Settings → Security & MFA → Require two-factor authentication** (or `MFA_REQUIRED=true`). Anyone without an authenticator app or passkey is sent straight to setup after signing in and can't use the app until they finish. By default SSO users are exempt because your identity provider is expected to enforce MFA; turn on *Also require FlipDesk TOTP for SSO users* if it doesn't.

**Single sign-on (OIDC).** Works with Authentik, Authelia, Keycloak, Pocket ID, Zitadel, Entra ID, Google, Okta and others.
1. In your IdP, create an OpenID Connect web app with redirect URI `PUBLIC_URL/auth/oidc/callback` (shown with a copy button in **Settings → Single sign-on**), authorization-code flow, scopes `openid email profile` (+ `groups`).
2. In FlipDesk enter the issuer URL, client ID and secret, then click **Test connection**.
3. Choose who gets in: *Create users automatically* (on by default), *Allowed groups*, and *Admin groups* (membership is re-checked on every sign-in).
4. Existing local users are linked automatically the first time they sign in with SSO if their **verified** email matches. You can also pre-create “SSO only” users with just an email.
5. Once you've signed in with SSO yourself, you can disable password login and/or skip the login page (`?local=1` still shows the form unless passwords are disabled).

Security details: PKCE (S256), `state` and `nonce` checks, ID-token signature verified against the provider's JWKS (RS/ES/PS algorithms only), issuer/audience/expiry checks.

**Roles.** Admins can change settings, manage users, connect eBay and import/export data. Regular users can work with inventory, sales, ledger and reports.

**Locked out?** Run commands inside the container:

```bash
docker exec -it flipdesk python -m app.cli list-users
docker exec -it flipdesk python -m app.cli reset-mfa admin            # authenticator app
docker exec -it flipdesk python -m app.cli reset-passkeys admin
docker exec -it flipdesk python -m app.cli reset-password admin        # prompts, or generates one
docker exec -it flipdesk python -m app.cli set mfa_required false
docker exec -it flipdesk python -m app.cli set oidc_disable_password_login false
docker exec -it flipdesk python -m app.cli make-admin alice
```

Settings changed this way apply within ~15 seconds; no restart needed. Environment variables (e.g. `MFA_REQUIRED=false`) always win over saved settings.

## Environment variables

| Variable | Default | Notes |
|---|---|---|
| `PUBLIC_URL` | — | HTTPS address of the app (OAuth + notifications) |
| `DB_TYPE` | `sqlite` | `sqlite`, `postgres`, `mysql` |
| `DB_HOST` `DB_PORT` `DB_NAME` `DB_USER` `DB_PASSWORD` | — | external DB |
| `DATABASE_URL` | — | overrides `DB_*` |
| `EBAY_ENVIRONMENT` | `production` | or `sandbox` |
| `EBAY_CLIENT_ID` `EBAY_CLIENT_SECRET` `EBAY_RUNAME` `EBAY_MARKETPLACE_ID` | — | optional, otherwise set in the UI |
| `EBAY_VERIFICATION_TOKEN` | auto | account-deletion token |
| `SECRET_KEY` | `/config/secret.key` | session + encryption key |
| `PUID` / `PGID` | `1000` | owner of files written to the volumes |
| `TZ` | `UTC` | schedule time zone |
| `AUTH_MODE` | `local` | `none` only behind an authenticating proxy |
| `SESSION_COOKIE_SECURE` | `false` | `true` when served only over HTTPS |
| `PORT` | `8080` | |
| `MFA_REQUIRED` | `false` | require TOTP for everyone |
| `MFA_REQUIRED_FOR_OIDC` | `false` | also require FlipDesk TOTP for SSO users |
| `PASSKEYS_ENABLED` | `true` | allow passkeys for local accounts |
| `OIDC_ENABLED` `OIDC_ISSUER` `OIDC_CLIENT_ID` `OIDC_CLIENT_SECRET` | — | single sign-on |
| `OIDC_DISPLAY_NAME` `OIDC_SCOPES` `OIDC_USERNAME_CLAIM` `OIDC_GROUPS_CLAIM` | `SSO` … | |
| `OIDC_AUTO_CREATE` `OIDC_ALLOWED_GROUPS` `OIDC_ADMIN_GROUPS` `OIDC_NEW_USERS_ADMIN` | `true` / — | provisioning rules |
| `OIDC_LINK_BY_EMAIL` `OIDC_ALLOW_UNVERIFIED_EMAIL` | `true` / `false` | account linking |
| `OIDC_DISABLE_PASSWORD_LOGIN` `OIDC_AUTO_REDIRECT` | `false` | SSO-only mode |

Any setting in the UI can also be set by its key (e.g. `SYNC_ORDERS_MINUTES`, `NTFY_URL`, `RELIST_ENABLED`). See `config.example.yml`.

## Backups & migration

- Back up `./data` and `./config`. Nightly backups also land in `./data/backups` (SQLite copy, or JSON export for external DBs).
- Moving from SQLite to PostgreSQL: *Import · export · backup → Download full export*, restart the container with the Postgres settings, sign in to the new empty install, and *Restore* the export.

## Notes and limits

- Single app process by design (the scheduler and sign-in rate limits run in-process) — don't scale to multiple replicas.
- Set `SESSION_COOKIE_SECURE=true` when FlipDesk is only reached over HTTPS.
- Finances API data for some EU/UK sellers requires eBay digital signatures, which this version doesn't implement; orders still sync, and fees fall back to the order's marketplace fee.
- Not a cross-lister

## Development

```bash
pip install -r requirements.txt
DATA_DIR=./data CONFIG_DIR=./config uvicorn app.main:app --reload --port 8080
python tests/test_app.py   # end-to-end test with a mocked eBay API
python tests/test_auth.py  # TOTP, MFA enforcement, roles and OIDC against a local fake identity provider
python tests/test_passkeys_browser.py  # passkeys in Chromium with a virtual authenticator (needs Playwright)
python tests/test_locations.py   # locations, label layouts (HTML + PDF, QR decode if OpenCV + pdftoppm) and scanning
python tests/test_recon.py       # reconciliation sheet page + PDF
python tests/test_linking.py     # type-to-search linking, suggestions and merging
python tests/test_plugins.py     # plugin system and the bundled plugins (ChatGPT against a mocked API)
python tests/test_adfees.py      # promoted-listing ad fees matched to their sales
python tests/test_rules.py       # store-category sale tiers and Best Offer automation
python tests/test_api_sync.py    # apps API: pairing, offline sync, three-way merge
python tests/test_api_v2.py      # apps API 1.8 additions: tiers/Best Offer fields, linking, print links
python tests/test_versions.py    # every part carries the version in VERSION, and CHANGELOG.md covers it
```

**Security updates.** `pip install pip-audit && pip-audit -r requirements.txt` checks the pinned packages against the PyPI/OSV advisory databases. Rebuild with `docker compose build --pull` so the image also picks up the latest Python and Debian security patches.
