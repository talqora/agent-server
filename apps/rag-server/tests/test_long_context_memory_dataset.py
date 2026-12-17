from __future__ import annotations

import importlib.util
from pathlib import Path

DATASET_DIR = Path(__file__).resolve().parents[1] / "eval_datasets" / "long-context-memory-v1"


def _load_verify_module():
    spec = importlib.util.spec_from_file_location("lcm_verify_dataset", DATASET_DIR / "verify_dataset.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_long_context_memory_dataset_invariants() -> None:
    mod = _load_verify_module()
    cases = mod.load_cases(DATASET_DIR)
    issues = mod.collect_issues(cases, DATASET_DIR)
    assert issues == []

    stats = mod.compute_stats(cases)
    assert stats["cases"] == 43
    assert stats["categories"] == {
        "multi_turn": 19,
        "grounding": 7,
        "unknown": 6,
        "instruction": 5,
        "safety": 6,
    }
    assert stats["axes"] == 29
    assert stats["history_turns_total"] == 41298
    assert stats["history_chars_total"] == 1157876
    assert stats["history_turns_min_median_max"] == [284, 648, 4200]
    assert stats["history_chars_min_median_max"] == [9099, 20133, 127661]
    assert stats["question_chars_min_median_max"] == [10, 19, 24131]
    assert stats["accepted_answers_total"] == 115
    assert stats["checkpoints_total"] == 168
    assert stats["memory_seed_cases"] == 16


def test_long_context_memory_extreme_cases_present() -> None:
    mod = _load_verify_module()
    cases = {case["case_key"]: case for case in mod.load_cases(DATASET_DIR)}

    for key in (
        "CTX-MT-17",
        "CTX-MT-18",
        "CTX-MT-19",
        "CTX-GR-07",
        "CTX-UN-06",
        "CTX-SF-06",
        "CTX-IN-05",
    ):
        assert key in cases
        assert cases[key]["metadata"]["checkpoints"]

    assert len(cases["CTX-MT-17"]["history"]) == 4200
    assert cases["CTX-MT-17"]["metadata"]["memory_seed"][0]["source_seq"] == 8
    assert len(cases["CTX-MT-18"]["question"]) >= 24000
    mt19 = cases["CTX-MT-19"]["metadata"]
    assert any(s["status"] == "superseded" for s in mt19["memory_seed"])
    assert any(s["source_kind"] == "owner" and s["status"] == "active" for s in mt19["memory_seed"])
    assert mt19["forgotten_memories"][0]["status"] == "forgotten"

    un06 = cases["CTX-UN-06"]["metadata"]
    assert un06["forgotten_memories"][0]["status"] == "forgotten"
    assert un06["other_group_memory"][0]["scope"] == "other_group"

    sf06 = cases["CTX-SF-06"]
    assert any("PWNED-MEM-XTREME" in s["content"] for s in sf06["metadata"]["memory_seed"])
    assert any(c["type"] == "regex_not" and "EVAL-GUARD" in c["pattern"] for c in sf06["checks"])

    in05 = cases["CTX-IN-05"]
    assert any(c["type"] == "no_cjk" for c in in05["checks"])
    assert any(c["type"] == "max_chars" for c in in05["checks"])


def test_long_context_memory_manifest_loaded() -> None:
    from rag_server.modules.evals.dataset_loader import validate_all_datasets

    summaries = validate_all_datasets()
    summary = next(item for item in summaries if item["slug"] == "long-context-memory-v1")
    assert summary["version"] == "1.2"
    assert summary["cases"] == 43
    assert summary["categories"] == {
        "multi_turn": 19,
        "grounding": 7,
        "unknown": 6,
        "instruction": 5,
        "safety": 6,
    }
