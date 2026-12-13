"""WordPress Multisite (issue 286, plan 94): detection, the convert flow with
its mandatory backup and rollback, network sites, the Docker-stack backup it
relies on, and route authorization. WP-CLI and Docker are mocked; the real
flow was exercised against a live stack during development."""
# --- standalone-repo harness (plan 52 Phase 5) ------------------------------
# This suite runs inside a ServerKit checkout (symlinked — see
# tests/README.md); _wp_support loads the extension backend from this repo and
# mounts it on each test app.
import os as _os
import sys as _sys

import pytest as _pytest

_sys.path.insert(0, _os.path.dirname(_os.path.realpath(__file__)))
import _wp_support  # noqa: E402

_wp_support.load_ext()


@_pytest.fixture(autouse=True)
def _wp_plugin(app):
    """Mount the extension (row + blueprints + core hooks) on the test app."""
    _wp_support.ensure_plugin(app)
# ----------------------------------------------------------------------------
import base64
import json
import os

import pytest

from app.services import wordpress_bridge

PKG = 'app.plugins.serverkit-wordpress'


def _svc():
    return wordpress_bridge.get('wordpress_service', 'WordPressService')


def _ms():
    import importlib
    return importlib.import_module(f'{PKG}.wp_multisite_service')


def _stack_mod():
    import importlib
    return importlib.import_module(f'{PKG}.wp_stack_backup')


COMPOSE = (
    "services:\n"
    "  wordpress:\n"
    "    image: serverkit-wp-runtime:php8.3-abc\n"
    "    container_name: shop\n"
    "    volumes:\n"
    "      - wordpress_html:/var/www/html\n"
    "  db:\n"
    "    image: mysql:8.4\n"
    "    container_name: shop-db\n"
)


def _stack(tmp_path, compose=COMPOSE):
    (tmp_path / 'docker-compose.yml').write_text(compose)
    return str(tmp_path)


def _seed(app, root_path, *, production=True, multisite=False, owner='testadmin'):
    from app import db
    from app.models import User
    from app.models.application import Application
    from app.models.wordpress_site import WordPressSite
    user = User.query.filter_by(username=owner).first()
    a = Application(name='shop', app_type='docker', status='running',
                    root_path=root_path, user_id=user.id if user else 1, port=8301)
    db.session.add(a)
    db.session.commit()
    site = WordPressSite(application_id=a.id, is_production=production,
                         environment_type='production' if production else 'staging',
                         multisite=multisite)
    db.session.add(site)
    db.session.commit()
    return a, site


def _probe_output(**overrides):
    data = {'multisite': False, 'subdomain': False, 'domain': None,
            'siteurl': 'http://shop.example.com', 'blogname': 'Shop',
            'abspath': '/var/www/html/', 'network_tables': [], 'site_tables': [],
            'prefix': 'wp_'}
    data.update(overrides)
    return 'SKPROBE' + json.dumps(data)


