"""Repair the E8 caller's manifest reference without changing frozen code.

The saved R77 metadata reproduces the absolute-reference rejection.  This
adapter changes only the reference constructor in that one original method's
private globals.  The original loader still verifies the recorded digest and
canonical project path.  It does not initialize or admit an epoch, launch a
role, or regrade a cell.
"""

from . import mechanism_campaign_eighth_continuation_v3 as original


def relative_reference(path, pin):
    """Preserve the exact canonical file and digest in repository-relative form."""
    canonical = original.absolute(path)
    return original.reference(canonical.relative_to(original.ROOT), pin)


def audit_handoff_sidecars(epoch, execution, plan, cell, row):
    """Run the unchanged audit with a local replacement for its ref constructor."""
    audit = original.isolated(
        original.Epoch.audit_handoff_sidecars,
        reference=relative_reference,
    )
    return audit(epoch, execution, plan, cell, row)
