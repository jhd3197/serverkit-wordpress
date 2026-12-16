"""WordPress Multisite: turn a site into a network and manage its sites.

Issue 286 (plan 94). Subdirectory networks (``example.com/blog2/``) need no
DNS, nginx or certificate change: host nginx proxies every path of the site's
host to the container, and the Apache runtime reads the multisite rewrite
block from ``.htaccess``.

Subdomain networks (``blog2.example.com``) also need every ``<slug>.<host>``
to reach the site. Before converting, ServerKit makes sure a ``*.<host>`` DNS
record answers (creating it through a connected DNS provider when one manages
the zone), issues a ``<host>`` + ``*.<host>`` certificate over DNS-01 when the
site serves HTTPS, and records the network on the site so core's vhost
renderer adds ``*.<host>`` to ``server_name`` on every rebuild
(``SiteDomainService._network_wildcard``). What ServerKit cannot do itself,
such as a DNS record at a provider it is not connected to, is reported as a
blocker with the exact record to add.

Everything runs through the Docker-aware WP-CLI bridge
(``WordPressService.wp_cli``).
"""
import base64
import json
import os
import re
import socket
import threading
import uuid
from typing import Dict, List, Optional
from urllib.parse import urlparse

from .wordpress_service import WordPressService
from . import wp_stack_backup

MODES = ('subdirectory', 'subdomain')
AVAILABLE_MODES = MODES