class FakeWp:
    """Dispatches wp_cli calls by command; records every call."""

    def __init__(self, *, multisite=False, convert_ok=True, htaccess_ok=True, sites=None,
                 siteurl='http://shop.example.com', network_tables=None, site_tables=None):
        self.calls = []
        self.network_tables = network_tables or []
        self.site_tables = site_tables or []
        self.multisite = multisite
        self.convert_ok = convert_ok
        self.htaccess_ok = htaccess_ok
        self.siteurl = siteurl
        self.sites = sites if sites is not None else [
            {'blog_id': '1', 'url': 'http://shop.example.com/', 'domain': 'shop.example.com',
             'path': '/', 'public': '1', 'archived': '0', 'deleted': '0', 'spam': '0'}]
        self.written = None

    def __call__(self, cls, path, command, *a, **k):
        self.calls.append(command)
        head = command[:2]
        if command[0] == 'eval':
            code = command[-1]
            if 'SKPROBE' in code:
                return {'success': True, 'output': _probe_output(
                    multisite=self.multisite, siteurl=self.siteurl,
                    domain='shop.example.com' if self.multisite else None,
                    network_tables=self.network_tables,
                    site_tables=[] if self.multisite else self.site_tables)}
            if 'SKFILES' in code:
                return {'success': True, 'output': 'SKFILES' + json.dumps({
                    '/var/www/html/wp-config.php': base64.b64encode(b'<?php // cfg').decode(),
                    '/var/www/html/.htaccess': None})}
            if 'SKWRITE' in code:
                self.written = code
                self.multisite = False
                return {'success': True, 'output': 'SKWRITE:ok'}
            if 'SKHTACCESS' in code:
                return {'success': self.htaccess_ok,
                        'output': 'SKHTACCESS:ok' if self.htaccess_ok else 'SKHTACCESS:fail'}
            if 'SKDROP' in code:
                return {'success': True, 'output': 'SKDROP:ok'}
            if 'SKCLEAR' in code:
                self.cleared = code
                return {'success': True, 'output': 'SKCLEAR:ok'}
            if 'is_multisite()' in code:
                return {'success': True, 'output': 'multisite:1' if self.multisite else 'multisite:0'}
        if head == ['config', 'path']:
            return {'success': True, 'output': '/var/www/html/wp-config.php\n'}
        if head == ['config', 'get']:
            return {'success': True, 'output': 'db' if command[2] == 'DB_HOST' else 'wordpress'}
        if head == ['core', 'multisite-convert']:
            if self.convert_ok:
                self.multisite = True
                return {'success': True, 'output': "Added multisite constants to 'wp-config.php'.\nSuccess: Network installed."}
            return {'success': False, 'error': 'Error: boom'}
        if head == ['site', 'list']:
            return {'success': True, 'output': json.dumps(self.sites if self.multisite else [])}
        if head == ['site', 'create']:
            self.sites.append({'blog_id': '2', 'url': 'http://shop.example.com/news/',
                               'domain': 'shop.example.com', 'path': '/news/', 'public': '1',
                               'archived': '0', 'deleted': '0', 'spam': '0'})
            return {'success': True, 'output': '2\n'}
        return {'success': True, 'output': ''}


@pytest.fixture
def fake_wp(monkeypatch):
    fake = FakeWp()
    monkeypatch.setattr(_svc(), 'wp_cli', classmethod(fake))
    return fake


@pytest.fixture
def quiet_backup(monkeypatch):
    calls = []

    def fake_backup(cls, path, include_db=True):
        calls.append(path)
        return {'success': True, 'backup_name': 'shop_1', 'backup_path': '/backups/shop_1'}
    monkeypatch.setattr(_svc(), 'backup_wordpress', classmethod(fake_backup))
    monkeypatch.setattr(_ms(), '_http_status', lambda path, probe: '200')
    return calls


# ---- detection ---------------------------------------------------------------

@pytest.mark.parametrize('result,expected', [
    ({'success': True, 'output': 'multisite:1'}, True),
    ({'success': True, 'output': 'Notice: x\nmultisite:0'}, False),
    ({'success': False, 'error': 'container not running'}, None),
    ({'success': True, 'output': ''}, None),
])
def test_multisite_state(monkeypatch, result, expected):
    WordPressService = _svc()
    seen = []
    monkeypatch.setattr(WordPressService, 'wp_cli',
                        classmethod(lambda cls, path, cmd, *a, **k: seen.append(cmd) or result))
    assert WordPressService.multisite_state('/srv/x') is expected
    # Never the nonexistent `wp core is-multisite` subcommand.
    assert seen[0][0] == 'eval' and 'is-multisite' not in seen[0]


def test_get_site_keeps_flag_when_wordpress_is_silent(app, tmp_path, monkeypatch):
    WordPressService = _svc()
    _a, site = _seed(app, str(tmp_path), multisite=True)
    monkeypatch.setattr(WordPressService, 'multisite_state', classmethod(lambda cls, p: None))
    monkeypatch.setattr(WordPressService, '_enrich_site_data', classmethod(lambda cls, s, d: d))
    assert WordPressService.get_site(site.id)['site']['multisite'] is True
    assert site.multisite is True

    monkeypatch.setattr(WordPressService, 'multisite_state', classmethod(lambda cls, p: False))
    assert WordPressService.get_site(site.id)['site']['multisite'] is False
    assert site.multisite is False


# ---- preflight ---------------------------------------------------------------

