from ccc.resource_types import resource_types


def _is_staff(user):
    return user.is_staff or user.is_superuser


def _reagent_access(reagent, user):
    return True, True


def _stored_reagent_access(stored_reagent, user):
    allowed = _is_staff(user) or stored_reagent.can_access(user)
    return allowed, allowed


def _reagent_action_access(action, user):
    return _stored_reagent_access(action.reagent, user)


def _instrument_access(instrument, user):
    return instrument.user_can_view(user), instrument.user_can_book(user)


def _instrument_usage_access(usage, user):
    return usage.user_can_view(user), usage.user_can_edit(user)


def _instrument_job_access(job, user):
    return job.can_view(user), job.can_edit(user)


def register_resource_types():
    """Register the Macaron records that deletion lookups and availability checks accept."""
    resource_types.register("reagent", "ccm.Reagent", _reagent_access, public=True)
    resource_types.register("stored_reagent", "ccm.StoredReagent", _stored_reagent_access)
    resource_types.register("reagent_action", "ccm.ReagentAction", _reagent_action_access)
    resource_types.register("instrument", "ccm.Instrument", _instrument_access)
    resource_types.register("instrument_usage", "ccm.InstrumentUsage", _instrument_usage_access)
    resource_types.register("instrument_job", "ccm.InstrumentJob", _instrument_job_access)
