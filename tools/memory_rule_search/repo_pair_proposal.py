"""Choose a single-card policy change using public input contrasts only."""

from hashlib import sha256
from itertools import combinations

from .loop import digest
from .policy import BASE_POLICY, POLICY_DOMAINS, packets, select, validate_policy
from .proposer import propose


def _card_hashes(selection):
    return [card.content_sha256 for card in selection.cards]


def _packet_hashes(role_packets):
    return {role: sha256(body.encode("utf-8")).hexdigest() for role, body in role_packets.items()}


def choose_proposal(incumbent, cases, encode, tried):
    """Return the winner, its selections by case ID, and body-free trial metadata.

    Each case is (original plan metadata, public task text, admitted bank).
    Prefer candidates that change the two role packets in more cases, using the
    existing proposer's order for ties. The old plan's per-case card union
    bounds both arms. Outcomes and private evaluation data are not inputs.
    """
    incumbent = validate_policy(incumbent)
    if incumbent["max_cards"] != 1:
        raise ValueError("the incumbent must cap delivery at one card")
    original_incumbent = incumbent == {**BASE_POLICY, "max_cards": 1}

    prepared = {}
    for meta, task, bank in cases:
        case_id = meta["case_id"]
        if case_id in prepared:
            raise ValueError("duplicate paired proposal case")
        original = meta["selection"]
        allowed = set(original["max1"]["card_sha256s"] + original["max2"]["card_sha256s"])
        base = select(incumbent, bank, task, encode)
        base_hashes = _card_hashes(base)
        if not set(base_hashes) <= allowed:
            raise ValueError("incumbent selects cards outside the original authorized case")
        base_bytes = base.body.encode("utf-8")
        if original_incumbent and (
                base_hashes != original["max1"]["card_sha256s"]
                or sha256(base_bytes).hexdigest() != original["max1"]["body_sha256"]
                or len(base_bytes) != original["max1"]["body_bytes"]):
            raise ValueError("incumbent inputs differ from the original single-card plan")
        base_packets = packets(incumbent, base)
        prepared[case_id] = task, bank, allowed, base_hashes, base_packets, _packet_hashes(base_packets)
    if not prepared:
        raise ValueError("at least one frozen paired proposal case is required")

    widths = [len(domain) - 1 for domain in POLICY_DOMAINS.values()]
    limit = sum(widths) + sum(left * right for left, right in combinations(widths, 2))
    candidates = propose(incumbent, {}, tried, limit=limit)
    alternatives = []
    best = None
    best_coverage = 0
    for candidate in candidates:
        policy = candidate["policy"]
        changes = candidate["changes"]
        if len(changes) != 1 or policy["max_cards"] != 1:
            continue
        selections, rows, unapproved = {}, {}, []
        for case_id, (task, bank, allowed, base_hashes, base_packets, base_packet_hashes) in prepared.items():
            picked = select(policy, bank, task, encode)
            hashes = _card_hashes(picked)
            if not set(hashes) <= allowed:
                unapproved.append(case_id)
            variant_packets = packets(policy, picked)
            rows[case_id] = {
                "base_card_sha256s": base_hashes,
                "variant_card_sha256s": hashes,
                "changed_roles": [role for role, before in base_packets.items()
                                  if variant_packets[role] != before],
                "base_packet_sha256s": base_packet_hashes,
                "variant_packet_sha256s": _packet_hashes(variant_packets),
            }
            selections[case_id] = picked
        coverage = sum(bool(row["changed_roles"]) for row in rows.values())
        status = "unapproved_cards" if unapproved else "eligible" if coverage else "identical_packets"
        alternatives.append({"policy_sha256": digest(policy), "change": changes[0],
                             "changed_pair_count": coverage, "status": status,
                             "unapproved_case_ids": unapproved})
        if status == "eligible" and coverage > best_coverage:
            best = candidate, selections, rows
            best_coverage = coverage

    if best is None:
        raise ValueError("no new single-field proposal changes an authorized role packet")
    candidate, selections, rows = best
    counts = {status: sum(row["status"] == status for row in alternatives)
              for status in ("eligible", "identical_packets", "unapproved_cards")}
    return candidate, selections, {
        "ranking": "changed_pair_count_then_existing_proposer_order",
        "outcome_feedback_used": False,
        "incumbent_policy_sha256": digest(incumbent),
        "selected_policy_sha256": digest(candidate["policy"]),
        "case_count": len(prepared),
        "changed_pair_count": best_coverage,
        "changed_card_pair_count": sum(row["base_card_sha256s"] != row["variant_card_sha256s"]
                                       for row in rows.values()),
        "candidate_dimensions": sorted({row["change"]["field"] for row in alternatives}),
        "candidate_counts": counts,
        "alternatives": alternatives,
        "cases": rows,
    }