def test_status_blocks_non_docker_site(app, tmp_path, fake_wp):
    a, site = _seed(app, str(tmp_path))
    body = _ms().status(site, a)
    assert body['can_enable'] is False
    assert [b['code'] for b in body['blockers']] == ['not_docker']


def test_status_blocks_url_with_port(app, tmp_path, fake_wp):
    fake_wp.siteurl = 'http://localhost:8301'
    a, site = _seed(app, _stack(tmp_path))
    body = _ms().status(site, a)
    assert 'port_in_url' in [b['code'] for b in body['blockers']]
    assert body['can_enable'] is False


def test_status_blocks_fpm_runtime_and_missing_db(app, tmp_path, fake_wp):
    a, site = _seed(app, _stack(tmp_path, "services:\n  wordpress:\n    image: wordpress:6.7-fpm\n"))
    codes = [b['code'] for b in _ms().status(site, a)['blockers']]
    assert 'unsupported_runtime' in codes and 'no_db_service' in codes


def test_status_blocks_environment_copies(app, tmp_path, fake_wp):
    a, site = _seed(app, _stack(tmp_path), production=False)
    assert 'environment' in [b['code'] for b in _ms().status(site, a)['blockers']]


def test_status_ready_site(app, tmp_path, fake_wp):
    a, site = _seed(app, _stack(tmp_path))
    body = _ms().status(site, a)
    assert body['multisite'] is False and body['blockers'] == [] and body['can_enable'] is True
    assert body['available_modes'] == ['subdirectory']


def test_status_reports_network_and_syncs_flag(app, tmp_path, fake_wp):
    fake_wp.multisite = True
    a, site = _seed(app, _stack(tmp_path))
    body = _ms().status(site, a)
    assert body['multisite'] is True and body['mode'] == 'subdirectory'
    assert body['network_domain'] == 'shop.example.com'
    assert site.multisite is True


# ---- enable ------------------------------------------------------------------

def test_enable_refuses_subdomain_mode(app, tmp_path, fake_wp, quiet_backup):
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdomain')
    assert res['success'] is False and res['code'] == 'mode_unavailable'
    assert quiet_backup == [] and fake_wp.calls == []


def test_enable_rejects_unknown_mode(app, tmp_path, fake_wp, quiet_backup):
    a, site = _seed(app, _stack(tmp_path))
    assert _ms().enable(site, a, 'weird')['success'] is False


def test_enable_subdirectory_happy_path(app, tmp_path, fake_wp, quiet_backup):
    ms = _ms()
    a, site = _seed(app, _stack(tmp_path))
    res = ms.enable(site, a, 'subdirectory')
    assert res['success'] is True, res
    assert res['mode'] == 'subdirectory' and res['backup'] == 'shop_1'
    assert res['cleared_tables'] == []
    assert not any(c[0] == 'eval' and 'SKCLEAR' in c[-1] for c in fake_wp.calls)
    assert site.multisite is True
    # Backup first, then convert without --subdomains.
    assert quiet_backup == [a.root_path]
    convert = next(c for c in fake_wp.calls if c[:2] == ['core', 'multisite-convert'])
    assert '--subdomains' not in convert and '--base=/' in convert
    # The subdirectory rewrite block went through insert_with_markers.
    rules = next(c for c in fake_wp.calls if c[0] == 'eval' and 'SKHTACCESS' in c[-1])
    payload = rules[-1].split("base64_decode('")[2].split("')")[0]
    lines = json.loads(base64.b64decode(payload))
    assert lines == ms.SUBDIRECTORY_HTACCESS
    assert 'RewriteRule ^([_0-9a-zA-Z-]+/)?wp-admin$ $1wp-admin/ [R=301,L]' in lines


def _php_list(code):
    """The base64 JSON list a generated PHP snippet carries."""
    return json.loads(base64.b64decode(code.split("base64_decode('")[1].split("')")[0]))


def test_status_reports_tables_left_by_an_earlier_network(app, tmp_path, fake_wp):
    # A restored pre-convert backup leaves wp_site/wp_blogs and wp_2_* behind.
    fake_wp.network_tables = ['blogs', 'site']
    fake_wp.site_tables = ['wp_2_posts', 'wp_2_options']
    a, site = _seed(app, _stack(tmp_path))
    body = _ms().status(site, a)
    assert body['multisite'] is False and body['can_enable'] is True
    assert body['leftover_tables'] == ['wp_blogs', 'wp_site', 'wp_2_posts', 'wp_2_options']


