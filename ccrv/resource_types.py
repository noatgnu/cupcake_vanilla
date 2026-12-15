from ccc.resource_types import resource_types
from ccrv.models import ProtocolModel, ProtocolStep
from ccrv.permissions import is_owner_or_editor, protocol_visible_to


def _protocol_access(protocol, user):
    if protocol is None:
        return False, False
    return protocol_visible_to(protocol, user), is_owner_or_editor(protocol, user)


def _project_access(project, user):
    return project.can_view(user), project.can_edit(user)


def _session_access(session, user):
    return session.can_view(user), is_owner_or_editor(session, user)


def _child_of_protocol_access(child, user):
    return _protocol_access(child.protocol, user)


def _step_reagent_access(step_reagent, user):
    return _protocol_access(step_reagent.step.protocol if step_reagent.step_id else None, user)


def _time_keeper_access(time_keeper, user):
    if time_keeper.session_id:
        return time_keeper.session.can_view(user), is_owner_or_editor(time_keeper.session, user)
    mine = user.is_staff or user.is_superuser or time_keeper.user_id == user.pk
    return mine, mine


def _protocol_deletion_visible(user, protocol_id, accessible_groups):
    if protocol_id is None:
        return False
    protocol = ProtocolModel.objects.filter(pk=protocol_id).first()
    if protocol is not None:
        return protocol_visible_to(protocol, user)
    last = ProtocolModel.history.filter(id=protocol_id).order_by("-history_date").first()
    if last is None:
        return False
    return last.owner_id == user.pk or (last.lab_group_id is not None and last.lab_group_id in accessible_groups)


def _protocol_child_deletion_visible(user, row, accessible_groups):
    return _protocol_deletion_visible(user, row.protocol_id, accessible_groups)


def _step_reagent_deletion_visible(user, row, accessible_groups):
    step = ProtocolStep.objects.filter(pk=row.step_id).only("protocol_id").first()
    if step is None:
        step = ProtocolStep.history.filter(id=row.step_id).order_by("-history_date").first()
    return step is not None and _protocol_deletion_visible(user, step.protocol_id, accessible_groups)


def register_resource_types():
    """Register the Red Velvet records that deletion lookups and availability checks accept."""
    resource_types.register("project", "ccrv.Project", _project_access)
    resource_types.register("protocol", "ccrv.ProtocolModel", _protocol_access)
    resource_types.register(
        "section", "ccrv.ProtocolSection", _child_of_protocol_access, _protocol_child_deletion_visible
    )
    resource_types.register("step", "ccrv.ProtocolStep", _child_of_protocol_access, _protocol_child_deletion_visible)
    resource_types.register("step_reagent", "ccrv.StepReagent", _step_reagent_access, _step_reagent_deletion_visible)
    resource_types.register("session", "ccrv.Session", _session_access)
    resource_types.register("time_keeper", "ccrv.TimeKeeper", _time_keeper_access)
