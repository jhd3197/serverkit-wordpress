"""Backup and restore for Docker-stack WordPress sites.

A managed site keeps its document root in a named volume (``wordpress_html``)
and its database in the stack's own MySQL/MariaDB service. The generic
host-path backup missed both: ``wp db export`` runs inside the WordPress
container, which ships no ``mysqldump``, and a tar of the compose folder
never reaches the volume. This module reaches them through Compose instead:

* the database is dumped and imported by the ``db`` service itself, with that
  container's own ``MYSQL_*``/``MARIADB_*`` credentials, so no password passes
  through the panel or appears on a command line;
* the document root is streamed out of, and back into, the WordPress service
  as a gzip tar.

Every function returns ``{'success': bool, 'error': str|None}`` and never
raises.
"""
import os
import re
import subprocess
import tempfile

import yaml

from app.utils.system import privileged_cmd

DOCROOT = '/var/www/html'
DUMP_TIMEOUT = 1800

_DB_IMAGE = re.compile(r'(^|/)(mysql|mariadb|percona)(:|$)', re.I)
_WP_IMAGE = re.compile(r'(^|/)(wordpress|serverkit-wp-runtime)(:|$)', re.I)

# Credentials come from the db container's environment. Root first; fall back
# to the application user, which owns the WordPress database.
_CREDENTIALS = (
    'u=root; p="${MYSQL_ROOT_PASSWORD:-$MARIADB_ROOT_PASSWORD}"; '
    'if [ -z "$p" ]; then u="${MYSQL_USER:-$MARIADB_USER}"; '
    'p="${MYSQL_PASSWORD:-$MARIADB_PASSWORD}"; fi; '
    'db="${1:-${MYSQL_DATABASE:-$MARIADB_DATABASE}}"; '
)
DUMP_SCRIPT = _CREDENTIALS + (
    'bin="$(command -v mariadb-dump || command -v mysqldump)"; '
    '[ -n "$bin" ] || { echo "no mysqldump in the database container" >&2; exit 127; }; '
    'MYSQL_PWD="$p" exec "$bin" -u"$u" --single-transaction --routines --triggers '
    '--add-drop-table --no-tablespaces --default-character-set=utf8mb4 "$db"'
)
IMPORT_SCRIPT = _CREDENTIALS + (
    'bin="$(command -v mariadb || command -v mysql)"; '
    '[ -n "$bin" ] || { echo "no mysql client in the database container" >&2; exit 127; }; '
    'MYSQL_PWD="$p" exec "$bin" -u"$u" --default-character-set=utf8mb4 "$db"'
)


def _compose_file(path):
    for name in ('docker-compose.yml', 'docker-compose.yaml', 'compose.yml', 'compose.yaml'):
        candidate = os.path.join(path or '', name)
        if os.path.isfile(candidate):
            return candidate
    return None


def stack_services(path):
    """``{'wordpress': <service>, 'db': <service or None>, 'db_names': [...]}``
    for a Docker-stack site, or ``None`` when ``path`` holds no compose file.

    ``db_names`` lists the hostnames WordPress may use for that service (its
    name and ``container_name``), so a caller can confirm WordPress actually
    talks to it before dumping."""
    compose = _compose_file(path)
    if not compose:
        return None
    try:
        with open(compose, encoding='utf-8') as stream:
            services = (yaml.safe_load(stream) or {}).get('services') or {}
    except Exception:
        return None
    if not isinstance(services, dict):
        return None

    def pick(pattern, preferred):
        if preferred in services:
            return preferred
        for name, spec in services.items():
            if isinstance(spec, dict) and pattern.search(str(spec.get('image') or '')):
                return name
        return None

    wordpress = pick(_WP_IMAGE, 'wordpress')
    db = pick(_DB_IMAGE, 'db')
    db_names = []
    if db:
        db_names.append(db)
        container = (services.get(db) or {}).get('container_name')
        if container:
            db_names.append(str(container))
    wordpress_spec = services.get(wordpress) or {}
    return {'wordpress': wordpress, 'db': db, 'db_names': db_names,
            'wordpress_image': str(wordpress_spec.get('image') or ''),
            'container_name': wordpress_spec.get('container_name')}


def _env_value(path, key):
    try:
        with open(os.path.join(path, '.env'), encoding='utf-8') as stream:
            for line in stream:
                name, _, value = line.strip().partition('=')
                if name == key:
                    return value.strip('"\'')
    except OSError:
        pass
    return None


def wordpress_container(path):
    """Name of the WordPress container of the stack in ``path``, or ``None``.

    It comes from the stack's own compose file, never from the service's name.
    An owner can rename their service, and could give it the name of another
    tenant's container to have these commands run in there."""
    stack = stack_services(path)
    if not stack or not stack['wordpress']:
        return None
    name = re.sub(r'\$\{(\w+)\}|\$(\w+)',
                  lambda m: _env_value(path, m.group(1) or m.group(2)) or m.group(0),
                  str(stack['container_name'] or ''))
    # Without a container_name, fall back to the folder, which the panel named.
    return name if name and '$' not in name else os.path.basename(os.path.normpath(path))


def _compose(path):
    from app.services.docker_service import DockerService
    return DockerService._compose_cmd_with_overlay(path)