# WordPress refuses these as subdirectory site names
# (get_subdirectory_reserved_names()).
RESERVED_SLUGS = frozenset({
    'page', 'comments', 'blog', 'files', 'feed', 'wp-admin', 'wp-content',
    'wp-includes', 'wp-json', 'embed',
})
# WordPress refuses these as subdomain site names (the network's default
# illegal_names option).
ILLEGAL_SUBDOMAINS = frozenset({
    'www', 'web', 'root', 'admin', 'main', 'invite', 'administrator', 'files',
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

# The rewrite block WordPress gives for a subdomain network on Apache.
SUBDOMAIN_HTACCESS = [
    'RewriteEngine On',
    'RewriteRule .* - [E=HTTP_AUTHORIZATION:%{HTTP:Authorization}]',
    'RewriteBase /',
    r'RewriteRule ^index\.php$ - [L]',
    '',
    '# add a trailing slash to /wp-admin',
    'RewriteRule ^wp-admin$ wp-admin/ [R=301,L]',
    '',
    'RewriteCond %{REQUEST_FILENAME} -f [OR]',
    'RewriteCond %{REQUEST_FILENAME} -d',
    'RewriteRule ^ - [L]',
    'RewriteRule ^(wp-(content|admin|includes).*) $1 [L]',
    r'RewriteRule ^(.*\.php)$ $1 [L]',
    'RewriteRule . index.php [L]',
]

IP_RE = re.compile(r'^[0-9.]+$|:')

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
        'subdomain': None,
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
        if body['can_enable']:
            body['subdomain'] = subdomain_plan(app, probe)
    _sync_flag(site, body['multisite'], body['mode'], body['network_domain'])
    return body


def _sync_flag(site, state: Optional[bool], mode: Optional[str] = None,
               domain: Optional[str] = None):
    """Keep the site row in step with what WordPress reports. The network
    type and domain drive the vhost's ``*.<host>`` name, so a network that
    is gone clears them too."""
    if site is None or state is None:
        return
    changed = bool(site.multisite) != bool(state)
    site.multisite = bool(state)
    if state and mode and (site.multisite_mode, site.network_domain) != (mode, domain or site.network_domain):
        site.multisite_mode = mode
        site.network_domain = domain or site.network_domain
        changed = True
    if not state and (site.multisite_mode or site.network_domain):
        site.multisite_mode = None
        site.network_domain = None
        changed = True
    if changed:
        from app import db
        db.session.commit()


# --------------------------------------------------------------------------- #
# Subdomain networks: DNS, certificate and web server name
# --------------------------------------------------------------------------- #

def _resolve(name: str) -> set:
    try:
        return {info[4][0] for info in socket.getaddrinfo(name, None)}
    except (OSError, UnicodeError):
        return set()


def _wildcard_resolves(host: str) -> bool:
    """Whether a name nobody created under ``host`` resolves to the host's
    own address or this server's, i.e. ``*.<host>`` already answers."""
    found = _resolve(f'sk-{uuid.uuid4().hex[:12]}.{host}')
    if not found:
        return False
    from app.services.site_domain_service import SiteDomainService
    target = _resolve(host)
    ip = SiteDomainService.server_ip()
    if ip:
        target.add(ip)
    return bool(found & target)


def _zone_provider(host: str):
    """``(DNSProviderConfig, zone)`` of the connected provider managing
    ``host``, or ``(None, None)``."""
    try:
        from app.services.dns_provider_service import DNSProviderService
        return DNSProviderService.find_zone_for_domain(host)
    except Exception:
        return None, None


def _host_domain(app, host: str):
    from app.models.domain import Domain
    return Domain.query_active().filter_by(application_id=app.id, name=host).first()


def subdomain_plan(app, probe: Optional[Dict]) -> Dict:
    """What a subdomain network on this site needs: what is already in
    place, what ServerKit sets up itself, and what blocks it."""
    plan = {'host': None, 'dns': None, 'https': None, 'blockers': []}
    if not probe:
        return plan
    host, port = _url_host(probe.get('siteurl'))
    if not host or port:
        return plan   # the general blockers already say why
    plan['host'] = host
    blockers = plan['blockers']
    if IP_RE.search(host) or '.' not in host:
        blockers.append({'code': 'subdomain_ip_host', 'host': host,
                         'message': f'{host} cannot have subdomains. Give the site a domain name, '
                                    'or use subdirectories.'})
        return plan
    if _host_domain(app, host) is None:
        blockers.append({'code': 'subdomain_not_published', 'host': host,
                         'message': f'{host} is not one of this site\'s domains in ServerKit, so its web '
                                    f'server cannot answer *.{host}. Add {host} on the Domains tab first.'})
        return plan

    from app.services.site_domain_service import SiteDomainService
    from app.services.sites_https_service import SitesHttpsService
    config, _zone = _zone_provider(host)
    provider = config.name if config else None
    ip = SiteDomainService.server_ip()
    resolves = _wildcard_resolves(host)
    record = {'type': 'A', 'name': f'*.{host}', 'value': ip}
    auto_dns = not resolves and bool(config) and bool(ip)
    plan['dns'] = {'record': record, 'resolves': resolves, 'auto': auto_dns, 'provider': provider}
    if not resolves and not auto_dns:
        target = ip or 'this server\'s public IP'
        blockers.append({'code': 'subdomain_dns', 'host': host, 'record': record,
                         'message': f'Add the DNS record *.{host} (A, {target}) at your DNS provider, '
                                    'or connect that provider in Settings so ServerKit can add it, '
                                    'then check again.'})

    https = (urlparse(probe.get('siteurl') or '').scheme == 'https')
    covered = SiteDomainService.covering_base(host) == host and SiteDomainService.https_enabled(host)
    can_issue = bool(config) and config.provider in SitesHttpsService.WILDCARD_PROVIDERS
    plan['https'] = {'needed': https, 'covered': covered,
                     'auto': https and not covered and can_issue, 'provider': provider}
    if https and not covered and not can_issue:
        blockers.append({'code': 'subdomain_cert', 'host': host,
                         'message': f'Network sites need a certificate for *.{host}, which Let\'s Encrypt '
                                    f'issues only over DNS. Connect Cloudflare or Route 53 for {host} '
                                    'in Settings, then check again.'})
    return plan


def _prepare_subdomain(site, app, plan: Dict) -> Dict:
    """Make ``*.<host>`` reach the site before WordPress is converted: the
    DNS record, the certificate, then the vhost. Returns ``undo``, which puts
    the site row and vhost back; a record or certificate it added stays,
    since both are harmless on their own."""
    from app import db
    from app.services.site_domain_service import SiteDomainService
    from app.services.sites_https_service import SitesHttpsService
    host = plan['host']
    notes = []

    if plan['dns'] and plan['dns']['auto']:
        from app.services.dns_provider_service import DNSProviderService
        record = DNSProviderService.ensure_a_record(f'*.{host}', SiteDomainService.server_ip())
        if not record.get('created'):
            reason = record.get('error') or record.get('message') or record.get('reason')
            return {'success': False, 'error': f'Could not add the DNS record *.{host}: {reason}'}
        notes.append(f"Added the DNS record *.{host} at {record.get('provider')}.")

    row = _host_domain(app, host)
    before = (row.ssl_enabled, row.ssl_certificate_path, row.ssl_key_path,
              site.multisite, site.multisite_mode, site.network_domain)

    def undo():
        (row.ssl_enabled, row.ssl_certificate_path, row.ssl_key_path,
         site.multisite, site.multisite_mode, site.network_domain) = before
        db.session.commit()
        SiteDomainService.write_app_vhost(app)

    if plan['https'] and plan['https']['auto']:
        config, _zone = _zone_provider(host)
        cert = SitesHttpsService.issue_wildcard(host, config) if config else {
            'success': False, 'error': 'the DNS provider is no longer connected'}
        if not cert.get('success'):
            return {'success': False, 'error': f"Could not issue the certificate for *.{host}: {cert.get('error')}"}
        row.ssl_enabled = True
        row.ssl_certificate_path = cert.get('certificate_path')
        row.ssl_key_path = cert.get('private_key_path')
        notes.append(f'Issued a certificate for {host} and *.{host}.')

    # Core adds *.<host> only for a site flagged as a network, so the flag
    # goes up before the vhost is written; undo() takes it back.
    site.multisite = True
    site.multisite_mode = 'subdomain'
    site.network_domain = host
    db.session.commit()
    published = SiteDomainService.write_app_vhost(app)
    if published.get('warning') or not published.get('nginx'):
        undo()
        return {'success': False,
                'error': f"Could not add *.{host} to the web server: {published.get('warning') or 'no vhost written'}"}
    return {'success': True, 'notes': notes, 'undo': undo}


def enable(site, app, mode: str = 'subdirectory') -> Dict:
    """Convert a single site into a multisite network.

    Order: preflight, a mandatory backup through the WP backup path, keep
    copies of wp-config.php and .htaccess, ``wp core multisite-convert``,
    install the rewrite block, verify. A failure after the conversion rolls
    the database and both files back.
    """
    if mode not in MODES:
        return {'success': False, 'error': 'Choose a network type: subdirectory or subdomain'}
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
    plan = subdomain_plan(app, probe) if mode == 'subdomain' and not blockers else None
    if plan:
        blockers = plan['blockers']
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

    # Subdomain networks: make *.<host> reach the site first. Nothing in
    # WordPress has changed yet, so a failure here only undoes itself.
    undo, notes = None, []
    if plan:
        prepared = _prepare_subdomain(site, app, plan)
        if not prepared['success']:
            return {'success': False, 'code': 'convert_failed', 'error': prepared['error'],
                    'backup': backup.get('backup_name')}
        undo, notes = prepared['undo'], prepared['notes']

    # A restored pre-convert backup brings wp-config.php back but leaves the
    # earlier network's tables (a dump never drops tables it does not hold).
    # WP-CLI then stops at "The network already exists" without writing the
    # constants, so clear them; the backup just taken still has them.
    leftovers = _leftover_tables(probe)
    if leftovers and not _drop_tables(path, leftovers):
        return _fail(path, backup, saved, probe,
                     'Could not remove the tables left by an earlier network', undo=undo)

    # 3) Convert.
    command = ['core', 'multisite-convert', '--base=/']
    if mode == 'subdomain':
        command.append('--subdomains')
    convert = WordPressService.wp_cli(path, command, timeout=300)
    output = (convert.get('output') or '') + (convert.get('error') or '')
    if not convert.get('success'):
        return _fail(path, backup, saved, probe,
                     f"wp core multisite-convert failed: {convert.get('error') or output.strip()}",
                     undo=undo)
    if 'could not be written' in output:
        return _fail(path, backup, saved, probe,
                     'WordPress could not write the multisite constants to wp-config.php', undo=undo)

    # 4) The Apache rewrite block for this network type.
    block = SUBDOMAIN_HTACCESS if mode == 'subdomain' else SUBDIRECTORY_HTACCESS
    rules = _install_htaccess(path, htaccess_path, block)
    if not rules.get('success'):
        return _fail(path, backup, saved, probe,
                     f"Could not install the multisite rewrite rules: {rules.get('error')}", undo=undo)

    # 5) Verify: WordPress reports a network, lists its main site, and the
    #    front page still answers if it answered before.
    after = _probe(path)
    sites = list_sites(app)
    if not after or not after.get('multisite') or not sites.get('success') or not sites.get('sites'):
        return _fail(path, backup, saved, probe, 'WordPress did not come back as a working network',
                     undo=undo)
    if mode == 'subdomain' and not after.get('subdomain'):
        return _fail(path, backup, saved, probe, 'WordPress did not come back as a subdomain network',
                     undo=undo)
    if baseline and _healthy(baseline) and not _healthy(_http_status(path, after)):
        return _fail(path, backup, saved, probe, 'The site stopped answering after the conversion',
                     undo=undo)

    _sync_flag(site, True, mode, after.get('domain') or (plan or {}).get('host'))
    message = f'Multisite enabled. This site is now the main site of a {mode} network.'
    if plan:
        message += f" New sites get their own address under {plan['host']}."
    if notes:
        message += ' ' + ' '.join(notes)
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


def _fail(path, backup, saved, probe, error, rolled=True, undo=None) -> Dict:
    """Report a failed conversion, rolling back first when it got far enough
    to change anything. ``undo`` takes back the subdomain web server name."""
    body = {'success': False, 'code': 'convert_failed', 'error': error,
            'backup': backup.get('backup_name')}
    if not rolled:
        return body
    rollback = _rollback(path, backup, saved, probe)
    if undo:
        undo()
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


def validate_new_site(slug, title, email, mode: str = 'subdirectory') -> Optional[str]:
    """Error message for a bad create-site request, or None."""
    slug = (slug or '').strip()
    if not SLUG_RE.match(slug):
        return 'Use a site address of lowercase letters, numbers and hyphens (up to 63)'
    if slug in (ILLEGAL_SUBDOMAINS if mode == 'subdomain' else RESERVED_SLUGS):
        return f'"{slug}" is reserved by WordPress; choose another address'
    title = (title or '').strip()
    if not title or len(title) > 200 or any(c in title for c in '\r\n'):
        return 'Give the site a title (up to 200 characters, one line)'
    if email and not EMAIL_RE.match(email.strip()):
        return 'Enter a valid admin email, or leave it empty'
    return None


def create_site(app, slug: str, title: str, email: str = None) -> Dict:
    """Add a site to the network (``wp site create``). Without an email the
    network's super admin owns it. In a subdomain network the site is
    ``<slug>.<network domain>``, which the network's ``*.<host>`` serves."""
    probe = _probe(app.root_path)
    if not probe or not probe.get('multisite'):
        return {'success': False, 'error': 'Enable multisite on this site first'}
    error = validate_new_site(slug, title, email, 'subdomain' if probe.get('subdomain') else 'subdirectory')
    if error:
        return {'success': False, 'error': error}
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
