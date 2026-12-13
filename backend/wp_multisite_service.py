"""WordPress Multisite: turn a site into a network and manage its sites.

Issue 286 (plan 94). Phase 1 builds subdirectory networks
(``example.com/blog2/``), which need no DNS, nginx or certificate change: host
nginx proxies every path of the site's host to the container, and the Apache
runtime reads the multisite rewrite block from ``.htaccess``.

Subdomain networks (``blog2.example.com``) are phase 2. They need a wildcard
``server_name``, a ``*.<host>`` DNS record and, optionally, a wildcard
certificate, none of which core can publish yet, so ``enable`` refuses that
mode with a clear reason instead of building a network whose sites cannot be
reached.

Everything runs through the Docker-aware WP-CLI bridge
(``WordPressService.wp_cli``).
"""
import base64
import json
import os
import re
import threading
from typing import Dict, List, Optional
from urllib.parse import urlparse

from .wordpress_service import WordPressService
from . import wp_stack_backup

MODES = ('subdirectory', 'subdomain')
AVAILABLE_MODES = ('subdirectory',)

# WordPress refuses these as subdirectory site names
# (get_subdirectory_reserved_names()).
RESERVED_SLUGS = frozenset({
    'page', 'comments', 'blog', 'files', 'feed', 'wp-admin', 'wp-content',
    'wp-includes', 'wp-json', 'embed',
})
SLUG_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$')
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

# Tables multisite-convert creates; a rollback drops the ones that were not
# there before.
NETWORK_TABLES = ('blogs', 'blogmeta', 'site', 'sitemeta', 'signups', 'registration_log')

# The rewrite block WordPress gives for a subdirectory network on Apache.
SUBDIRECTORY_HTACCESS = [
    'RewriteEngine On',
    'RewriteRule .* - [E=HTTP_AUTHORIZATION:%{HTTP:Authorization}]',
    'RewriteBase /',
    r'RewriteRule ^index\.php$ - [L]',
    '',
    '# add a trailing slash to /wp-admin',
    'RewriteRule ^([_0-9a-zA-Z-]+/)?wp-admin$ $1wp-admin/ [R=301,L]',
    '',
    'RewriteCond %{REQUEST_FILENAME} -f [OR]',
    'RewriteCond %{REQUEST_FILENAME} -d',
    'RewriteRule ^ - [L]',
    'RewriteRule ^([_0-9a-zA-Z-]+/)?(wp-(content|admin|includes).*) $2 [L]',
    r'RewriteRule ^([_0-9a-zA-Z-]+/)?(.*\.php)$ $2 [L]',
    'RewriteRule . index.php [L]',
]

# One conversion at a time: it is rare, slow (backup first) and must never
# race a second click.
_convert_lock = threading.Lock()


def _b64(value) -> str:
    return base64.b64encode(json.dumps(value).encode('utf-8')).decode('ascii')


def _php_data(value) -> str:
    """A PHP expression that decodes ``value``. Base64 keeps quotes,
    backslashes and ``$`` out of the PHP source."""
    return f"json_decode(base64_decode('{_b64(value)}'), true)"


_PROBE_PHP = (
    'global $wpdb;'
    '$t = array();'
    'foreach (' + _php_data(list(NETWORK_TABLES)) + ' as $n) {'
    '  $name = $wpdb->base_prefix . $n;'
    '  if ($wpdb->get_var($wpdb->prepare("SHOW TABLES LIKE %s", $wpdb->esc_like($name))) === $name) { $t[] = $n; }'
    '}'
    '$s = array();'
    'if (!is_multisite()) {'
    '  $like = $wpdb->esc_like($wpdb->base_prefix) . "%";'
    '  foreach ($wpdb->get_col($wpdb->prepare("SHOW TABLES LIKE %s", $like)) as $name) {'
    '    if (preg_match("/^" . preg_quote($wpdb->base_prefix, "/") . "[0-9]+_/", $name)) { $s[] = $name; }'
    '  }'
    '}'
    'echo "SKPROBE" . json_encode(array('
    '  "multisite" => is_multisite(),'
    '  "subdomain" => is_multisite() && defined("SUBDOMAIN_INSTALL") && SUBDOMAIN_INSTALL,'
    '  "domain" => defined("DOMAIN_CURRENT_SITE") ? DOMAIN_CURRENT_SITE : null,'
    '  "siteurl" => get_option("siteurl"),'
    '  "blogname" => get_option("blogname"),'
    '  "abspath" => ABSPATH,'
    '  "network_tables" => $t,'
    '  "site_tables" => $s,'
    '  "prefix" => $wpdb->base_prefix,'
    '));'
)


