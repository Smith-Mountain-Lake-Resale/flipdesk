# Changelog

All notable changes to FlipDesk: the server and web app (Docker), FlipDesk Server for Windows, FlipDesk for Windows and FlipDesk for Android. They share one version number (the `VERSION` file).

Each release's section becomes its GitHub release notes. Add changes under **Unreleased** as you make them; when you release, rename that heading to the new version and date. `tests/test_versions.py` fails if the version in `VERSION` has no section here.

## [Unreleased]

## [1.9.0] - 2026-12-21

### Added
- **Plugins.** Extend or change FlipDesk without touching its code. A plugin is a folder with a `plugin.toml` and a Python `register(api)` function. It can add:
  - item fields, shown in the item form and page, inventory columns, search, CSV import/export and the apps
  - checks and clean-up that run before an item is saved, and can refuse the save
  - reactions to saved or deleted items, new sales and listing syncs
  - filters on sale profit, the inventory list, CSV rows and title suggestions
  - item-page panels, dashboard cards, menu entries and pages of its own
  - settings (secrets stored encrypted), scheduled jobs, its own storage, alerts and timeline entries
- **Settings → Plugins** to turn plugins on and off without a restart, change their settings, install a plugin from a .zip and remove it. Errors in a plugin are shown there and never stop FlipDesk or block saving.
- The full guide for writing plugins: `docs/PLUGINS.md`.
- Three bundled plugins:
  - **Clothing & shoes**: department, type, tagged size, size type, color, material, style, New with tags, nine flat measurements in inches or cm, and flaws. It adds a copy-ready measurement block, title ideas and a *Sizes in stock* page.
  - **Computers & parts**: device, model, CPU, cores, clock, RAM, storage, GPU, screen, OS, battery health and cycles, charger, serial, lock checks and testing. It tidies CPU names, builds a spec sheet and title ideas, and adds a *Computers to test* dashboard card with untested and locked filters for the inventory list.
  - **ChatGPT listing assistant**: writes a listing title and description from the item's details and photo, and fills empty fields from the photo. It works with the OpenAI API or any OpenAI-compatible server, such as Ollama. It can also draft new items in the background.
- Apps API level 3: plugin field definitions in `/meta`, and item `custom` values that merge key by key.
- The Windows and Android apps show and edit plugin fields (offline too) and search them.

### Changed
- Settings in the side menu has a Plugins entry, and plugins' pages appear in a Plugins menu group.

## [1.8.0] - 2026-12-19

### Added
- **Windows and Android apps.** FlipDesk for Windows and FlipDesk for Android keep a full copy of your inventory, sales, expenses, mileage and shelf locations on the device and work offline. They sync with your server when they can reach it, and simultaneous edits are merged field by field. Pair a device with a one-time code or QR code from **My account → Apps & devices**, or sign in with a local account.
- **FlipDesk Server for Windows**: a Windows installer that runs FlipDesk as a service with its own Python. Its manager window shows status, logs and settings, and it can get a Let's Encrypt certificate, forward router ports with UPnP and keep a DuckDNS or Cloudflare name updated.
- Apps API level 2 (`docs/APPS_API.md`):
  - sale-tier and Best Offer fields, store categories and automation settings
  - linking an eBay listing to an item from an app
  - one-time links for printing shelf labels and count sheets
- In the apps:
  - each listing's sale tier and Best Offer status
  - linking listings to inventory from either side
  - printing QR shelf labels and the shelf count sheet
  - a listing detail screen
  - "Open web app" for server-only settings
