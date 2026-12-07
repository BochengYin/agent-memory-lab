"""Bridge only verified logical R77 history before legacy physical-round loading."""

from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_eighth_continuation_v3 as previous


EPOCH = previous.CAMPAIGN / "continuation-009"
ROUND = 77
DIRECTORY = previous.CAMPAIGN / "rounds/round-077"
STITCH = EPOCH / "r77-stitched-001"
require = previous.require


def _verified_stitch(round_dir, anchor, verify_stitch):
    require(previous.absolute(round_dir) == previous.absolute(DIRECTORY),
            "logical R77 history must retain its original round coordinates")
    # Legacy anchors refer to one physical request; no such request represents
    # both R77 segments. Never reinterpret one as a logical anchor.
    require(anchor is None, "a physical predecessor anchor cannot stand in for the R77 stitch")
    proof = verify_stitch()
    require(type(proof) is previous.first.Predecessor,
            "R77 history needs the independently verified stitch Predecessor")
    require(proof.closed_ref["path"] == str(STITCH / "closed.json")
            and proof.closure_ref["path"] == str(STITCH / "controller-closure.json")
            and proof.plan["round_number"] == ROUND
            and tuple(row["cell_id"] for row in proof.plan["cells"]) == previous.ORDER
            and tuple(row["cell_id"] for row in proof.closed["cells"]) == previous.ORDER,
            "the stitch must cover the exact four logical conditions in original order")
    return proof


def native_epoch(campaign, freeze, *, verify_stitch, verify_historical_ordinary, authority):
    """Retain original history logic except the separately verified two-segment R77.

    The caller owns admission, immutable source pins and these three callbacks.
    This function constructs metadata functions only. It does not dispatch an
    arm, evaluate a test, rewrite the original STOP, or synthesize physical data.
    """
    require(all(callable(fn) for fn in (verify_stitch, verify_historical_ordinary, authority)),
            "the admitted core must provide its verified metadata callbacks")

    def history_round(round_dir, number, ordinary, *, anchor=None):
        if number == ROUND:
            # second.native_epoch calls this before ordinary(), which would
            # otherwise open execution-001 and reject the original STOP.
            return _verified_stitch(round_dir, anchor, verify_stitch)
        return previous.old.history_round(round_dir, number, ordinary, anchor=anchor)

    facade = SimpleNamespace(**{**vars(campaign), "_authority": authority})
    return previous.isolated(
        previous.second.native_epoch,
        history_round=history_round,
        _metadata_closed=verify_historical_ordinary,
    )(facade, freeze)


def predecessor(round_dir, number, *, verify_stitch, ordinary, anchor=None):
    """Use the same R77 seam for reporting/publication history metadata."""
    if number == ROUND:
        return _verified_stitch(round_dir, anchor, verify_stitch)
    return ordinary(round_dir, number, anchor=anchor)