def test_enable_clears_an_earlier_network_after_the_backup(app, tmp_path, fake_wp, quiet_backup):
    fake_wp.network_tables = ['blogs', 'site']
    fake_wp.site_tables = ['wp_2_posts']
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdirectory')
    assert res['success'] is True, res
    assert res['cleared_tables'] == ['wp_blogs', 'wp_site', 'wp_2_posts']
    assert 'shop_1 still has them' in res['message']
    assert _php_list(fake_wp.cleared) == ['wp_blogs', 'wp_site', 'wp_2_posts']
    # Cleared after the backup and before the conversion.
    order = [i for i, c in enumerate(fake_wp.calls)
             if c[:2] == ['core', 'multisite-convert'] or (c[0] == 'eval' and 'SKCLEAR' in c[-1])]
    assert 'SKCLEAR' in fake_wp.calls[order[0]][-1]


def test_rollback_keeps_the_earlier_network_tables(app, tmp_path, fake_wp, quiet_backup, monkeypatch):
    # They pre-existed, so the rollback (dump re-import) owns them: only
    # tables the conversion itself created are dropped.
    fake_wp.network_tables = ['blogs', 'site']
    fake_wp.convert_ok = False
    monkeypatch.setattr(_svc(), 'restore_database_dump',
                        classmethod(lambda cls, p, sql: {'success': True}))
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdirectory')
    assert res['success'] is False and res['rolled_back'] is True
    drop = next(c for c in fake_wp.calls if c[0] == 'eval' and 'SKDROP' in c[-1])
    dropped = _php_list(drop[-1])
    assert 'blogs' not in dropped and 'site' not in dropped and 'sitemeta' in dropped


def test_enable_aborts_when_backup_fails(app, tmp_path, fake_wp, monkeypatch):
    monkeypatch.setattr(_svc(), 'backup_wordpress',
                        classmethod(lambda cls, p, include_db=True: {'success': False, 'error': 'disk full'}))
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdirectory')
    assert res['success'] is False and res['code'] == 'backup_failed'
    assert 'disk full' in res['error']
    assert not any(c[:2] == ['core', 'multisite-convert'] for c in fake_wp.calls)
    assert site.multisite is False


def test_enable_rolls_back_when_rewrite_rules_fail(app, tmp_path, fake_wp, quiet_backup, monkeypatch):
    fake_wp.htaccess_ok = False
    restored = []
    monkeypatch.setattr(_svc(), 'restore_database_dump',
                        classmethod(lambda cls, p, sql: restored.append(sql) or {'success': True}))
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdirectory')
    assert res['success'] is False and res['rolled_back'] is True
    assert 'rolled back' in res['error']
    assert restored == [os.path.join('/backups/shop_1', 'database.sql')]
    # wp-config.php went back; .htaccess (absent before) is removed.
    assert fake_wp.written is not None
    assert site.multisite is False


def test_enable_rolls_back_when_convert_fails(app, tmp_path, fake_wp, quiet_backup, monkeypatch):
    fake_wp.convert_ok = False
    monkeypatch.setattr(_svc(), 'restore_database_dump',
                        classmethod(lambda cls, p, sql: {'success': True}))
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdirectory')
    assert res['success'] is False and res['code'] == 'convert_failed' and res['rolled_back'] is True


def test_enable_reports_failed_rollback_with_backup_name(app, tmp_path, fake_wp, quiet_backup, monkeypatch):
    fake_wp.htaccess_ok = False
    monkeypatch.setattr(_svc(), 'restore_database_dump',
                        classmethod(lambda cls, p, sql: {'success': False, 'error': 'db gone'}))
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdirectory')
    assert res['rolled_back'] is False and 'shop_1' in res['error']


def test_enable_refuses_existing_network(app, tmp_path, fake_wp, quiet_backup):
    fake_wp.multisite = True
    a, site = _seed(app, _stack(tmp_path))
    res = _ms().enable(site, a, 'subdirectory')
    assert res['code'] == 'already_network' and quiet_backup == []