def _probe(path: str) -> Optional[Dict]:
    """What WordPress says about itself, in one WP-CLI call; None when it did
    not answer."""
    result = WordPressService.wp_cli(path, ['eval', '--skip-plugins', '--skip-themes', _PROBE_PHP])
    if not result.get('success'):
        return None
    output = result.get('output') or ''
    marker = output.rfind('SKPROBE')
    if marker < 0:
        return None
    try:
        data = json.loads(output[marker + len('SKPROBE'):].strip())
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _url_host(url: str):
    """(hostname, port) of a URL; port None when absent or default."""
    try:
        parsed = urlparse(url or '')
        port = parsed.port
    except ValueError:
        return None, None
    if port in (80, 443):
        port = None
    return (parsed.hostname or None), port


def _blockers(site, app, probe: Optional[Dict]) -> List[Dict]:
    """Why this site cannot become a network right now (empty = it can)."""
    blockers = []
    path = app.root_path if app else None
    stack = wp_stack_backup.stack_services(path) if path else None
    if not stack:
        return [{'code': 'not_docker',
                 'message': 'Multisite setup supports Docker-stack WordPress sites.'}]
    if site is not None and not site.is_production:
        blockers.append({'code': 'environment',
                         'message': 'Convert the production site; environments are copies of it.'})
    image = (stack.get('wordpress_image') or '').lower()
    if not stack.get('wordpress') or 'fpm' in image or not re.search(
            r'(^|/)(wordpress|serverkit-wp-runtime)(:|$)', image):
        blockers.append({'code': 'unsupported_runtime', 'image': image or None,
                         'message': 'Rewrite rules are installed for the Apache WordPress runtime; '
                                    f'this site runs {image or "an unknown image"}.'})
    if not stack.get('db'):
        blockers.append({'code': 'no_db_service',
                         'message': 'This stack has no database service, so the required backup cannot run.'})
    if probe is None:
        blockers.append({'code': 'unreachable',
                         'message': 'WordPress did not answer through WP-CLI. Start the site and retry.'})
        return blockers
    host, port = _url_host(probe.get('siteurl'))
    if not host:
        blockers.append({'code': 'no_site_url',
                         'message': 'WordPress has no valid site URL.'})
    elif port:
        blockers.append({'code': 'port_in_url',
                         'message': f"The site URL {probe.get('siteurl')} has a port. WordPress networks "
                                    'cannot use ports; give the site a domain first.'})
    return blockers


def status(site, app) -> Dict:
    """Network state for the Multisite panel."""
    probe = _probe(app.root_path) if app and app.root_path else None
    state = probe.get('multisite') if probe else None
    body = {
        'success': True,
        'multisite': bool(state) if probe else None,
        'mode': None,
        'network_domain': None,
        'site_url': probe.get('siteurl') if probe else None,
        'modes': list(MODES),
        'available_modes': list(AVAILABLE_MODES),
        'blockers': [],
        'leftover_tables': [],
        'can_enable': False,
    }
    if probe and state:
        body['mode'] = 'subdomain' if probe.get('subdomain') else 'subdirectory'
        body['network_domain'] = probe.get('domain')
    elif probe is None and site is not None and site.multisite:
        # WordPress did not answer; report what we last knew.
        body['multisite'] = True
    if not body['multisite']:
        body['leftover_tables'] = _leftover_tables(probe)
        body['blockers'] = _blockers(site, app, probe)
        body['can_enable'] = probe is not None and not body['blockers']
    _sync_flag(site, body['multisite'])
    return body


def _sync_flag(site, state: Optional[bool]):
    if site is None or state is None or bool(site.multisite) == bool(state):
        return
    from app import db
    site.multisite = bool(state)
    db.session.commit()


def enable(site, app, mode: str = 'subdirectory') -> Dict:
    """Convert a single site into a multisite network.

    Order: preflight, a mandatory backup through the WP backup path, keep
    copies of wp-config.php and .htaccess, ``wp core multisite-convert``,
    install the rewrite block, verify. A failure after the conversion rolls
    the database and both files back.
    """
    if mode not in MODES:
        return {'success': False, 'error': 'Choose a network type: subdirectory or subdomain'}
    if mode not in AVAILABLE_MODES:
        return {'success': False, 'code': 'mode_unavailable',
                'error': 'Subdomain networks need wildcard DNS and a wildcard nginx name, which '
                         'ServerKit cannot set up yet. Use subdirectories for now.'}
    if not app or not app.root_path:
        return {'success': False, 'error': 'Site has no application/root path'}
    if not _convert_lock.acquire(blocking=False):
        return {'success': False, 'code': 'busy',
                'error': 'A multisite conversion is already running; retry when it finishes'}
    try:
        return _enable(site, app, mode)
    finally:
        _convert_lock.release()


