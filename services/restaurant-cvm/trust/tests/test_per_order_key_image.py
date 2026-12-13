"""RED test — per-order key images (issue: cross-order linkability).

The gate currently derives the key image as ``I = x_s * H(P_s)``: deterministic
per *key*. That means the same vendor's proof for order A and for order B carry
the SAME 33-byte image, so any observer with the public feed can count "this
member signed 40 orders" without ever learning which member it was. ADR-0001 D10
chose per-order scoping and warned about exactly this; the implementation does
not do it.

The fix is the exchange engine's ``#24``: domain-separate the hash-to-curve by
the message, ``I = x_s * H(m, P_s)``, and dedup on the pair (order, key image).

This test is written to FAIL against the current engine and pass after the port.
It must fail for the LINKABILITY reason, not for an import or fixture error.
"""
from __future__ import annotations

import copy
import json
import os
import time

import pytest

from trust.curve import generate_key_pair
from trust.gate import R_ALREADY_PROVEN, OrderGate, reset_gates, verify_order_proof
from trust.prover import bound_message, build_proof
from trust.trustset import set_content_hash

_TRUST_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SET_PATH = os.path.join(_TRUST_DIR, "sets", "burger-vendors-berlin.json")
_KEYS_PATH = os.path.join(_TRUST_DIR, "tests", "keys.local.json")


@pytest.fixture(scope="session")
def world():
    set_doc = json.load(open(_SET_PATH, "r", encoding="utf-8"))
    keys = json.load(open(_KEYS_PATH, "r", encoding="utf-8"))
    policy = {
        "required": True,
        "k_min": 4,
        "set_slug": set_doc["set_id"],
        "set_file": "burger-vendors-berlin.json",
        "seen_scope": "order",
        "expiry_s": 3600,
        "verifier_id": keys["verifier_id"],
    }
    return {"set_doc": set_doc, "keys": keys, "policy": policy}


def _order(order_id, total_sats=27900):
    return {"order_id": order_id, "total_sats": total_sats}


def _member_keys(keys, n=4):
    return [m["public_key"] for m in keys["members"][:n]]


def _proof(world, order, member_index=2, ring=None):
    member = world["keys"]["members"][member_index]
    return build_proof(
        member_secret_hex=member["secret"],
        member_public_key_hex=member["public_key"],
        ring_hex=ring or _member_keys(world["keys"], 4),
        set_doc=world["set_doc"],
        policy=world["policy"],
        expected_order=order,
    )


# ---------------------------------------------------------------------------
# 1. THE DEFECT: one signer, two orders, two identical images
# ---------------------------------------------------------------------------

def test_same_signer_gets_different_key_images_for_different_orders(world):
    """Cross-order unlinkability.

    Two proofs from the SAME member for two DIFFERENT orders must not share a
    key image. While they do, a public observer can link every order a given
    vendor ever signed — which is the exact trade ADR-0001 D10 said the design
    takes per surface, and the UI is not permitted to imply otherwise.
    """
    reset_gates()
    member = world["keys"]["members"][2]
    proof_a = _proof(world, _order("order-A"), member_index=2)
    proof_b = _proof(world, _order("order-B"), member_index=2)

    assert proof_a["key_image"] != proof_b["key_image"], (
        "same signer produced the SAME key image on two different orders — "
        "proofs are linkable across orders. Key image must be "
        "I = x_s * H(m, P_s), domain-separated by the signed message."
    )


def test_different_signers_still_get_different_images(world):
    """The per-order change must not collapse distinct signers together."""
    reset_gates()
    order = _order("order-same")
    proof_2 = _proof(world, order, member_index=2)
    proof_3 = _proof(world, order, member_index=3)
    assert proof_2["key_image"] != proof_3["key_image"]


# ---------------------------------------------------------------------------
# 2. Both proofs must still verify — the change is not a weakening
# ---------------------------------------------------------------------------

def test_both_per_order_proofs_verify(world):
    reset_gates()
    order_a = _order("order-A")
    order_b = _order("order-B")
    proof_a = _proof(world, order_a, member_index=2)
    proof_b = _proof(world, order_b, member_index=2)

    ok_a, reason_a, _ = verify_order_proof(
        proof=proof_a, policy=world["policy"], expected_order=order_a)
    assert ok_a is True, reason_a
    ok_b, reason_b, _ = verify_order_proof(
        proof=proof_b, policy=world["policy"], expected_order=order_b)
    assert ok_b is True, reason_b