def _sink(dest):
    """A command that writes its stdin to ``dest``. The backup folder is made
    with the privileged mkdir, so a non-root panel writes through ``tee``."""
    probe = privileged_cmd(['true'])
    if probe != ['true']:
        return privileged_cmd(['tee', dest])
    return None


def _stream_to_file(cmd, dest, cwd, timeout=DUMP_TIMEOUT):
    """Run ``cmd`` and save its stdout to ``dest``; ``dest`` is removed on
    failure."""
    sink = _sink(dest)
    procs = []
    try:
        with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as sink_err:
            if sink is None:
                with open(dest, 'wb') as out:
                    proc = subprocess.Popen(cmd, cwd=cwd, stdout=out, stderr=err)
                    procs.append(proc)
                    proc.wait(timeout=timeout)
                writer_rc = 0
            else:
                proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=err)
                procs.append(proc)
                writer = subprocess.Popen(sink, stdin=proc.stdout,
                                          stdout=subprocess.DEVNULL, stderr=sink_err)
                procs.append(writer)
                proc.stdout.close()
                proc.wait(timeout=timeout)
                writer_rc = writer.wait(timeout=timeout)
            err.seek(0)
            stderr = err.read().decode('utf-8', 'replace').strip()
            sink_err.seek(0)
            sink_stderr = sink_err.read().decode('utf-8', 'replace').strip()
    except subprocess.TimeoutExpired:
        _kill(procs)
        _discard(dest)
        return {'success': False, 'error': f'timed out after {timeout}s'}
    except (OSError, ValueError) as exc:
        _kill(procs)
        _discard(dest)
        return {'success': False, 'error': str(exc)}
    if proc.returncode != 0 or writer_rc != 0:
        _discard(dest)
        return {'success': False,
                'error': stderr or sink_stderr or f'command failed (exit {proc.returncode})'}
    return {'success': True, 'error': None}


def _stream_from_file(cmd, src, cwd, timeout=DUMP_TIMEOUT):
    """Run ``cmd`` with the bytes of ``src`` on its stdin."""
    procs = []
    try:
        with open(src, 'rb') as data, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(cmd, cwd=cwd, stdin=data,
                                    stdout=subprocess.DEVNULL, stderr=err)
            procs.append(proc)
            proc.wait(timeout=timeout)
            err.seek(0)
            stderr = err.read().decode('utf-8', 'replace').strip()
    except subprocess.TimeoutExpired:
        _kill(procs)
        return {'success': False, 'error': f'timed out after {timeout}s'}
    except OSError as exc:
        _kill(procs)
        return {'success': False, 'error': str(exc)}
    if proc.returncode != 0:
        return {'success': False, 'error': stderr or f'command failed (exit {proc.returncode})'}
    return {'success': True, 'error': None}


def _kill(procs):
    for proc in procs:
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass


def _discard(path):
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def dump_database(path, dest, db_name=None, stack=None):
    """Dump the site's database from the stack's ``db`` service to ``dest``."""
    stack = stack or stack_services(path)
    if not stack or not stack.get('db'):
        return {'success': False,
                'error': 'This stack has no MySQL/MariaDB service to dump; back up its '
                         'external database separately'}
    cmd = _compose(path) + ['exec', '-T', stack['db'], 'sh', '-c', DUMP_SCRIPT, 'sh',
                            db_name or '']
    return _stream_to_file(cmd, dest, cwd=path)


def import_database(path, src, db_name=None, stack=None):
    """Import the SQL dump ``src`` through the stack's ``db`` service."""
    stack = stack or stack_services(path)
    if not stack or not stack.get('db'):
        return {'success': False, 'error': 'This stack has no MySQL/MariaDB service to restore into'}
    if not os.path.isfile(src):
        return {'success': False, 'error': 'Database dump not found in this backup'}
    cmd = _compose(path) + ['exec', '-T', stack['db'], 'sh', '-c', IMPORT_SCRIPT, 'sh',
                            db_name or '']
    return _stream_from_file(cmd, src, cwd=path)


def archive_docroot(path, dest, stack=None):
    """Stream the WordPress document root out of its container to ``dest``."""
    stack = stack or stack_services(path)
    if not stack or not stack.get('wordpress'):
        return {'success': False, 'error': 'This stack has no WordPress service'}
    cmd = _compose(path) + ['exec', '-T', stack['wordpress'],
                            'tar', '-czf', '-', '-C', DOCROOT, '.']
    return _stream_to_file(cmd, dest, cwd=path)


def restore_docroot(path, src, stack=None):
    """Extract ``src`` (from :func:`archive_docroot`) back into the container.
    Files the archive holds are overwritten; files added since stay."""
    stack = stack or stack_services(path)
    if not stack or not stack.get('wordpress'):
        return {'success': False, 'error': 'This stack has no WordPress service'}
    if not os.path.isfile(src):
        return {'success': False, 'error': 'Document root archive not found in this backup'}
    cmd = _compose(path) + ['exec', '-T', stack['wordpress'],
                            'tar', '-xzf', '-', '-C', DOCROOT]
    return _stream_from_file(cmd, src, cwd=path)