def _enable(site, app, mode: str) -> Dict:
    path = app.root_path
    probe = _probe(path)
    if probe and probe.get('multisite'):
        _sync_flag(site, True)
        return {'success': False, 'code': 'already_network', 'error': 'This site is already a multisite network'}
    blockers = _blockers(site, app, probe)
    if blockers:
        return {'success': False, 'code': blockers[0]['code'],
                'error': blockers[0]['message'], 'blockers': blockers}

    # 1) Mandatory backup, the rollback point. No backup, no conversion.
    backup = WordPressService.backup_wordpress(path, include_db=True)
    if not backup.get('success'):
        return {'success': False, 'code': 'backup_failed',
                'error': f"Backup failed, so multisite was not enabled: {backup.get('error')}"}

    # 2) Keep wp-config.php and .htaccess, read through PHP so nothing is
    #    left in the web root for Apache to serve.
    config_path = _config_path(path)
    htaccess_path = (probe.get('abspath') or '/var/www/html/').rstrip('/') + '/.htaccess'
    if not config_path:
        return _fail(path, backup, None, probe, 'Could not locate wp-config.php', rolled=False)
    saved = _read_files(path, [config_path, htaccess_path])
    if saved is None or saved.get(config_path) is None:
        return _fail(path, backup, None, probe, 'Could not read wp-config.php', rolled=False)

    baseline = _http_status(path, probe)

    # A restored pre-convert backup brings wp-config.php back but leaves the
    # earlier network's tables (a dump never drops tables it does not hold).
    # WP-CLI then stops at "The network already exists" without writing the
    # constants, so clear them; the backup just taken still has them.
    leftovers = _leftover_tables(probe)
    if leftovers and not _drop_tables(path, leftovers):
        return _fail(path, backup, saved, probe,
                     'Could not remove the tables left by an earlier network')

    # 3) Convert. Only the subdirectory mode reaches here (see enable()).
    convert = WordPressService.wp_cli(path, ['core', 'multisite-convert', '--base=/'], timeout=300)
    output = (convert.get('output') or '') + (convert.get('error') or '')
    if not convert.get('success'):
        return _fail(path, backup, saved, probe,
                     f"wp core multisite-convert failed: {convert.get('error') or output.strip()}")
    if 'could not be written' in output:
        return _fail(path, backup, saved, probe,
                     'WordPress could not write the multisite constants to wp-config.php')

    # 4) The Apache rewrite block for a subdirectory network.
    rules = _install_htaccess(path, htaccess_path, SUBDIRECTORY_HTACCESS)
    if not rules.get('success'):
        return _fail(path, backup, saved, probe,
                     f"Could not install the multisite rewrite rules: {rules.get('error')}")

    # 5) Verify: WordPress reports a network, lists its main site, and the
    #    front page still answers if it answered before.
    after = _probe(path)
    sites = list_sites(app)
    if not after or not after.get('multisite') or not sites.get('success') or not sites.get('sites'):
        return _fail(path, backup, saved, probe, 'WordPress did not come back as a working network')
    if baseline and _healthy(baseline) and not _healthy(_http_status(path, after)):
        return _fail(path, backup, saved, probe, 'The site stopped answering after the conversion')

    _sync_flag(site, True)
    message = 'Multisite enabled. This site is now the main site of a subdirectory network.'
    if leftovers:
        message += (f' Removed {len(leftovers)} tables left by an earlier network; '
                    f"backup {backup.get('backup_name')} still has them.")
    return {
        'success': True,
        'message': message,
        'cleared_tables': leftovers,
        'mode': mode,
        'network_domain': after.get('domain'),
        'backup': backup.get('backup_name'),
        'sites': sites.get('sites'),
    }


def _config_path(path: str) -> Optional[str]:
    result = WordPressService.wp_cli(path, ['config', 'path'])
    value = (result.get('output') or '').strip().splitlines()
    return value[-1].strip() if result.get('success') and value else None


def _read_files(path: str, paths: List[str]) -> Optional[Dict]:
    """{path: base64 contents or None when missing}, read without loading
    WordPress."""
    php = (
        '$out = array();'
        'foreach (' + _php_data(paths) + ' as $p) {'
        '  $out[$p] = is_file($p) ? base64_encode(file_get_contents($p)) : null;'
        '}'
        'echo "SKFILES" . json_encode($out);'
    )
    result = WordPressService.wp_cli(path, ['eval', '--skip-wordpress', php])
    output = result.get('output') or ''
    marker = output.rfind('SKFILES')
    if not result.get('success') or marker < 0:
        return None
    try:
        return json.loads(output[marker + len('SKFILES'):].strip())
    except ValueError:
        return None


