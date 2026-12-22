#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""Q3 改写专项诊断子集派生（冻结脚本，不改官方 BEIR 300 题）。

从 BEIR SciFact 300 题按固定种子抽取 60 题，每 15 题应用一种确定性扰动：
- mention：前置 @beir_bot 提及（验证 L0 去 mention）
- whitespace：空格噪声（验证 L0 归一）
- long_message：长背景包裹（>300 字符，验证问题段抽取）
- typo：非实体/非否定单词相邻字母颠倒（验证受控改写纠错但不丢约束）
输出：rewrite_diagnostic_cases.json（含版本/哈希/原题号映射/逐题 gold）。
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DATASETS = Path("/Users/jaytu/agent-server/apps/rag-server/eval_datasets/beir-scifact")
SOLVE = Path(__file__).resolve().parent
OUT = SOLVE / "rewrite_diagnostic_cases.json"
VERSION = "rewrite-diag-60-seed20261220"
SEED = 20261220
PER_GROUP = 15
TYPOS = {
    "patients": "pateints",
    "treatment": "treatmnet",
    "cells": "clles",
    "protein": "protien",
    "disease": "disesae",
    "effect": "effcet",
    "these": "thsee",
    "which": "whcih",
    "with": "wtih",
    "from": "form",
    "have": "hvae",
    "been": "bene",
    "significantly": "significnatly",
    "expression": "exprsesion",
    "mutation": "mutaiton",
    "receptor": "recpetor",
}
LONG_FILLER = (
    "We are preparing a systematic literature review for a biomedical seminar. "
    "The team has collected several recent papers about cellular signaling, "
    "immune response and clinical outcomes, and we want to verify the following claim "
    "against the available abstract corpus before writing our report. "
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def typo_transform(text: str) -> tuple[str, str]:
    for word, typo in TYPOS.items():
        pattern = re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE)
        if pattern.search(text):
            replaced = pattern.sub(lambda m: typo.capitalize() if m.group(0)[:1].isupper() else typo, text, count=1)
            return replaced, f"{word}->{typo}"
    words = re.findall(r"[A-Za-z]{5,}", text)
    for word in words:
        if word.lower() in TYPOS:
            continue
        # 交换第 2/3 位字母
        typo = word[0] + word[2] + word[1] + word[3:]
        return re.sub(rf"\b{re.escape(word)}\b", typo, text, count=1), f"{word}->{typo}"
    return text + " ", "trailing_space"


def transform(kind: str, question: str) -> tuple[str, dict[str, Any]]:
    if kind == "mention":
        return f"@beir_bot   {question}", {}
    if kind == "whitespace":
        noisy = re.sub(r" ", "   ", question)
        return f"  {noisy}  ", {}
    if kind == "long_message":
        msg = LONG_FILLER + question + " ?"
        return msg, {"original_chars": len(question), "wrapped_chars": len(msg)}
    if kind == "typo":
        typo_q, change = typo_transform(question)
        return typo_q, {"change": change}
    raise ValueError(kind)


def main() -> int:
    cases = [
        json.loads(line)
        for line in (DATASETS / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cases_by_key = {str(c["case_key"]): c for c in cases}
    all_keys = sorted(cases_by_key, key=lambda x: int(x))
    rng = random.Random(SEED)
    picked = rng.sample(all_keys, PER_GROUP * 4)
    picked.sort(key=lambda x: int(x))
    gold_v2 = json.loads((SOLVE / "gold_evidence_v2.json").read_text(encoding="utf-8"))["cases"]
    kinds = ["mention"] * PER_GROUP + ["whitespace"] * PER_GROUP + ["long_message"] * PER_GROUP + ["typo"] * PER_GROUP
    out_cases: list[dict[str, Any]] = []
    for idx, (key, kind) in enumerate(zip(picked, kinds, strict=True)):
        case = cases_by_key[key]
        original = str(case.get("question") or "")
        transformed, meta = transform(kind, original)
        out_cases.append(
            {
                "diag_key": f"diag{idx + 1:03d}",
                "source_case_key": key,
                "transform": kind,
                "original_question": original,
                "question": transformed,
                "transform_meta": meta,
                "slices": list(case.get("slices") or []),
                "gold_evidence_v2": gold_v2.get(key, []),
            }
        )
    payload = {
        "version": VERSION,
        "derived_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "seed": SEED,
        "source_dataset": {
            "slug": "beir-scifact",
            "version": "1.1",
            "cases_sha256": sha256(DATASETS / "cases.jsonl"),
            "qrels_sha256": sha256(DATASETS / "qrels.tsv"),
        },
        "count": len(out_cases),
        "transform_counts": {k: sum(1 for c in out_cases if c["transform"] == k) for k in kinds[:4] if False} or {},
        "policy": "不改官方 BEIR 300 题；本文件为独立冻结诊断切片，不混入官方主指标",
        "cases": out_cases,
    }
    payload["transform_counts"] = {
        kind: sum(1 for c in out_cases if c["transform"] == kind)
        for kind in ("mention", "whitespace", "long_message", "typo")
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    meta = {
        "version": VERSION,
        "path": str(OUT),
        "sha256": sha256(OUT),
        "count": len(out_cases),
        "transform_counts": payload["transform_counts"],
        "seed": SEED,
    }
    (SOLVE / "rewrite_diagnostic_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
