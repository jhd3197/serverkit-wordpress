"""Read-only Two Factor pilot. All WordPress calls use local fixtures."""
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _wp_support  # noqa: E402

_wp_support.load_ext()
two_factor = importlib.import_module('app.plugins.serverkit-wordpress.wp_two_factor')
service = two_factor.WordPressService


@pytest.fixture
def managed_site(app, auth_headers):
    from app import db, limiter
    from app.models import Application, User, WordPressSite

    limiter.reset()
    _wp_support.ensure_plugin(app)
    admin = User.query.filter_by(username='testadmin').first()
    application = Application(name='two-factor-fixture', app_type='docker',
                              root_path='/srv/wp-fixture', user_id=admin.id)
    db.session.add(application)
    db.session.flush()
    site = WordPressSite(application_id=application.id, db_name='wp', db_user='wp')
    db.session.add(site)
    db.session.commit()
    return f'/api/v1/wordpress/sites/{site.id}/plugins/two-factor/enrollment'


def test_admin_check_only_returns_aggregate(
        managed_site, client, auth_headers, viewer_headers, monkeypatch):
    command = Mock(return_value={'success': True, 'output': '{"administrators":2,"enrolled":1}'})
    monkeypatch.setattr(service, 'wp_cli', command)
    assert client.get(managed_site, headers=viewer_headers).status_code == 403
    assert client.get(managed_site.replace('/sites/', '/sites/99999'), headers=auth_headers).status_code == 404
    command.assert_not_called()
    result = client.get(managed_site, headers=auth_headers)
    assert result.headers['Cache-Control'] == 'no-store'
    assert result.get_json() == {'status': 'known', 'administrators': 2, 'enrolled': 1}
    command.assert_called_once_with(
        '/srv/wp-fixture', ['eval', two_factor._CHECK, '--skip-themes'],
        timeout=20, install_if_missing=False,
    )


@pytest.mark.parametrize('docker', [False, True])
def test_missing_wp_cli_is_never_installed(managed_site, tmp_path, monkeypatch, docker):
    if docker:
        (tmp_path / 'docker-compose.yml').touch()
        stack = _wp_support.load_ext()['wp_stack_backup']
        monkeypatch.setattr(stack, 'wordpress_container', lambda path: 'shop')
    install = Mock()
    run = Mock(return_value=Mock(returncode=1))
    monkeypatch.setattr(service, 'is_wp_cli_installed', lambda: False)
    monkeypatch.setattr(service, 'install_wp_cli', install)
    monkeypatch.setattr(subprocess, 'run', run)
    assert two_factor.enrollment(str(tmp_path)) == {'status': 'unknown', 'reason': 'unavailable'}
    install.assert_not_called()
    if docker:
        assert run.call_count == 1
        assert run.call_args.args[0][-2:] == ['which', 'wp']
    else:
        run.assert_not_called()


@pytest.mark.parametrize('output', [
    'unexpected output', '{"administrators": 3, "enrolled": true}',
    '{"administrators": 2, "enrolled": 3}', '{"administrators": 101, "enrolled": 1}',
    '{"administrators": 2, "enrolled": 1, "email": "fixture@example.test"}',
    '{"administrators": -1, "enrolled": -2}', 'null',
])
def test_no_partial_result_or_cli_output(monkeypatch, output):
    command = Mock(return_value={'success': True, 'output': output})
    monkeypatch.setattr(service, 'wp_cli', command)
    assert two_factor.enrollment('/srv/test') == {'status': 'unknown', 'reason': 'unavailable'}


# Execute the same fixed code given to WP-CLI against in-memory PHP fixtures.
# A policy check would give the wrong answer for these sample administrators.
FIXTURE = r"""
$wpdb = (object) ['last_error' => ''];
define('WP_PLUGIN_DIR', getcwd());
function wp_json_encode($value) { return json_encode($value); }
function is_multisite() { return CASE_NAME === 'multisite'; }
function is_plugin_active($file) {
    return $file === 'two-factor/two-factor.php' && !in_array(CASE_NAME, ['missing','inactive']);
}
function get_users($args) {
    if ($args !== ['role' => 'administrator', 'fields' => 'ID', 'number' => 101]) {
        throw new Exception('unexpected scope');
    }
    return CASE_NAME === 'limit' ? range(1, 101) : [11, 22, 33];
}
function get_userdata($id) {
    return (object) ['ID' => $id, 'roles' => ['administrator'], 'email' => 'fixture@example.test'];
}
if (!in_array(CASE_NAME, ['missing','inactive','unsupported'])) {
    class Two_Factor_Core {
        public static function get_enabled_providers_for_user($user) {
            return $user->ID === 33 ? [] : ['TestProvider', 'OtherProvider'];
        }
        public static function get_available_providers_for_user($user) {
            if ($user->ID === 11) {
                return ['TestProvider' => new stdClass(), 'OtherProvider' => new stdClass()];
            }
            if (CASE_NAME === 'error' && $user->ID === 22) {
                return (object) ['message' => 'unavailable provider'];
            }
            if (CASE_NAME === 'fallback' && $user->ID === 33) {
                return ['Two_Factor_Email' => new stdClass()];
            }
            return [];
        }
    }
}
"""


@pytest.mark.skipif(not shutil.which('php'), reason='PHP CLI is required for the fixture')
@pytest.mark.parametrize('case, expected', [
    ('active', {'status': 'known', 'administrators': 3, 'enrolled': 1}),
    ('missing', {'status': 'unknown', 'reason': 'missing'}),
    ('inactive', {'status': 'unknown', 'reason': 'inactive'}),
    ('unsupported', {'status': 'unknown', 'reason': 'unsupported'}),
    ('limit', {'status': 'unknown', 'reason': 'limit'}),
    ('multisite', {'status': 'unknown', 'reason': 'multisite'}),
    ('error', {'status': 'unknown', 'reason': 'unavailable'}),
    ('fallback', {'status': 'unknown', 'reason': 'unsupported'}),
])
def test_plugin_fixture(tmp_path, monkeypatch, case, expected):
    if case == 'inactive':
        (tmp_path / 'two-factor').mkdir()
        (tmp_path / 'two-factor/two-factor.php').touch()
    script = "<?php\nconst CASE_NAME = " + json.dumps(case) + ";\n" + FIXTURE + two_factor._CHECK
    result = subprocess.run(['php', '-n'], input=script, cwd=tmp_path, timeout=10,
                            capture_output=True, text=True, check=True)
    assert 'example.test' not in result.stdout
    monkeypatch.setattr(service, 'wp_cli', Mock(return_value={'success': True, 'output': result.stdout}))
    assert two_factor.enrollment(str(tmp_path)) == expected