def _write_files(path: str, files: Dict) -> bool:
    """Put files back from :func:`_read_files`; a None entry deletes the file.
    Runs without loading WordPress, so it works on a half-converted site."""
    php = (
        '$ok = true;'
        'foreach (' + _php_data(files) + ' as $p => $b) {'
        '  if ($b === null) { if (is_file($p)) { $ok = unlink($p) && $ok; } continue; }'
        '  $ok = (file_put_contents($p, base64_decode($b)) !== false) && $ok;'
        '}'
        'echo $ok ? "SKWRITE:ok" : "SKWRITE:fail";'
    )
    result = WordPressService.wp_cli(path, ['eval', '--skip-wordpress', php])
    return bool(result.get('success')) and 'SKWRITE:ok' in (result.get('output') or '')


def _install_htaccess(path: str, htaccess_path: str, lines: List[str]) -> Dict:
    """Replace the ``# BEGIN WordPress`` block with ``lines`` and keep every
    other block (security rules, cache plugins) as it is."""
    php = (
        "require_once ABSPATH . 'wp-admin/includes/misc.php';"
        'echo insert_with_markers(' + _php_data(htaccess_path) + ", 'WordPress', "
        + _php_data(lines) + ') ? "SKHTACCESS:ok" : "SKHTACCESS:fail";'
    )
    result = WordPressService.wp_cli(path, ['eval', '--skip-plugins', '--skip-themes', php])
    if result.get('success') and 'SKHTACCESS:ok' in (result.get('output') or ''):
        return {'success': True}
    return {'success': False, 'error': result.get('error') or 'insert_with_markers failed'}


def _http_status(path: str, probe: Optional[Dict]) -> Optional[str]:
    """HTTP status of the front page, asked from inside the WordPress
    container with the site's Host header; None when it cannot be asked."""
    host, _ = _url_host((probe or {}).get('siteurl'))
    stack = wp_stack_backup.stack_services(path)
    if not host or not stack or not stack.get('wordpress'):
        return None
    from app.services.docker_service import DockerService
    cmd = DockerService._compose_cmd_with_overlay(path) + [
        'exec', '-T', stack['wordpress'], 'curl', '-sS', '--max-time', '20',
        '-o', '/dev/null', '-w', '%{http_code}', '-H', f'Host: {host}', 'http://127.0.0.1/']
    result = DockerService.run_compose(cmd, cwd=path, timeout=60)
    code = (result.get('output') or '').strip()
    return code if result.get('success') and re.fullmatch(r'\d{3}', code) else None


def _healthy(code: Optional[str]) -> bool:
    return bool(code) and code[0] in '23'


def _fail(path, backup, saved, probe, error, rolled=True) -> Dict:
    """Report a failed conversion, rolling back first when it got far enough
    to change anything."""
    body = {'success': False, 'code': 'convert_failed', 'error': error,
            'backup': backup.get('backup_name')}
    if not rolled:
        return body
    rollback = _rollback(path, backup, saved, probe)
    body['rolled_back'] = rollback['success']
    if rollback['success']:
        body['error'] = f'{error}. The site was rolled back to a single site.'
    else:
        body['error'] = (f"{error}. Rollback failed ({rollback['error']}); restore backup "
                         f"{backup.get('backup_name')} from the Backups tab.")
    return body


def _leftover_tables(probe: Optional[Dict]) -> List[str]:
    """Tables an earlier network left in a single-site database: the global
    network tables plus the per-site ``<prefix><n>_*`` tables."""
    if not probe or probe.get('multisite'):
        return []
    prefix = probe.get('prefix') or ''
    tables = [prefix + n for n in (probe.get('network_tables') or [])] if prefix else []
    return tables + list(probe.get('site_tables') or [])


def _drop_tables(path: str, tables: List[str]) -> bool:
    php = (
        'global $wpdb;'
        'foreach (' + _php_data(tables) + ' as $n) {'
        '  $wpdb->query("DROP TABLE IF EXISTS `" . esc_sql($n) . "`");'
        '}'
        'echo "SKCLEAR:ok";'
    )
    result = WordPressService.wp_cli(path, ['eval', '--skip-plugins', '--skip-themes', php])
    return bool(result.get('success')) and 'SKCLEAR:ok' in (result.get('output') or '')