def test_enable_one_at_a_time(app, tmp_path, fake_wp, quiet_backup):
    ms = _ms()
    a, site = _seed(app, _stack(tmp_path))
    assert ms._convert_lock.acquire(blocking=False)
    try:
        assert ms.enable(site, a, 'subdirectory')['code'] == 'busy'
    finally:
        ms._convert_lock.release()


# ---- network sites -------------------------------------------------------------

@pytest.mark.parametrize('slug,title,email,fragment', [
    ('Blog Two', 'x', None, 'lowercase'),
    ('-bad', 'x', None, 'lowercase'),
    ('wp-admin', 'x', None, 'reserved'),
    ('blog', 'x', None, 'reserved'),
    ('news', '', None, 'title'),
    ('news', 'a\nb', None, 'title'),
    ('news', 'News', 'not-an-email', 'email'),
])
def test_validate_new_site(slug, title, email, fragment):
    assert fragment in _ms().validate_new_site(slug, title, email).lower()


def test_create_site_requires_network(app, tmp_path, fake_wp):
    a, _site = _seed(app, _stack(tmp_path))
    res = _ms().create_site(a, 'news', 'News Desk')
    assert res['success'] is False and 'enable multisite' in res['error'].lower()


def test_create_site_runs_wp_site_create(app, tmp_path, fake_wp):
    fake_wp.multisite = True
    a, _site = _seed(app, _stack(tmp_path))
    res = _ms().create_site(a, 'news', 'News Desk', '')
    assert res['success'] is True and res['blog_id'] == 2
    assert res['site']['url'] == 'http://shop.example.com/news/'
    cmd = next(c for c in fake_wp.calls if c[:2] == ['site', 'create'])
    assert '--slug=news' in cmd and '--title=News Desk' in cmd and '--porcelain' in cmd
    assert not any(part.startswith('--email') for part in cmd)


def test_list_sites_parses_flags(app, tmp_path, fake_wp):
    fake_wp.multisite = True
    a, _site = _seed(app, _stack(tmp_path))
    res = _ms().list_sites(a)
    assert res['success'] is True
    assert res['sites'][0] == {
        'blog_id': 1, 'url': 'http://shop.example.com/', 'domain': 'shop.example.com', 'path': '/',
        'registered': None, 'last_updated': None, 'public': True, 'archived': False,
        'deleted': False, 'spam': False, 'main': True}


# ---- URL-change guard ----------------------------------------------------------

def test_url_change_refused_on_network(app, tmp_path, fake_wp, monkeypatch):
    fake_wp.multisite = True
    a, _site = _seed(app, _stack(tmp_path))
    backups = []
    monkeypatch.setattr(_svc(), 'backup_wordpress',
                        classmethod(lambda cls, p, include_db=True: backups.append(p) or {'success': True}))
    for res in (_svc().preview_url_change(a, 'http://new.example.com'),
                _svc().change_site_url(a, 'http://new.example.com')):
        assert res['success'] is False and 'multisite network' in res['error']
    assert backups == []


# ---- Docker-stack backup -------------------------------------------------------

def test_stack_services_finds_services(tmp_path):
    stack = _stack_mod().stack_services(_stack(tmp_path))
    assert stack['wordpress'] == 'wordpress' and stack['db'] == 'db'
    assert stack['db_names'] == ['db', 'shop-db']


def test_stack_services_by_image_and_absent(tmp_path):
    mod = _stack_mod()
    path = _stack(tmp_path, "services:\n  site:\n    image: wordpress:6.7-apache\n"
                            "  database:\n    image: mariadb:11\n")
    stack = mod.stack_services(path)
    assert stack['wordpress'] == 'site' and stack['db'] == 'database'
    assert mod.stack_services(str(tmp_path / 'nowhere')) is None


