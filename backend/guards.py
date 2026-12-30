"""Checks on what a caller may create, name or claim, shared by the routes."""
from app.services.docker_service import DockerService
from app.services.workspace_service import WorkspaceService


def creation_error(user, workspace=None):
    """Why ``user`` may not create a site or environment, or ``None``.

    Whoever creates one owns it, and an owner may change everything in it. So
    a read-only account must not end up owning one, and neither may a member
    who only has read access to the active ``workspace``.
    """
    if not user or not user.is_active or not user.is_developer:
        return 'Your role is read-only and cannot create sites'
    workspace_id = WorkspaceService.resolve_workspace_id(user, workspace)
    if workspace_id is not None and not WorkspaceService.can_write_in_workspace(user, workspace_id):
        return 'You have read-only access to this workspace'
    return None


# What a caller may limit, and the name the panel's compose template reads it by.
_LIMITS = {
    'memory': ('memory_limit', DockerService.validate_memory_limit),
    'cpus': ('cpu_limit', DockerService.validate_cpu_limit),
    'db_memory': ('db_memory_limit', DockerService.validate_memory_limit),
    'db_cpus': ('db_cpu_limit', DockerService.validate_cpu_limit),
}


def resource_limits(limits):
    """The usable container limits in ``limits``, by the names in ``_LIMITS``.

    The panel pastes them into a docker-compose.yml that runs as root on the
    host, where one extra line can mount the host's disk. So only known names
    with a checked value get through; anything else raises ``ValueError``.
    """
    if not isinstance(limits, dict):
        raise ValueError('Resource limits must be an object')
    unknown = set(limits) - set(_LIMITS)
    if unknown:
        raise ValueError(f"Unknown resource limit: {', '.join(sorted(map(str, unknown)))}")
    checked = {name: _LIMITS[name][1](value) for name, value in limits.items()}
    return {name: value for name, value in checked.items() if value is not None}


def environment_config(config):
    """``config`` for a new environment with every value checked.

    Raises ``ValueError`` with a message for the caller.
    """
    config = dict(config or {})
    limits = resource_limits(config.pop('resource_limits', None) or {})
    if limits:
        config['resource_limits'] = {_LIMITS[name][0]: value for name, value in limits.items()}
    return config