def _rollback(path, backup, saved, probe) -> Dict:
    """The saved files, then the database from the pre-convert backup, then
    drop the network tables the conversion created."""
    problems = []
    if saved and not _write_files(path, saved):
        problems.append('could not restore wp-config.php/.htaccess')
    dump = os.path.join(backup.get('backup_path') or '', 'database.sql')
    db = WordPressService.restore_database_dump(path, dump)
    if not db.get('success'):
        problems.append(f"database restore failed: {db.get('error')}")
    created = [t for t in NETWORK_TABLES if t not in ((probe or {}).get('network_tables') or [])]
    if created and not problems:
        php = (
            'global $wpdb;'
            'foreach (' + _php_data(created) + ' as $n) {'
            '  $wpdb->query("DROP TABLE IF EXISTS `" . esc_sql($wpdb->base_prefix . $n) . "`");'
            '}'
            'echo "SKDROP:ok";'
        )
        dropped = WordPressService.wp_cli(path, ['eval', '--skip-plugins', '--skip-themes', php])
        if not dropped.get('success'):
            problems.append('left the empty network tables in place')
    state = WordPressService.multisite_state(path)
    if state is not False:
        problems.append('WordPress still does not report a single site')
    return {'success': not problems, 'error': '; '.join(problems) or None}


# --------------------------------------------------------------------------- #
# Network sites
# --------------------------------------------------------------------------- #

SITE_FIELDS = 'blog_id,url,domain,path,registered,last_updated,public,archived,deleted,spam'


def list_sites(app) -> Dict:
    """Sites of the network (``wp site list``)."""
    if not app or not app.root_path:
        return {'success': False, 'error': 'Site has no application/root path'}
    result = WordPressService.wp_cli(app.root_path, ['site', 'list', f'--fields={SITE_FIELDS}',
                                                     '--format=json'])
    if not result.get('success'):
        return {'success': False, 'error': result.get('error') or 'Could not list network sites'}
    try:
        rows = json.loads(result.get('output') or '[]')
    except ValueError:
        return {'success': False, 'error': 'WP-CLI returned an unreadable site list'}
    sites = []
    for row in rows if isinstance(rows, list) else []:
        sites.append({
            'blog_id': int(row.get('blog_id') or 0),
            'url': row.get('url'),
            'domain': row.get('domain'),
            'path': row.get('path'),
            'registered': row.get('registered'),
            'last_updated': row.get('last_updated'),
            'public': str(row.get('public')) == '1',
            'archived': str(row.get('archived')) == '1',
            'deleted': str(row.get('deleted')) == '1',
            'spam': str(row.get('spam')) == '1',
            'main': int(row.get('blog_id') or 0) == 1,
        })
    return {'success': True, 'sites': sites}


def validate_new_site(slug, title, email) -> Optional[str]:
    """Error message for a bad create-site request, or None."""
    slug = (slug or '').strip()
    if not SLUG_RE.match(slug):
        return 'Use a site address of lowercase letters, numbers and hyphens (up to 63)'
    if slug in RESERVED_SLUGS:
        return f'"{slug}" is reserved by WordPress; choose another address'
    title = (title or '').strip()
    if not title or len(title) > 200 or any(c in title for c in '\r\n'):
        return 'Give the site a title (up to 200 characters, one line)'
    if email and not EMAIL_RE.match(email.strip()):
        return 'Enter a valid admin email, or leave it empty'
    return None


def create_site(app, slug: str, title: str, email: str = None) -> Dict:
    """Add a site to the network (``wp site create``). Without an email the
    network's super admin owns it."""
    error = validate_new_site(slug, title, email)
    if error:
        return {'success': False, 'error': error}
    if not WordPressService.is_multisite(app.root_path):
        return {'success': False, 'error': 'Enable multisite on this site first'}
    cmd = ['site', 'create', f'--slug={slug.strip()}', f'--title={title.strip()}', '--porcelain']
    if email and email.strip():
        cmd.append(f'--email={email.strip()}')
    result = WordPressService.wp_cli(app.root_path, cmd, timeout=120)
    if not result.get('success'):
        message = (result.get('error') or 'Could not create the site').strip()
        return {'success': False, 'error': message.replace('Error: ', '', 1)}
    blog_id = (result.get('output') or '').strip().splitlines()[-1:] or ['']
    try:
        blog_id = int(blog_id[0])
    except ValueError:
        blog_id = None
    sites = list_sites(app)
    created = next((s for s in sites.get('sites') or [] if s['blog_id'] == blog_id), None)
    return {'success': True, 'message': 'Site added to the network', 'blog_id': blog_id,
            'site': created, 'sites': sites.get('sites')}