- **New navigation** in the web app and the apps:
  - a menu grouped into Inventory, Money, Automations and Settings, with groups that fold away
  - a narrow icon-only menu on computers
  - **Ctrl K** / **⌘K** or **/** to search items, listings, locations, sales and pages (in the apps it searches the device, so it works offline)
  - **+ New** for quick adds
  - Home · Inventory · Scan · Sales · More tabs on phones
- The Windows Server manager shows a live status indicator, a badge when something needs attention, an **Open FlipDesk** button and Ctrl+1–4 to switch sections.
- One repo for everything: the server at the root, the apps in `native/`. One GitHub workflow tests and builds the Docker image, both Windows installers and the Android APK.
- One version for everything, in the `VERSION` file. `tests/test_versions.py` and CI check that every part matches it.
- A Google Play app bundle (`FlipDesk-Android-<version>.aab`) alongside the APK, built by CI and by `native/android/build-without-gradle.sh`.
- `native/android/build-without-gradle.sh` builds the APK and the Play bundle from Ubuntu packages and bundletool, for machines that can't reach Google's servers.
- This changelog, which becomes the release notes.

### Changed
- The apps and FlipDesk Server for Windows now share the server's version number. Earlier preview builds were 1.0.0–1.2.0.
- FlipDesk Server for Windows bundles the current Python packages, which include the PyJWT security fix from 1.6.2.
- Android: targets Android 16 (API 36), as Google Play has required since August 31, 2026. It still runs on Android 8.0 and newer.

### Removed
- License keys. Everything is free and open source (MIT): no activation, no key generator.

### Fixed
- FlipDesk Server for Windows always reported its own version as 1.0.0.
- The **+ New** menu didn't open on phones.
- Android: on Android 16 the Back button closed the app instead of going back a screen. Back now uses Android's newer back handling (with the predictive-back animation) and still works the old way on older phones.
- Android: the top of the app was hidden under the status bar on Android 15. Android 15 always draws apps edge to edge, and the app's spacing for the status bar, navigation bar and keyboard was set on the WebView, which ignores it. It's now set on a container around the WebView.

## [1.7.0] - 2026-12-14

### Added
- **Store-category sale tiers.** Listings move up an ordered list of your eBay Store categories as they age, for example Not on Sale → 10% Off → 15% Off, so your markdown sale events show the "was / now" price. The listing price is never changed.
  - Choose which store category holds the tier (secondary by default) and the days per tier (default 90).
  - Choose when to move: revise the live listing as soon as it's due, or only at end & relist, in place of the price drop.
  - Moving a listing yourself in Seller Hub restarts its clock.
  - Listings on the tier ladder are never repriced.
- **Best Offer after N days.** Turns on Best Offer for aging fixed-price listings, with optional auto-accept and auto-decline limits as a percentage of the price.
- Per-item switches for both, on each item's edit page.
- Settings dropdowns can show readable labels.

### Fixed
- The Automations page no longer scrolls sideways on phones.

## [1.6.2] - 2026-11-25

### Security
- PyJWT 2.15.1 (CVE-2026-101918, CVE-2026-102275). FlipDesk's use of PyJWT couldn't trigger either issue.
- Patch updates: cryptography 50.0.2, SQLAlchemy 2.1.9, uvicorn 0.54.0, python-multipart 0.0.34, PyYAML 6.0.4, psycopg 3.3.9, PyMySQL 1.2.4, reportlab 5.1.2.
- The Docker build applies Debian security updates and upgrades pip.

## [1.6.1] - 2026-11-02

### Fixed
- Promoted Listings ad fees showed up as Advertising expenses instead of on their sale's **Ad / promoted listing fees** line. Fees are now matched to their order (eBay names it in the charge's references, or only the item), ad-fee credits are netted off, and fees for orders that sync later move onto the sale. Existing data is corrected on startup.

## [1.6.0] - 2026-11-01

### Added
- **Type-to-search linking** between eBay listings and inventory, from the inventory list, the item page or the eBay listings page, with suggested matches. Items FlipDesk auto-created from eBay are merged into the one you pick.
- The eBay listings page has an **Inventory item** column showing the linked item's number, cost and shelf.

### Fixed
- The item page's **Merge** left the merged item's listings and sales unlinked.
- The listings filter checkbox was stretched wide.

## [1.5.0]

### Added
- **Inventory reconciliation sheet**: a printable PDF of listed eBay inventory with item, location, quantity and space for notes, for checking against the actual shelves.

## [1.4.0]

### Added
- **QR shelf labels**: four per 4×6 label by default (more or fewer, or one big label per 4×6), with human-readable text.
- **Scanning shelf labels** with the camera to look up or set an item's location.

## [1.3.0]

### Added
- **Passkeys** for local accounts.

## [1.2.0]

### Added
- **Installable app (PWA)**: install FlipDesk from a mobile or desktop browser.

## [1.1.0]

### Added
- **Two-factor sign-in (TOTP)** with Google Authenticator and similar apps, plus a global setting to require it.
- **OIDC single sign-on**, with automatic creation of users who sign in through it.

## [1.0.0]

### Added
- First release: a self-hosted, web-based inventory and accounting app for eBay resellers, in a Docker container.
  - **eBay:** listing and order sync, a guided eBay developer API setup, end & relist automation, repricing and delayed promotion.
  - **Money:** profit per sale, expenses, mileage and tax reports.
  - **Data:** SQLite inside the container or an external PostgreSQL or MySQL/MariaDB database, with data and config on host-mapped volumes or environment variables, so removing the container doesn't lose data.