def test_key_image_is_deterministic_within_one_order(world):
    """Same signer, same order -> same image (so replay defence still works)."""
    reset_gates()
    order = _order("order-det")
    proof_1 = _proof(world, order, member_index=2)
    proof_2 = _proof(world, order, member_index=2)
    assert proof_1["key_image"] == proof_2["key_image"]


# ---------------------------------------------------------------------------
# 3. Replay defence must survive the change
# ---------------------------------------------------------------------------

def test_same_proof_twice_for_one_order_is_still_already_proven(world):
    reset_gates()
    order = _order("order-replay")
    proof = _proof(world, order)
    first = verify_order_proof(proof=proof, policy=world["policy"],
                               expected_order=order)
    assert first[0] is True, first[1]
    second = verify_order_proof(proof=proof, policy=world["policy"],
                                expected_order=order)
    assert second[0] is False and second[1] == R_ALREADY_PROVEN


def test_same_member_on_two_orders_is_not_blocked_as_replay(world):
    """The seen-set is scoped per order, so a second order is NOT a replay.

    This is the pair the change exists for: unlinkable images must not turn a
    legitimate second order into a refusal.
    """
    reset_gates()
    order_a = _order("order-A")
    order_b = _order("order-B")
    proof_a = _proof(world, order_a, member_index=2)
    proof_b = _proof(world, order_b, member_index=2)
    a = verify_order_proof(proof=proof_a, policy=world["policy"],
                           expected_order=order_a)
    assert a[0] is True, a[1]
    b = verify_order_proof(proof=proof_b, policy=world["policy"],
                           expected_order=order_b)
    assert b[0] is True, b[1]


# ---------------------------------------------------------------------------
# 4. Soundness untouched: a copied image from another order must not verify
# ---------------------------------------------------------------------------

def test_image_from_another_order_does_not_verify(world):
    """Splicing order A's key image into a proof re-bound to order B must fail.

    With the image derived from the message, a foreign image is simply wrong
    arithmetic — the ring does not close.
    """
    reset_gates()
    order_a = _order("order-A")
    order_b = _order("order-B")
    proof_a = _proof(world, order_a, member_index=2)
    proof_b = _proof(world, order_b, member_index=2)

    spliced = copy.deepcopy(proof_b)
    spliced["key_image"] = proof_a["key_image"]
    spliced["message_fields"]["key_image"] = proof_a["key_image"]

    ok, reason, _ = verify_order_proof(
        proof=spliced, policy=world["policy"], expected_order=order_b)
    assert ok is False, "a key image from another order was accepted"


# ---------------------------------------------------------------------------
# 5. The non-member attack must stay refused (regression guard)
# ---------------------------------------------------------------------------

def test_non_member_attack_still_refused(world):
    from trust.lsag import sign
    from trust.prover import build_message_fields, key_image_for, order_binding

    reset_gates()
    attacker_sk, attacker_pk = generate_key_pair()
    scraped = _member_keys(world["keys"], 3)
    ring = [attacker_pk.hex(), *scraped]
    order = _order("order-attack")

    set_doc = world["set_doc"]
    set_hash = set_content_hash(set_doc)
    mf = build_message_fields(
        expected_order=order, policy=world["policy"], set_doc=set_doc,
        set_hash=set_hash, expiry=int(time.time()) + 3600,
        key_image_hex="00" * 33)
    ki = key_image_for(attacker_sk.hex(), attacker_pk.hex(),
                       order_binding(mf)).hex()
    mf["key_image"] = ki
    sig = sign(bound_message(mf), [bytes.fromhex(pk) for pk in ring], 0,
               attacker_sk, image_domain=order_binding(mf))
    proof = {
        "c_0": sig.c0.hex(),
        "s": [r.hex() for r in sig.responses],
        "ring": ring,
        "key_image": ki,
        "set_id": set_doc["set_id"],
        "set_hash": set_hash,
        "created_at": int(time.time()),
        "expiry": int(time.time()) + 3600,
        "message_fields": mf,
    }
    ok, reason, _ = verify_order_proof(
        proof=proof, policy=world["policy"], expected_order=order)
    assert ok is False and reason == "not-in-set"
