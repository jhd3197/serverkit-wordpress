"""The panel works in a site's folder as root; a link the site planted there
must not lead it to other files on the host."""
# --- standalone-repo harness (see tests/README.md) --------------------------
import os as _os
import sys as _sys

import pytest as _pytest

_sys.path.insert(0, _os.path.dirname(_os.path.realpath(__file__)))
import _wp_support  # noqa: E402

_EXT = _wp_support.load_ext()


@_pytest.fixture(autouse=True)
def _wp_plugin(app):
    """Mount the extension (row + blueprints + core hooks) on the test app."""
    _wp_support.ensure_plugin(app)
# ----------------------------------------------------------------------------
import os
import subprocess
from types import SimpleNamespace

import pytest

from factories import make_application, make_user

CONFIG = "<?php\ndefine('DB_NAME', 'bob');\ndefine('DB_PASSWORD', 'bobs-secret');\n/* That's all\n"
WordPressEnvService = _EXT['wordpress_env_service'].WordPressEnvService
WordPressService = _EXT['wordpress_service'].WordPressService

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='needs symlinks')


def _site(owner, name, root, **overrides):
    from app import db
    from app.models import WordPressSite
    service = make_application(db, name=name, user_id=owner.id, root_path=str(root))
    site = WordPressSite(application_id=service.id, **{
        'is_production': True, 'environment_type': 'production', **overrides})
    db.session.add(site)
    db.session.commit()
    return site


@pytest.fixture
def host(app, tmp_path, monkeypatch):
    """Alice's site next to a file and a folder that are not hers."""
    monkeypatch.setattr(subprocess, 'run', lambda cmd, *args, **kwargs:
                        subprocess.CompletedProcess(cmd, 0, '', ''))
    from app import db
    root = tmp_path / 'alice'
    (root / 'wp-content').mkdir(parents=True)
    (root / 'index.php').write_text('<?php')
    private = tmp_path / 'private'
    private.mkdir()
    (private / 'wp-config.php').write_text(CONFIG)
    return SimpleNamespace(root=root, private=private, secret=private / 'wp-config.php',
                           site=_site(make_user(db, 'alice'), 'alice', root), tmp=tmp_path)


def test_an_environment_gets_links_not_what_they_point_to(host):
    (host.root / 'loot.txt').symlink_to(host.secret)
    (host.root / 'loot').symlink_to(host.private)
    target = host.tmp / 'alice_development'
    assert WordPressEnvService._copy_wordpress_files(str(host.root), str(target))['success']
    assert (target / 'index.php').is_file()
    assert (target / 'loot.txt').is_symlink()
    assert (target / 'loot').is_symlink()


def test_a_linked_wp_config_is_neither_read_nor_written(host):
    (host.root / 'wp-config.php').symlink_to(host.secret)
    assert WordPressEnvService._get_db_password(host.site) is None
    result = WordPressEnvService._update_wp_config(str(host.root), db_name='alice')
    assert not result['success']
    assert host.secret.read_text() == CONFIG

    (host.root / 'wp-config.php').unlink()
    (host.root / 'wp-config.php').write_text(CONFIG)
    assert WordPressEnvService._get_db_password(host.site) == 'bobs-secret'
    assert WordPressEnvService._update_wp_config(str(host.root), db_name='alice')['success']
    assert "'DB_NAME', 'alice'" in (host.root / 'wp-config.php').read_text()


def test_an_environment_never_replaces_another_services_folder(host, monkeypatch):
    from app import db
    taken = host.tmp / 'alice_development'
    taken.mkdir()
    (taken / 'keep.txt').write_text('bob')
    make_application(db, name='bob', user_id=make_user(db, 'bob').id, root_path=str(taken))
    (host.root / 'wp-config.php').write_text(CONFIG)

    result = WordPressEnvService.create_environment(
        host.site.id, 'development', {'clone_db': False, 'name': 'alice dev'}, host.site.application.user_id)
    assert result['success'], result
    assert (taken / 'keep.txt').read_text() == 'bob'
    root = result['application']['root_path']
    assert root != str(taken)
    assert os.path.isfile(os.path.join(root, 'index.php'))


@pytest.fixture
def commands(monkeypatch):
    ran = []
    for name in ('wordpress_service', 'wordpress_plugin_library_service'):
        monkeypatch.setattr(_EXT[name], 'run_privileged', lambda cmd, **kwargs: ran.append(cmd) or
                            subprocess.CompletedProcess(cmd, 0, '', ''))
    return ran


def test_hardening_skips_links_out_of_the_site(host, commands):
    (host.root / 'wp-config.php').symlink_to(host.secret)
    (host.root / '.htaccess').symlink_to(host.private / 'crontab')
    WordPressService._set_permissions(str(host.root))
    WordPressService._create_htaccess_security(str(host.root))
    assert not [c for c in commands if c[0] in ('tee',) or c[:2] == ['chmod', '600']]

    (host.root / 'wp-config.php').unlink()
    (host.root / 'wp-config.php').write_text(CONFIG)
    (host.root / '.htaccess').unlink()
    WordPressService._set_permissions(str(host.root))
    WordPressService._create_htaccess_security(str(host.root))
    assert ['chmod', '600', str(host.root / 'wp-config.php')] in commands
    assert ['tee', str(host.root / '.htaccess')] in commands


def test_a_library_plugin_is_not_copied_out_of_the_site(host, commands, monkeypatch):
    module = _EXT['wordpress_plugin_library_service']
    service = module.WordPressPluginLibraryService
    monkeypatch.setattr(service, 'CACHE_DIR', str(host.tmp / 'cache'))
    (host.tmp / 'cache' / 'forms').mkdir(parents=True)
    plugin = SimpleNamespace(slug='forms')
    (host.root / 'wp-content' / 'plugins').symlink_to(host.private)
    with pytest.raises(module.PluginLibraryError):
        service._copy_into_site(plugin, host.site)
    assert commands == []

    (host.root / 'wp-content' / 'plugins').unlink()
    target = service._copy_into_site(plugin, host.site)
    assert target == str(host.root / 'wp-content' / 'plugins' / 'forms')
    assert ['rm', '-rf', target] in commands
