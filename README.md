# ServerKit WordPress

## Choose a web server for a new site

**WordPress → New site** and **Import SQL dump** default to Apache. Choose
**OpenLiteSpeed** to run a separate container with LSAPI PHP 8.3. Existing
sites keep their runtime. Nginx still handles the public domain and HTTPS.
The first build downloads the WordPress and OpenLiteSpeed images. If you
enable page caching on this runtime, ServerKit uses LiteSpeed Cache. Leave
Nginx page caching off for this site. Review custom Apache directives and
verify permalinks, logins and checkout on the new site before changing DNS.

## Bring a WordPress site from Plesk

Export the MySQL database and download the site files separately. In
**Import SQL dump**, enter the original URL and choose the database ZIP
containing one nonempty .sql file (up to 2 GiB uncompressed). Plain SQL and
gzipped SQL still work. Supply a second ZIP with wp-content or a site folder
containing it. The importer copies plugins, themes and uploads into a new
WordPress stack. Review configuration and any custom root files separately.

For a full Linux subscription backup, use **Services → Import a site** on
ServerKit 1.13.0 or newer. That path stages one PHP application and selected
databases. It does not create a managed WordPress stack.

## Optional administrator two-factor enrollment

In a managed site's **Plugins** tab, a panel administrator can choose
**Check enrollment**. This reads the number of WordPress administrators
with at least one enabled and configured method in the
[Two Factor plugin](https://wordpress.org/plugins/two-factor/). Each account
counts once. The panel receives only totals or an unknown status. It never
receives account details or codes from the check.

To opt in on one site, choose **Fill in plugin name**, review the existing
install form, then select **Install and activate Two Factor**. If installed
but inactive, use its switch. Each administrator can set up a method under
**Users → Profile → Two-Factor Options** in WordPress. Repeat the check to
refresh the totals. Installation alone does not enroll administrators.

The check requires an existing WP-CLI installation and a single site with
up to 100 administrators. It reports unknown for missing or incompatible
plugins, ambiguous provider results, multisite or an incomplete read.
It does not verify sign-in policies, enforce enrollment or change accounts.

## Configuración opcional de la autenticación en dos pasos

En **Plugins** de cada sitio, un administrador del panel puede seleccionar
**Consultar configuración**. El resultado indica cuántos administradores
de WordPress tienen al menos un método activo y configurado en el
[plugin Two Factor](https://wordpress.org/plugins/two-factor/).
Cada cuenta se cuenta una sola vez. El panel recibe únicamente totales
o un estado desconocido, sin datos de cuentas ni códigos.

Para usarlo en un sitio, selecciona **Rellenar nombre del plugin**, revisa
el formulario y pulsa **Instalar y activar Two Factor**. Si ya está instalado,
actívalo con su interruptor. Cada administrador puede configurar su método
en **Usuarios → Perfil → Opciones de doble factor** de WordPress.
Repite la consulta para actualizar los totales. La instalación por sí
sola no configura las cuentas.

La consulta requiere WP-CLI instalado y un único sitio con un máximo de
100 administradores. El estado será desconocido si falta el plugin, hay
incompatibilidades, el proveedor es ambiguo, se usa multisitio o la lectura
está incompleta. La consulta no verifica políticas de acceso, no obliga a
activar un método ni modifica cuentas.

### API references / Referencias de la API

- [WordPress administrator role queries](https://developer.wordpress.org/reference/classes/wp_user_query/)
- [WP-CLI eval](https://developer.wordpress.org/cli/commands/eval/)
- [Two Factor 0.17.0 public methods](https://github.com/WordPress/two-factor/blob/0.17.0/class-two-factor-core.php)
  `get_enabled_providers_for_user` and `get_available_providers_for_user`

## Review staging changes before promotion (1.0.8)

Review the target, selected directories and database operations before
promoting. For a live store, choose **Code only** and leave uploads unchecked
to preserve new orders, edits and media. A database promotion can overwrite
newer orders. The review shows the selected operations, not individual rows.

With target backups enabled, a failed backup stops the promotion. Promotion
history offers separate file and database restores when their backups are
available. Restoring either can overwrite later changes in that scope.

Publish 1.0.8 only after ServerKit 1.12.1 ships. It requires the panel's
file snapshots, database exclusion handling and `rollback_scope` support.
Keep 1.0.7 on older compatible panels until the panel is upgraded.

## PHP security repair (1.0.4)

For existing managed Docker sites, open the site's PHP tab and select **Update
PHP 8.3** (or PHP 8.2). Updating the extension alone does not replace running
site containers. The same-branch update pulls and builds a replacement runtime
before restarting only the WordPress service; mounted WordPress files and the
database service are preserved. Existing WordPress core files are not upgraded
by this operation.

The replacement requires PHP 8.3.36 / 8.2.35 or newer, includes PDO MySQL, and
disables session upload progress in both PHP ini and Apache admin configuration.
Success requires live version, PDO, readiness and HTTP checks. On failure, the
updater attempts recovery using the previous image and reports that the security
update was not applied. The saved Compose file is a configuration backup, not a
database/files backup; keep a normal site backup before maintenance.

Custom images, custom commands and sites without a persistent document root
require manual maintenance. Host PHP-FPM installations are separate and must be
updated using their distribution's patched packages. See the
[PHP advisory](https://www.php.net/index.php).

The panel's bundled WordPress templates also need the matching ServerKit change
for new installations. Registry-provisioned sites are repaired after WordPress
installation. New sites default to WordPress 7.1.4 with PHP 8.3; PHP 8.1 is no
longer offered.

<p>
  <img src="assets/logo.png" alt="ServerKit WordPress logo" width="96" align="right" />
</p>

[<img src="https://serverkit.ai/badge/install.png" alt="Install in ServerKit" width="240">](https://serverkit.ai/i/ext/serverkit-wordpress)

The full WordPress suite for [ServerKit](https://github.com/jhd3197/ServerKit) —
a first-party extension. One-click WordPress hosting on your own server:

- **Site provisioning** — one-click WordPress sites on Docker, with base-domain
  publishing, SSL, and capacity checks.
- **Environments & pipelines** — staging/production environments per site,
  promote pipelines (content + database) riding the Deploy Console.
- **Plugin library** — a curated, cached plugin catalog with one-click install.
- **Updates** — core/plugin/theme update runs with per-site policies.
- **Security** — hardening checks, vulnerability scanning, fail2ban jail wiring.
- **Analytics & reports** — traffic analytics integration and scheduled
  client-friendly site reports.
- **Imports** — bring an existing site over SSH or from a SQL/wp-content zip.

## Install

[**Install in ServerKit →**](https://serverkit.ai/i/ext/serverkit-wordpress)

Name your panel once and that link opens it straight to the install
confirmation; it is remembered in your browser, so every later install is a
single click. Your panel does the installing — serverkit.ai never connects to
it, and the panel's own consent and signature checks still run.

From inside the panel instead:

- **Onboarding wizard:** pick the WordPress use case on a fresh panel and it's
  installed for you.
- **Extensions page:** ServerKit → Extensions → find "WordPress" → Install.
- **Zip or URL:** Extensions → *Install manually* → paste this repo's URL or
  upload the release zip.

Requires ServerKit ≥ 1.12.1 (panel SDK ^1.6.0). API prefixes and route shapes
are unchanged from the pre-extraction builtin (`/api/v1/wordpress*`), so the
CLI, LocalKit, and existing integrations keep working.

## The core data seam (read this before hacking on the backend)

WordPress's database schema is **core, permanently and on purpose** (plan 52
D1): `WordPressSite`, `WordPressVulnerability`, `WordPressUpdateRun`,
`WordPressReport` and friends are core Alembic-managed tables
(`backend/app/models/wordpress_site.py`, `wordpress_custom_plugin.py` in the
panel repo). This extension imports them:

```python
from app.models.wordpress_site import WordPressSite
```

There is no `ext_serverkit_wordpress_*` rename and no extension-owned
migration mechanism — the tables carry live data on every install, and the
core migrations own their lifecycle. Conversely, core never imports this
extension: it reaches it through `app.services.wordpress_bridge` /
`get_installed_extension_attr` and the registration seams this extension fills
at load (`core_hooks:register` — backup target provider, event types, template
provider, fail2ban jail). Absent extension = feature absent, gracefully.

## Development

```
backend/     Flask blueprints + services (loaded as app.plugins.serverkit-wordpress)
frontend/    runtime-ESM bundle source (react / react-router-dom /
             serverkit-sdk are external; SCSS compiled + inlined into
             dist/index.mjs)
tests/       pytest suite — runs inside a ServerKit checkout (see tests/README.md)
scripts/     release-zip + registry tooling (first-party release flow)
```

Build the frontend bundle:

```bash
cd frontend
npm install
npm run build        # → dist/index.mjs
```

Build the installable zip:

```bash
./scripts/build-zip.sh        # or scripts/build-zip.ps1 on Windows
```

## Tests

The tests need the panel's Flask app + pytest fixtures, so they run from
inside a ServerKit checkout via symlink — see [tests/README.md](tests/README.md).

## License

MIT — see [LICENSE](LICENSE). WordPress is a trademark of the WordPress
Foundation; this extension is not affiliated with or endorsed by them.