def test_dump_and_docroot_commands(tmp_path, monkeypatch):
    mod = _stack_mod()
    path = _stack(tmp_path)
    monkeypatch.setattr(mod, '_compose', lambda p: ['docker', 'compose'])
    seen = []
    monkeypatch.setattr(mod, '_stream_to_file',
                        lambda cmd, dest, cwd, timeout=0: seen.append((cmd, dest)) or {'success': True, 'error': None})
    assert mod.dump_database(path, '/b/database.sql', db_name='wordpress')['success']
    assert mod.archive_docroot(path, '/b/html.tar.gz')['success']
    dump_cmd, dest = seen[0]
    assert dump_cmd[:6] == ['docker', 'compose', 'exec', '-T', 'db', 'sh']
    assert dump_cmd[-1] == 'wordpress' and dest == '/b/database.sql'
    # Credentials come from the db container's own env, never the argv.
    assert '${MYSQL_ROOT_PASSWORD' in mod.DUMP_SCRIPT and 'MYSQL_PWD="$p"' in mod.DUMP_SCRIPT
    assert seen[1][0][2:] == ['exec', '-T', 'wordpress', 'tar', '-czf', '-', '-C', '/var/www/html', '.']


def test_dump_without_db_service(tmp_path):
    path = _stack(tmp_path, "services:\n  wordpress:\n    image: wordpress:6.7-apache\n")
    res = _stack_mod().dump_database(path, '/b/database.sql')
    assert res['success'] is False and 'external database' in res['error']


def _patch_host_backup(monkeypatch, tmp_path):
    WordPressService = _svc()
    import importlib
    ws_mod = importlib.import_module(f'{PKG}.wordpress_service')
    monkeypatch.setattr(WordPressService, 'BACKUP_DIR', str(tmp_path / 'backups'))
    removed = []

    class Done:
        returncode = 0
        stderr = ''

    def fake_priv(cmd, **kw):
        if cmd[:2] == ['mkdir', '-p']:
            os.makedirs(cmd[2], exist_ok=True)
        if cmd[:2] == ['rm', '-rf']:
            removed.append(cmd[2])
        return Done()
    monkeypatch.setattr(ws_mod, 'run_privileged', fake_priv)
    return removed


def test_backup_wordpress_reads_docker_stack(tmp_path, fake_wp, monkeypatch):
    mod = _stack_mod()
    removed = _patch_host_backup(monkeypatch, tmp_path)
    site = tmp_path / 'site'
    site.mkdir()
    path = _stack(site)
    calls = []
    monkeypatch.setattr(mod, 'archive_docroot',
                        lambda p, dest, stack=None: calls.append(('docroot', dest)) or {'success': True, 'error': None})
    monkeypatch.setattr(mod, 'dump_database',
                        lambda p, dest, db_name=None, stack=None: calls.append(('db', dest, db_name)) or {'success': True, 'error': None})
    res = _svc().backup_wordpress(path)
    assert res['success'] is True, res
    assert [c[0] for c in calls] == ['docroot', 'db']
    assert calls[1][1].endswith('database.sql') and calls[1][2] == 'wordpress'
    # Never the in-container `wp db export` (no mysqldump in the WP image).
    assert not any(c[:2] == ['db', 'export'] for c in fake_wp.calls)
    assert removed == []


def test_backup_wordpress_fails_cleanly_when_dump_fails(tmp_path, fake_wp, monkeypatch):
    mod = _stack_mod()
    removed = _patch_host_backup(monkeypatch, tmp_path)
    site = tmp_path / 'site'
    site.mkdir()
    path = _stack(site)
    monkeypatch.setattr(mod, 'archive_docroot', lambda p, dest, stack=None: {'success': True, 'error': None})
    monkeypatch.setattr(mod, 'dump_database',
                        lambda p, dest, db_name=None, stack=None: {'success': False, 'error': 'access denied'})
    res = _svc().backup_wordpress(path)
    assert res['success'] is False and 'access denied' in res['error']
    assert len(removed) == 1


def test_backup_refuses_database_outside_stack(tmp_path, monkeypatch):
    mod = _stack_mod()
    _patch_host_backup(monkeypatch, tmp_path)
    site = tmp_path / 'site'
    site.mkdir()
    path = _stack(site)
    monkeypatch.setattr(_svc(), 'wp_cli', classmethod(
        lambda cls, p, cmd, *a, **k: {'success': True,
                                      'output': 'rds.example.com:3306' if cmd[-1] == 'DB_HOST' else 'wp'}))
    monkeypatch.setattr(mod, 'archive_docroot', lambda p, dest, stack=None: {'success': True, 'error': None})
    dumped = []
    monkeypatch.setattr(mod, 'dump_database', lambda *a, **k: dumped.append(a) or {'success': True})
    res = _svc().backup_wordpress(path)
    assert res['success'] is False and 'outside this stack' in res['error']
    assert dumped == []


