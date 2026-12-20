FlipDesk Server for Windows
===========================

FlipDesk runs in the background as the "FlipDesk Server" Windows service and
starts with Windows. Open "FlipDesk Server" from the Start menu to:

  * see the addresses to open FlipDesk from other computers and the apps
  * set up eBay notifications: a free Let's Encrypt HTTPS certificate,
    router port forwarding with UPnP, and dynamic DNS (DuckDNS or Cloudflare)
  * read the logs

Web app on this PC:   http://localhost:8080
Your data:            C:\ProgramData\FlipDesk Server   (back this folder up)

The database, photos, receipts, backups and config\secret.key live in the data
folder. Uninstalling keeps it unless you choose to delete it.

Command line (from an administrator prompt in the install folder):
  flipdesk-server run          run in this window instead of as a service
