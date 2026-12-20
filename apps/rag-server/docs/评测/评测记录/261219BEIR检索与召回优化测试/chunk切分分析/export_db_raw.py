#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""从本地 PostgreSQL 导出 261219 BEIR 检索与召回优化测试相关原始数据。

导出范围：
- rag.agent_eval_datasets：dataset_id in (3, 9)（BEIR SciFact + zh-business-golden-v0）
- rag.agent_eval_cases：dataset_id in (3, 9)
- rag.agent_eval_corpus：dataset_id in (3, 9)
- rag.agent_eval_runs：dataset_id in (3, 9)（含历史基线/探索/官方/复跑 run）
- rag.agent_eval_results：上述 runs 的全部逐题结果（按 run 分批流式导出）
- rag.knowledge_base_documents / rag.knowledge_base_chunks：评测租户 KB 37(v1) 与 KB 38(v2)
- rag.knowledge_bases：KB 37/38
- rag.alembic_version：当前 schema 版本

每行一条 `row_to_json(t)::text`（PostgreSQL 原样字段/类型，不做二次加工）；大文件 gzip 压缩。
输出目录：chunk切分分析/archive/db_raw/
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

from agent_core.db import make_engine
from rag_server.settings import get_settings

HERE = Path(__file__).resolve().parent
OUT = HERE / "archive" / "db_raw"
SOLVE = HERE.parent / "00-测试方案与场景确认"
DATASET_IDS = (3, 9)
KB_IDS = (37, 38)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_rows(path: Path, rows: list[str], *, compress: bool = True, append: bool = False) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "ab" if append else "wb"
    with path.open(mode) as raw:
        if compress:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6, mtime=0) as gz:
                for line in rows:
                    gz.write((line.rstrip("\n") + "\n").encode("utf-8"))
        else:
            for line in rows:
                raw.write((line.rstrip("\n") + "\n").encode("utf-8"))
    return len(rows)