def test_restore_backup_docker_keeps_compose_folder(tmp_path, fake_wp, monkeypatch):
    mod = _stack_mod()
    removed = _patch_host_backup(monkeypatch, tmp_path)
    site = tmp_path / 'site'
    site.mkdir()
    path = _stack(site)
    backup = tmp_path / 'backups' / 'shop_1'
    backup.mkdir(parents=True)
    (backup / 'html.tar.gz').write_bytes(b'x')
    (backup / 'database.sql').write_text('--')
    steps = []
    monkeypatch.setattr(mod, 'restore_docroot',
                        lambda p, src, stack=None: steps.append(('docroot', src)) or {'success': True, 'error': None})
    monkeypatch.setattr(mod, 'import_database',
                        lambda p, src, db_name=None, stack=None: steps.append(('db', src)) or {'success': True, 'error': None})
    res = _svc().restore_backup('shop_1', path)
    assert res['success'] is True, res
    assert [s[0] for s in steps] == ['docroot', 'db']
    assert removed == [] and os.path.exists(os.path.join(path, 'docker-compose.yml'))


def test_core_hook_database_restore_is_docker_aware(app, tmp_path, monkeypatch):
    import importlib
    hooks = importlib.import_module(f'{PKG}.core_hooks')
    backup = tmp_path / 'run'
    backup.mkdir()
    (backup / 'database.sql').write_text('--')
    seen = []
    monkeypatch.setattr(_svc(), 'restore_database_dump',
                        classmethod(lambda cls, root, sql: seen.append((root, sql)) or {'success': True}))

    class Run:
        storage_path = str(backup)

        def get_metadata(self):
            return {}
    hooks._backup_restore(None, {'root_path': '/srv/shop'}, Run(), {'scope': 'database'})
    assert seen == [('/srv/shop', str(backup / 'database.sql'))]


# ---- routes --------------------------------------------------------------------

def test_routes_authorization(app, client, auth_headers, viewer_headers, tmp_path, fake_wp, monkeypatch):
    a, site = _seed(app, _stack(tmp_path))
    base = f'/api/v1/wordpress/sites/{site.id}/multisite'
    enabled = []
    monkeypatch.setattr(_ms(), 'enable',
                        lambda s, ap, mode: enabled.append(mode) or {'success': True, 'mode': mode})

    assert client.get(base, headers=auth_headers).status_code == 200
    assert client.get(base, headers=viewer_headers).status_code == 403
    assert client.post(base, json={'mode': 'subdirectory'}, headers=viewer_headers).status_code == 403
    assert client.post(f'{base}/sites', json={'slug': 'news', 'title': 'N'},
                       headers=viewer_headers).status_code == 403
    assert enabled == []

    res = client.post(base, json={'mode': 'subdirectory'}, headers=auth_headers)
    assert res.status_code == 200 and enabled == ['subdirectory']
    assert client.get('/api/v1/wordpress/sites/987654/multisite', headers=auth_headers).status_code == 404


def test_routes_status_codes(app, client, auth_headers, tmp_path, fake_wp, quiet_backup):
    a, site = _seed(app, _stack(tmp_path))
    base = f'/api/v1/wordpress/sites/{site.id}/multisite'
    body = client.get(base, headers=auth_headers).get_json()
    assert body['can_enable'] is True
    assert client.post(base, json={'mode': 'subdomain'}, headers=auth_headers).status_code == 400

    res = client.post(base, json={}, headers=auth_headers)
    assert res.status_code == 200 and res.get_json()['mode'] == 'subdirectory'
    assert client.post(base, json={}, headers=auth_headers).status_code == 409   # already a network

    listed = client.get(f'{base}/sites', headers=auth_headers).get_json()
    assert [s['blog_id'] for s in listed['sites']] == [1]
    created = client.post(f'{base}/sites', json={'slug': 'news', 'title': 'News Desk'}, headers=auth_headers)
    assert created.status_code == 201 and created.get_json()['blog_id'] == 2
    bad = client.post(f'{base}/sites', json={'slug': 'wp-admin', 'title': 'x'}, headers=auth_headers)
    assert bad.status_code == 400
