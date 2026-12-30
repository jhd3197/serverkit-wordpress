"""What reaches git, and as whom it runs, in a folder the site can write."""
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

from factories import headers_for, make_application, make_user

SITES = '/api/v1/wordpress/sites'
GitWordPressService = _EXT['git_wordpress_service'].GitWordPressService

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='needs symlinks and user ids')


@pytest.fixture
def git(monkeypatch):
    """Record every process instead of starting it."""
    calls = []

    def run(cmd, *args, **kwargs):
        calls.append((list(cmd), kwargs))
        return subprocess.CompletedProcess(cmd, 0, '', '')
    monkeypatch.setattr(subprocess, 'run', run)
    return calls


@pytest.fixture
def site(app, tmp_path):
    from app import db
    from app.models import WordPressSite
    root = tmp_path / 'alice'
    (root / 'wp-content' / '.git').mkdir(parents=True)
    service = make_application(db, name='alice', user_id=make_user(db, 'alice').id, root_path=str(root))
    row = WordPressSite(application_id=service.id, is_production=True, environment_type='production',
                        git_repo_url='https://git.example.com/alice/theme.git', git_branch='main')
    db.session.add(row)
    db.session.commit()
    return row


@pytest.fixture
def call(client, site):
    from app.models import User
    headers = headers_for(User.query.get(site.application.user_id))
    return lambda path, **body: client.post(f'{SITES}/{site.id}/git{path}', json=body, headers=headers)


@pytest.mark.parametrize('commit', ['--pathspec-from-file=/etc/shadow', 'HEAD', 'main', 'abc123\n', ['a' * 40]])
def test_a_commit_is_only_a_commit_id(call, site, git, commit):
    replies = [call('/deploy', commit_sha=commit, create_snapshot=False),
               call('/dev-from-commit', commit_sha=commit, config={'clone_db': False})]
    assert all(not r.get_json()['success'] for r in replies)
    assert git == []

    assert call('/deploy', commit_sha='a' * 40, create_snapshot=False).get_json()['success']
    assert any(cmd[-3:] == ['checkout', 'a' * 40, '--force'] for cmd, _ in git)


@pytest.mark.parametrize('fields', [
    {'repo_url': 'https://git.example.com/a.git', 'branch': '--upload-pack=x'},
    {'repo_url': 'git@--proxy'},
    {'repo_url': 'https://git.example.com/a.git\n--x'},
])
def test_a_repository_is_only_a_url_and_a_branch(call, git, fields):
    assert call('', **fields).get_json()['success'] is False
    assert not [cmd for cmd, _ in git if 'remote' in cmd]


def test_git_refuses_unsafe_transports(call, git):
    assert call('', repo_url='https://git.example.com/a.git', branch='main').get_json()['success']
    assert len(git) >= 3
    for cmd, kwargs in git:
        assert 'protocol.ext.allow=never' in cmd
        assert 'ext' not in kwargs['env']['GIT_ALLOW_PROTOCOL'].split(':')
        if 'ls-remote' in cmd:
            assert cmd[-2:] == ['--', 'https://git.example.com/a.git']


def test_git_runs_as_the_owner_of_the_folder(site, git, monkeypatch):
    """The site can write .git/config and hooks, which start programs."""
    monkeypatch.setenv('SECRET_KEY', 'panel-secret')
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    folder = os.path.join(site.application.root_path, 'wp-content')
    owner = os.stat(folder)
    assert owner.st_uid, 'run the tests as a normal user'
    GitWordPressService._run_git(folder, ['status'])
    (_, kwargs), = git
    assert (kwargs['user'], kwargs['group'], kwargs['extra_groups']) == (owner.st_uid, owner.st_gid, [])
    assert 'SECRET_KEY' not in kwargs['env']


def test_git_stays_in_the_sites_folder(call, client, site, git, tmp_path):
    other = tmp_path / 'other'
    (other / '.git').mkdir(parents=True)
    content = tmp_path / 'alice' / 'wp-content'
    (content / '.git').rmdir()
    content.rmdir()
    content.symlink_to(other)
    for path, body in (('', {'repo_url': 'https://git.example.com/a.git'}),
                       ('/deploy', {'branch': 'main', 'create_snapshot': False})):
        assert call(path, **body).get_json()['success'] is False
    for service_call in (GitWordPressService.get_recent_commits, GitWordPressService.list_branches,
                         GitWordPressService.get_git_status, GitWordPressService.disconnect_repo):
        assert not service_call(site.id)['success']
    assert (other / '.git').is_dir()
    assert [cmd for cmd, kwargs in git if kwargs.get('cwd')] == []


def test_the_plugin_library_checks_its_source(git, monkeypatch, tmp_path):
    module = _EXT['wordpress_plugin_library_service']
    service = module.WordPressPluginLibraryService
    dest = str(tmp_path / 'forms')

    def plugin(url, branch='main'):
        return SimpleNamespace(source_url=url, branch=branch, connection_id=None)
    for bad in (plugin('acme/forms', '--upload-pack=x'), plugin('git@--proxy')):
        with pytest.raises(module.PluginLibraryError):
            service._sync_github(bad, dest, None)
    assert git == []

    service._sync_github(plugin('acme/forms'), dest, None)
    (cmd, _), = git
    assert cmd[-3:] == ['--', 'https://github.com/acme/forms.git', dest]