async def main() -> int:
    settings = get_settings()
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = json.loads((SOLVE / "selected_runs.json").read_text(encoding="utf-8"))
    official_ids = sorted(
        [int(x["run_id"]) for x in cfg["beir_official_runs"]]
        + [int(x["run_id"]) for x in cfg["zh_golden_v0_runs"]]
    )
    eng = make_engine(settings.database_url)
    manifest: dict[str, Any] = {
        "captured_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "database": "agent_server (PostgreSQL, schema=rag)",
        "export_script": "chunk切分分析/export_db_raw.py",
        "encoding": "utf-8",
        "row_format": "jsonl: each line is PostgreSQL row_to_json(row)::text; .gz files are gzip-compressed JSONL",
        "filters": {
            "agent_eval_datasets": "id in (3, 9)",
            "agent_eval_cases": "dataset_id in (3, 9)",
            "agent_eval_corpus": "dataset_id in (3, 9)",
            "agent_eval_runs": "dataset_id in (3, 9)",
            "agent_eval_results": "run_id in (dataset 3/9 all runs)",
            "knowledge_bases": "id in (37, 38)",
            "knowledge_base_documents": "kb_id in (37, 38)",
            "knowledge_base_chunks": "kb_id in (37, 38)",
        },
        "official_run_ids": official_ids,
        "files": [],
    }
    try:
        async with eng.connect() as conn:
            # schema version
            ver = (await conn.execute(text("select version_num from rag.alembic_version"))).all()
            ver_path = OUT / "rag.alembic_version.json"
            ver_path.write_text(
                json.dumps([dict(r._mapping) for r in ver], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            # datasets
            rows = (
                await conn.execute(
                    text(
                        "select row_to_json(t)::text from (select * from rag.agent_eval_datasets "
                        "where id = any(:ids) order by id) t"
                    ),
                    {"ids": list(DATASET_IDS)},
                )
            ).scalars().all()
            p = OUT / "agent_eval_datasets.jsonl"
            p.write_text("\n".join(rows) + "\n", encoding="utf-8")
            manifest["files"].append({"file": p.name, "table": "rag.agent_eval_datasets", "rows": len(rows), "encoding": "plain"})

            # cases
            for ds in DATASET_IDS:
                rows = (
                    await conn.execute(
                        text(
                            "select row_to_json(t)::text from (select * from rag.agent_eval_cases "
                            "where dataset_id=:ds order by order_index, id) t"
                        ),
                        {"ds": ds},
                    )
                ).scalars().all()
                p = OUT / f"agent_eval_cases.dataset_{ds}.jsonl.gz"
                write_rows(p, rows)
                manifest["files"].append({"file": p.name, "table": "rag.agent_eval_cases", "dataset_id": ds, "rows": len(rows), "encoding": "gzip"})

            # corpus
            for ds in DATASET_IDS:
                rows = (
                    await conn.execute(
                        text(
                            "select row_to_json(t)::text from (select * from rag.agent_eval_corpus "
                            "where dataset_id=:ds order by id) t"
                        ),
                        {"ds": ds},
                    )
                ).scalars().all()
                p = OUT / f"agent_eval_corpus.dataset_{ds}.jsonl.gz"
                write_rows(p, rows)
                manifest["files"].append({"file": p.name, "table": "rag.agent_eval_corpus", "dataset_id": ds, "rows": len(rows), "encoding": "gzip"})

            # runs
            run_rows = (
                await conn.execute(
                    text(
                        "select row_to_json(t)::text from (select * from rag.agent_eval_runs "
                        "where dataset_id = any(:ds) order by id) t"
                    ),
                    {"ds": list(DATASET_IDS)},
                )
            ).scalars().all()
            p = OUT / "agent_eval_runs.dataset_3_9.jsonl.gz"
            write_rows(p, run_rows)
            manifest["files"].append({"file": p.name, "table": "rag.agent_eval_runs", "dataset_ids": list(DATASET_IDS), "rows": len(run_rows), "encoding": "gzip"})

            # get run id list per dataset (simple query, no join)
            run_meta: list[dict[str, Any]] = []
            for ds in DATASET_IDS:
                ids = (
                    await conn.execute(
                        text("select id from rag.agent_eval_runs where dataset_id=:ds order by id"),
                        {"ds": ds},
                    )
                ).scalars().all()
                run_meta.append({"dataset_id": ds, "run_ids": [int(x) for x in ids]})

            # results: stream per run to avoid large temp/sort in PG
            for item in run_meta:
                ds = item["dataset_id"]
                ids = item["run_ids"]
                p = OUT / f"agent_eval_results.dataset_{ds}.jsonl.gz"
                # create empty gz append stream
                append = False
                total = 0
                for rid in ids:
                    rows = (
                        await conn.execute(
                            text(
                                "select row_to_json(t)::text from (select * from rag.agent_eval_results "
                                "where run_id=:rid order by order_index nulls last, trial_index nulls last, id) t"
                            ),
                            {"rid": rid},
                        )
                    ).scalars().all()
                    with p.open("ab" if append else "wb") as raw:
                        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6, mtime=0) as gz:
                            for line in rows:
                                gz.write((line.rstrip("\n") + "\n").encode("utf-8"))
                    append = True
                    total += len(rows)
                    print(f"exported dataset={ds} run={rid} rows={len(rows)} (dataset total={total})", flush=True)
                manifest["files"].append(
                    {
                        "file": p.name,
                        "table": "rag.agent_eval_results",
                        "dataset_id": ds,
                        "run_ids": ids,
                        "rows": total,
                        "encoding": "gzip",
                    }
                )

            # knowledge bases / documents / chunks for KB 37,38
            rows = (
                await conn.execute(
                    text("select row_to_json(t)::text from (select * from rag.knowledge_bases where id = any(:ids) order by id) t"),
                    {"ids": list(KB_IDS)},
                )
            ).scalars().all()
            p = OUT / "knowledge_bases.kb_37_38.jsonl"
            p.write_text("\n".join(rows) + "\n", encoding="utf-8")
            manifest["files"].append({"file": p.name, "table": "rag.knowledge_bases", "rows": len(rows), "encoding": "plain"})

            for kb in KB_IDS:
                rows = (
                    await conn.execute(
                        text(
                            "select row_to_json(t)::text from (select * from rag.knowledge_base_documents "
                            "where kb_id=:kb order by id) t"
                        ),
                        {"kb": kb},
                    )
                ).scalars().all()
                p = OUT / f"knowledge_base_documents.kb_{kb}.jsonl.gz"
                write_rows(p, rows)
                manifest["files"].append({"file": p.name, "table": "rag.knowledge_base_documents", "kb_id": kb, "rows": len(rows), "encoding": "gzip"})

                rows = (
                    await conn.execute(
                        text(
                            "select row_to_json(t)::text from (select * from rag.knowledge_base_chunks "
                            "where kb_id=:kb order by id) t"
                        ),
                        {"kb": kb},
                    )
                ).scalars().all()
                p = OUT / f"knowledge_base_chunks.kb_{kb}.jsonl.gz"
                write_rows(p, rows)
                manifest["files"].append({"file": p.name, "table": "rag.knowledge_base_chunks", "kb_id": kb, "rows": len(rows), "encoding": "gzip"})

            # schema snapshot of exported tables
            tables = [
                "agent_eval_datasets", "agent_eval_cases", "agent_eval_corpus",
                "agent_eval_runs", "agent_eval_results",
                "knowledge_bases", "knowledge_base_documents", "knowledge_base_chunks",
            ]
            cols = (
                await conn.execute(
                    text(
                        "select table_name,column_name,data_type,is_nullable "
                        "from information_schema.columns where table_schema='rag' and table_name = any(:tables) "
                        "order by table_name, ordinal_position"
                    ),
                    {"tables": tables},
                )
            ).all()
            schema: dict[str, list[dict[str, Any]]] = {}
            for r in cols:
                m = r._mapping
                schema.setdefault(m["table_name"], []).append(
                    {"column": m["column_name"], "type": m["data_type"], "nullable": m["is_nullable"]}
                )
            (OUT / "table_columns.json").write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    finally:
        await eng.dispose()

    # hashes of all output files except manifest/SHA itself
    for item in manifest["files"]:
        p = OUT / item["file"]
        item["bytes"] = p.stat().st_size
        item["sha256"] = sha256(p)
    if (OUT / "table_columns.json").exists():
        p = OUT / "table_columns.json"
        manifest["files"].append({"file": p.name, "table": "schema_snapshot", "rows": None, "encoding": "plain", "bytes": p.stat().st_size, "sha256": sha256(p)})
    if (OUT / "rag.alembic_version.json").exists():
        p = OUT / "rag.alembic_version.json"
        manifest["files"].append({"file": p.name, "table": "rag.alembic_version", "rows": None, "encoding": "plain", "bytes": p.stat().st_size, "sha256": sha256(p)})
    manifest["total_files"] = len(manifest["files"])
    manifest["total_bytes"] = sum(int(x.get("bytes") or 0) for x in manifest["files"])
    (OUT / "export_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # SHA256SUMS for db_raw
    lines = []
    for p in sorted(OUT.iterdir()):
        if p.is_file() and p.name != "SHA256SUMS":
            lines.append(f"{sha256(p)}  {p.name}")
    (OUT / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT} files={manifest['total_files']} bytes={manifest['total_bytes']} ({manifest['total_bytes']/1024/1024:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
