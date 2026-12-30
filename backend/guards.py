"""Checks on what a caller may create, name or claim, shared by the routes."""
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
