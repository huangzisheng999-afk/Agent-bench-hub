"""Offline contracts for experimental, source-labelled version comparisons."""
from copy import deepcopy
import hashlib

import pytest

import evaluate_version_panel as panel


@pytest.fixture
def trial():
    source = "synthetic"
    a = "sample-plus-2026-01-01"
    b = "sample-plus-2026-02-10"
    number = 0

    def session(model, vector, query=False):
        nonlocal number
        rows = []
        for prompt, text in zip(panel.DESIGN["prompts"], vector, strict=True):
            number += 1
            rows.append(dict(prompt=prompt, status="ok", httpStatus=200, finish="stop",
                             reply=hashlib.sha256(str(number).encode()).hexdigest(),
                             choices=text, wireState="sent", modelMatch=True, protocolOK=True,
                             at=f"2026-12-01T01:02:{number:02d}+08:00"))
        return dict(request=model, source=source, design=deepcopy(panel.DESIGN), rows=rows,
                    split="query" if query else "reference")

    bank = dict(classes=[dict(model=m, captures=[session(m, [letter*12]*4),
                                                session(m, [letter*11+"C"]*4)])
                         for m, letter in [(a, "A"), (b, "B")]],
                design=deepcopy(panel.DESIGN), source=source, rule=deepcopy(panel.RULE))
    # Claim the other label. Matching must be blind to the claim.
    return bank, session(b, ["A"*11+"D"]*4, True)


def test_blind_with_provenance(trial):
    bank, query = trial
    r = panel.evaluate(bank, [query])
    assert r["results"][0]["observation"] == r["labels"][0] != query["request"]
    assert r["results"][0]["behaviorMatchesClaim"] is False
    assert r["source"] == bank["source"] and not r["promotesBaseline"]
    query.update(request="rolling-alias", source="another provider")
    bank["classes"].reverse()
    result = panel.evaluate(bank, [query])["results"][0]
    assert result["observation"] == r["labels"][0] and not result["sameSource"]
    assert result["behaviorMatchesClaim"] is None
    assert result["cautions"] == ["uncalibrated_source", "alias_or_out_of_bank"]


def test_identical_session_not_new_support(trial):
    bank, query = trial
    for row in query["rows"]:
        row["choices"] = "A"*12
    result = panel.evaluate(bank, [query])["results"][0]
    assert result["observation"] is None and "identical_session" in result["reasons"]


@pytest.mark.parametrize("key,value", [
    ("finish", "length"), ("modelMatch", False), ("wireState", "unknown"),
    ("protocolOK", False), ("prompt", "other"), ("reply", None),
    ("status", "timeout"), ("choices", "A"*11), ("httpStatus", 500),
    ("at", "2026-11-30T00:00:00+08:00"),
])
def test_exclude_bad_answers(trial, key, value):
    bank, query = trial
    query["rows"][1][key] = value
    with pytest.raises(ValueError):
        panel.evaluate(bank, [query])


def test_replay_and_overlapping_references(trial):
    bank, query = trial
    with pytest.raises(ValueError, match="reused"):
        panel.evaluate(bank, [query, deepcopy(query)])
    for j, capture in enumerate(bank["classes"][1]["captures"]):
        for row in capture["rows"]:
            row["choices"] = "B"*(j+1) + "A"*(11-j)
    result = panel.evaluate(bank, [query])["results"][0]
    assert result["observation"] is None and "unstable_or_overlapping_references" in result["reasons"]


@pytest.mark.parametrize("reason,answer", [
    ("weak_panel_vote", ["A"*12, "A"*12, "D"*12, "D"*12]),
    ("outside_radius", ["ACCD"*3]*4), ("ambiguous", ["AB"*6]*4)
])
def test_abstention(trial, reason, answer):
    bank, query = trial
    for row, value in zip(query["rows"], answer, strict=True):
        row["choices"] = value
    result = panel.evaluate(bank, [query])["results"][0]
    assert reason in result["reasons"] and result["observation"] is None


def test_alias_or_unrelated_references_refused(trial):
    bank, query = trial
    group = bank["classes"][0]
    for invalid in ["sample-plus", "another-2026-02-01", "sample-plus-2026-02-30"]:
        group["model"] = invalid
        for cap in group["captures"]:
            cap["request"] = invalid
        with pytest.raises(ValueError):
            panel.evaluate(bank, [query])


def test_controls_and_source(trial):
    bank, query = trial
    for key, value in [("source", ""), ("design", {}), ("split", "reference"), ("rows", [])]:
        with pytest.raises(ValueError):
            panel.evaluate(bank, [dict(query, **{key:value})])
    with pytest.raises(ValueError):
        panel.evaluate(dict(bank, rule={}), [query])
    bank["classes"][0]["captures"][0]["source"] = "changed"
    with pytest.raises(ValueError):
        panel.evaluate(bank, [query])


def test_strict_answer_grammar():
    assert panel.parse("A B C D\n" * 3) == "ABCD"*3
    for bad in ["ABCD"*3+"!", "ABCD"*4, "answers "+"A"*12, None, 123, ["A"]*12]:
        assert panel.parse(bad) is None


def test_repeated_reference_even_with_different_ids(trial):
    bank, query = trial
    for row in bank["classes"][0]["captures"][1]["rows"]:
        row["choices"] = "A"*12
    with pytest.raises(ValueError, match="duplicate reference"):
        panel.evaluate(bank, [query])


def test_one_novel_panel_does_not_confirm(trial):
    bank, query = trial
    for row in query["rows"][:3]:
        row["choices"] = "A"*12
    result = panel.evaluate(bank, [query])["results"][0]
    assert result["observation"] is not None
    assert result["sensitivity"]["remainingPanels"] == [4]
    assert result["behaviorMatchesClaim"] is None
    assert "too_few_distinct_panels" in result["cautions"]


def test_mask_repeats_can_reverse_or_tie():
    refs = [[["A"*12]*4]*2, [["B"*12]*4]*2]
    for letters in ("AB"*6, "B"*11+"C"):
        q = ["A"*12]*2 + [letters]*2
        assert panel.sensitivity(refs, q, 0)["status"] == "repeat_sensitive"


def test_repeated_query_with_new_ids_has_no_extra_vote(trial):
    bank, query = trial
    copy = deepcopy(query)
    for i, row in enumerate(copy["rows"]):
        row["reply"] = hashlib.sha256(f"replay-{i}".encode()).hexdigest()
    result = panel.evaluate(bank, [query, copy])["results"][1]
    assert result["behaviorMatchesClaim"] is None
    assert "repeated_session" in result["cautions"]
