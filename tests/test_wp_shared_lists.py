"""Lists everyone shares do not name other people's things."""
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
from types import SimpleNamespace

import pytest

from factories import headers_for, make_application, make_user

WP = '/api/v1/wordpress'


@pytest.fixture
def two(app):
    from app import db
    from app.models import WordPressSite
    from app.models.wordpress_custom_plugin import WordPressCustomPlugin, WordPressSitePlugin
    people = {name: make_user(db, name, role=role)
              for name, role in (('alice', 'developer'), ('bob', 'developer'), ('root', 'admin'))}
    plugin = WordPressCustomPlugin(slug='forms', name='Forms', source_type='local',
                                   source_url='/srv/clients/bob/forms', sync_error='No such folder: /srv/clients/bob')
    db.session.add(plugin)
    db.session.flush()
    apps = {}
    for name in ('alice', 'bob'):
        apps[name] = make_application(db, name=f'{name}-shop', user_id=people[name].id, root_path=f'/srv/{name}')
        site = WordPressSite(application_id=apps[name].id, is_production=True, environment_type='production')
        db.session.add(site)
        db.session.flush()
        db.session.add(WordPressSitePlugin(wordpress_site_id=site.id, custom_plugin_id=plugin.id, status='active'))
    db.session.commit()
    return SimpleNamespace(apps=apps, plugin=plugin.id, **{k: headers_for(v) for k, v in people.items()})


def test_the_plugin_library_hides_sources_and_other_sites(client, two):
    urls = [f'{WP}/plugins/library', f'{WP}/plugins/library/{two.plugin}']
    for url in urls:
        text = client.get(url, headers=two.alice).get_data(as_text=True)
        assert 'Forms' in text
        assert '/srv/' not in text and 'bob' not in text
        assert '/srv/clients/bob' in client.get(url, headers=two.root).get_data(as_text=True)

    def installed_on(headers):
        return {i['site_name'] for i in client.get(urls[1], headers=headers).get_json()['installations']}
    assert installed_on(two.alice) == {'alice-shop'}
    assert installed_on(two.root) == {'alice-shop', 'bob-shop'}


def test_other_status_pages_are_only_listed_to_admins(client, two):
    from app import db
    from app.models.status_page import StatusPage
    db.session.add(StatusPage(name='Bob Internal', slug='bob-internal', is_public=False))
    db.session.commit()
    url = f"{WP}/sites/{two.apps['alice'].id}/status-page"
    assert client.get(url, headers=two.alice).get_json()['pages'] == []
    assert [p['name'] for p in client.get(url, headers=two.root).get_json()['pages']] == ['Bob Internal']
