"""Use the shipped installer, disk layout and verification decisions without a daemon."""
import importlib
from pathlib import Path
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _wp_support

_wp_support.load_ext()
backend = importlib.import_module('app.plugins.serverkit-wordpress.wordpress_service')
service = backend.WordPressService
runtime = backend.php_runtime


@pytest.fixture
def installed(app, tmp_path, monkeypatch):
    from app.services import template_service as module
    from app.services.template_service import TemplateService
    from app.services.docker_service import DockerService
    from app.models import User
    from app import db

    user = User(email='ols@example.test', username='ols', role='admin', password_hash='unused')
    db.session.add(user)
    db.session.commit()
    monkeypatch.setattr(TemplateService, 'INSTALLED_DIR', str(tmp_path))
    monkeypatch.setattr(TemplateService, 'get_config', classmethod(lambda cls: {}))
    monkeypatch.setattr(TemplateService, 'save_config', classmethod(lambda cls, data: {'success': True}))
    monkeypatch.setattr(TemplateService, '_claim_port', classmethod(lambda cls, start: 8471))
    monkeypatch.setattr(DockerService, 'compose_up', lambda *a, **kw: {'success': True})
    monkeypatch.setattr(DockerService, 'compose_down', lambda *a, **kw: {'success': True})
    monkeypatch.setattr(module, 'wait_for_readiness', lambda spec, check: {'readiness': 'ready'})
    result = runtime.install_ols('runtime-test', user.id)
    assert result['success'], result.get('error')
    return Path(result['app_path'])


def test_bundled_stack_is_loopback_only_and_backup_compatible(installed):
    config = yaml.safe_load((installed / 'docker-compose.yml').read_text())
    wp = config['services']['wordpress']
    assert runtime.is_ols(installed)
    assert wp['ports'] == ['127.0.0.1:8471:80']
    assert wp['volumes'] == ['wordpress_html:/var/www/html']
    assert 'ports' not in config['services']['db']
    assert 'ports' not in config['services']['redis']
    assert wp['environment']['WORDPRESS_DB_PASSWORD'] == config['services']['db']['environment']['MYSQL_PASSWORD']
    assert backend.wp_stack_backup.stack_services(installed)['wordpress'] == 'wordpress'
    recipe = (installed / wp['build']['dockerfile']).read_text()
    assert 'FROM litespeedtech/openlitespeed:' in recipe
    assert '${' not in recipe
    assert 'disableWebAdmin 1' in recipe
    assert 'session.upload_progress.enabled=0' in recipe
    assert (installed / 'wordpress-listener.conf').is_file()
    assert (installed / '.dockerignore').is_file()


def test_omitted_admin_email_uses_site_owner_before_install(installed, monkeypatch):
    from app.models import Application
    owner_id = Application.query.filter_by(name='runtime-test').one().user_id
    calls = []

    def stop_at_install(path, cmd):
        calls.append(cmd)
        return {'success': False, 'error': 'stop at WP-CLI'}

    monkeypatch.setattr(service, '_wait_for_wp_ready', staticmethod(lambda path: True))
    monkeypatch.setattr(service, 'wp_cli', staticmethod(stop_at_install))
    result = service.create_site('ols-other', '', owner_id, web_server='openlitespeed')
    assert not result['success']
    assert calls[0][:2] == ['core', 'install']
    assert '--admin_email=ols@example.test' in calls[0]


def test_ols_cache_uses_native_plugin(installed, monkeypatch):
    commands = []

    def cli(path, cmd):
        commands.append(cmd)
        return {'success': cmd[:2] not in (['plugin', 'is-active'], ['plugin', 'get'])}

    monkeypatch.setattr(service, 'wp_cli', staticmethod(cli))
    monkeypatch.setattr(runtime, 'reload_ols', lambda p: {'success': True})
    assert service.enable_page_cache(installed)['success']
    assert ['plugin', 'install', 'litespeed-cache', '--activate'] in commands
    assert service.disable_page_cache(installed)['success']
    assert ['litespeed-purge', 'all'] in commands
    assert ['plugin', 'deactivate', 'litespeed-cache'] in commands
    assert ['plugin', 'install', 'cache-enabler', '--activate'] not in commands


def test_ols_limits_use_lsapi_ini_scan_dir(installed, monkeypatch):
    from app.services.docker_service import DockerService
    monkeypatch.setattr(DockerService, 'compose_up', lambda *a, **k: {'success': True})
    monkeypatch.setattr(service, '_wait_for_wp_ready', staticmethod(lambda p: True))
    monkeypatch.setattr(service, 'get_php_info', staticmethod(lambda p: {'limits': {}}))
    assert service.set_php_limits(str(installed), {'memory_limit': '256M'})['success']
    config = yaml.safe_load((installed / 'docker-compose.yml').read_text())
    assert f'./php-conf/zz-serverkit.ini:{runtime.OLS_INI}:ro' in config['services']['wordpress']['volumes']
