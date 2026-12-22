#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""导出本次评测运行时全字段原始数据（row_to_json 全列）为 gzip JSONL，校验后上传项目 COS 并回读校验 SHA256。

范围：archive/run_manifest.json 中全部 run + archive/extra_demo_runs.json 中演示 run（不混入正式统计）。
产物目录 /tmp/rag261220bench_cos：
  eval_runs.jsonl.gz / eval_results.jsonl.gz / manifest.json / README.md / SHA256SUMS
上传前缀：评测/261220BEIR检索与召回优化本地模型基准/
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
from sqlalchemy import text  # noqa: E402

from agent_core.db import make_engine, make_session_factory  # noqa: E402
from rag_server.settings import get_settings  # noqa: E402

RECORD = Path(__file__).resolve().parents[1]
ARCHIVE = RECORD / "archive"
OUT = Path("/tmp/rag261220bench_cos")
BUCKET = "talqora-biz-1374053421"
PREFIX = "评测/261220BEIR检索与召回优化本地模型基准/"
PUBLIC_BASE = f"https://{BUCKET}.cos.ap-nanjing.myqcloud.com/"
RECORD_NAME = "261220BEIR检索与召回优化本地模型基准"


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run_ids() -> tuple[list[int], list[int], list[int]]:
    manifest = json.loads((ARCHIVE / "run_manifest.json").read_text(encoding="utf-8"))
    official = sorted(int(r["finalRunId"]) for r in (manifest.get("runs") or []) if r.get("finalRunId") is not None)
    demo: list[int] = []
    extra = ARCHIVE / "extra_demo_runs.json"
    if extra.is_file():
        data = json.loads(extra.read_text(encoding="utf-8"))
        for item in data.get("runs") or []:
            if item.get("runId") is not None:
                demo.append(int(item["runId"]))
    aborted: list[int] = []
    ab = ARCHIVE / "aborted_runs.json"
    if ab.is_file():
        data = json.loads(ab.read_text(encoding="utf-8"))
        for item in data.get("runs") or []:
            if item.get("runId") is not None:
                aborted.append(int(item["runId"]))
    return official, sorted(set(demo) - set(official)), sorted(set(aborted) - set(official) - set(demo))


async def export() -> dict[str, Any]:
    official, demo, aborted = run_ids()
    all_ids = sorted(set(official) | set(demo) | set(aborted))
    OUT.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    engine = make_engine(settings.database_url)
    sf = make_session_factory(engine)
    counts: dict[int, int] = {}
    try:
        async with sf() as session:
            db_runs = (
                await session.execute(
                    text(
                        "SELECT id, status, total_cases, completed_cases FROM rag.agent_eval_runs "
                        "WHERE id = ANY(:ids) ORDER BY id"
                    ),
                    {"ids": all_ids},
                )
            ).mappings().all()
            db_run_map = {int(r["id"]): dict(r) for r in db_runs}
            missing = [rid for rid in all_ids if rid not in db_run_map]
            assert not missing, f"DB missing runs: {missing}"
            runs_gz = OUT / "eval_runs.jsonl.gz"
            with gzip.open(runs_gz, "wt", encoding="utf-8", compresslevel=6) as fh:
                res = await session.execute(
                    text(
                        "SELECT row_to_json(t)::text FROM ("
                        "SELECT * FROM rag.agent_eval_runs WHERE id = ANY(:ids) ORDER BY id"
                        ") t"
                    ),
                    {"ids": all_ids},
                )
                n_runs = 0
                for (line,) in res:
                    fh.write(line + "\n")
                    n_runs += 1
            assert n_runs == len(all_ids), (n_runs, len(all_ids))

            results_gz = OUT / "eval_results.jsonl.gz"
            with gzip.open(results_gz, "wt", encoding="utf-8", compresslevel=6) as fh:
                for rid in all_ids:
                    res = await session.execute(
                        text(
                            "SELECT row_to_json(t)::text FROM ("
                            "SELECT * FROM rag.agent_eval_results WHERE run_id=:rid "
                            "ORDER BY order_index, trial_index, case_id"
                            ") t"
                        ),
                        {"rid": rid},
                    )
                    n = 0
                    for (line,) in res:
                        fh.write(line + "\n")
                        n += 1
                    counts[rid] = n
            for rid in official:
                assert counts[rid] == 300, f"run {rid} results={counts[rid]} != 300"
    finally:
        await engine.dispose()

    # 全字段回读校验
    with gzip.open(OUT / "eval_runs.jsonl.gz", "rt", encoding="utf-8") as fh:
        runs_json = [json.loads(line) for line in fh if line.strip()]
    assert len(runs_json) == len(all_ids)
    total_rows = 0
    content_ctx = 0
    evidence_rows = 0
    sample_fields: list[str] = []
    with gzip.open(OUT / "eval_results.jsonl.gz", "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            total_rows += 1
            if not sample_fields:
                sample_fields = list(row.keys())
            ctx = row.get("retrieved_contexts")
            if isinstance(ctx, list) and any(isinstance(c, dict) and c.get("content") for c in ctx):
                content_ctx += 1
            if (row.get("metrics") or {}).get("candidate_gold_hit") is not None:
                evidence_rows += 1
    expected_total = sum(counts.values())
    assert total_rows == expected_total, (total_rows, expected_total)
    assert "retrieved_contexts" in sample_fields and content_ctx == total_rows

    manifest = {
        "generated_at": now(),
        "record": RECORD_NAME,
        "source": {
            "database": "agent-server PostgreSQL schema=rag",
            "tables": ["rag.agent_eval_runs", "rag.agent_eval_results"],
            "filter": f"run_id IN ({','.join(map(str, all_ids))})",
        },
        "scope": {
            "official_runs": len(official),
            "official_run_ids": official,
            "demo_run_ids": demo,
            "aborted_run_ids": aborted,
            "all_run_ids": all_ids,
            "total_runs_exported": len(runs_json),
            "total_results_exported": total_rows,
            "results_per_official_run": 300,
            "results_with_retrieved_context_content": content_ctx,
            "rows_with_candidate_funnel_metrics": evidence_rows,
        },
        "field_policy": "row_to_json(全列)：保留 retrieved_contexts.content、metrics、trace、case_snapshot、config、eval_spec 等完整字段；非精简版",
        "files": {},
        "verification": {
            "decompress_ok": True,
            "jsonl_parse_ok": True,
            "counts_match_source": True,
            "source_db_run_count": len(all_ids),
            "source_db_result_count": expected_total,
        },
        "notes": [
            "正式统计使用 archive/analysis_summary.json 的正式 run；演示 run 仅用于媒体录制，保留于全字段包但明示 demo_run_ids。",
            "不包含任何 API key、cookie、.env 原文或私密凭证。",
            "本目录与仓库精简 archive/ 互补；全字段原始记录以本 COS 目录为准。",
        ],
    }
    for fn in ("eval_runs.jsonl.gz", "eval_results.jsonl.gz"):
        p = OUT / fn
        manifest["files"][fn] = {
            "bytes": p.stat().st_size,
            "sha256": sha256_file(p),
            "rows": len(runs_json) if fn.startswith("eval_runs") else total_rows,
            "compression": "gzip",
        }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    readme = f"""# {RECORD_NAME} · COS 全字段原始运行时记录

- 生成时间：{manifest['generated_at']}
- 范围：`rag.agent_eval_runs` / `rag.agent_eval_results` 中 Run {','.join(f'#{x}' for x in all_ids)}（{len(all_ids)} 个 run，{total_rows} 条逐题结果）；正式统计 {len(official)} 个 run（{','.join(f'#{x}' for x in official)}），演示 run（{','.join(f'#{x}' for x in demo) or '无'}）仅用于媒体录制、不计入正式统计；中止失败 run（{','.join(f'#{x}' for x in aborted) or '无'}）保留用于审计、不计入正式统计。
- 数据文件（全字段 `row_to_json`，含 `retrieved_contexts.content`、`metrics`、`trace`、`case_snapshot` 等）：
  - `eval_runs.jsonl.gz`（{len(runs_json)} 条）：`{manifest['files']['eval_runs.jsonl.gz']['bytes']:,}` bytes，SHA256 `{manifest['files']['eval_runs.jsonl.gz']['sha256']}`
  - `eval_results.jsonl.gz`（{total_rows} 条，{content_ctx} 条含非空 `retrieved_contexts.content`）：`{manifest['files']['eval_results.jsonl.gz']['bytes']:,}` bytes，SHA256 `{manifest['files']['eval_results.jsonl.gz']['sha256']}`
- 说明 / 清单 / 校验：`README.md` · `manifest.json` · `SHA256SUMS`。
- 解压与校验：
  ```bash
  gzip -dc eval_runs.jsonl.gz | wc -l      # {len(runs_json)}
  gzip -dc eval_results.jsonl.gz | wc -l   # {total_rows}
  shasum -a 256 -c SHA256SUMS --quiet && echo cos-261220-bench-ok
  ```
- 边界：本 COS 包为运行库全字段快照（2026-12-20）；仓库 `archive/` 为精简归档与派生分析数据；原始模型 HTTP 请求/响应体未落盘，不伪造；不含敏感凭证。
- 对应评测记录：`apps/rag-server/docs/评测/评测记录/{RECORD_NAME}/README.md`。
"""
    (OUT / "README.md").write_text(readme, encoding="utf-8")
    lines = []
    for p in sorted(OUT.iterdir()):
        if p.is_file() and p.name != "SHA256SUMS":
            lines.append(f"{sha256_file(p)}  {p.name}")
    (OUT / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("generated", sorted(p.name for p in OUT.iterdir()))
    print("runs", len(runs_json), "results", total_rows, "content_ctx", content_ctx)
    return manifest


def upload() -> None:
    import boto3
    from botocore.config import Config

    text_secret = Path("/Users/jaytu/talqora/secret.md").read_text(errors="replace")
    vals: dict[str, str] = {}
    for line in text_secret.splitlines():
        if not line.lstrip().startswith("|") or "`" not in line:
            continue
        parts = line.split("`")
        if len(parts) >= 4 and parts[1].strip() in ("S3_ACCESS_KEY", "S3_SECRET_KEY"):
            vals[parts[1].strip()] = parts[3].strip()
    assert len(vals.get("S3_ACCESS_KEY", "")) >= 30 and len(vals.get("S3_SECRET_KEY", "")) >= 30
    client = boto3.client(
        "s3",
        endpoint_url="https://cos.ap-nanjing.myqcloud.com",
        region_name="ap-nanjing",
        aws_access_key_id=vals["S3_ACCESS_KEY"],
        aws_secret_access_key=vals["S3_SECRET_KEY"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}, connect_timeout=15, read_timeout=300),
    )
    ctype = {
        "README.md": "text/markdown; charset=utf-8",
        "manifest.json": "application/json; charset=utf-8",
        "SHA256SUMS": "text/plain; charset=utf-8",
        "eval_runs.jsonl.gz": "application/gzip",
        "eval_results.jsonl.gz": "application/gzip",
    }
    order = ["README.md", "manifest.json", "eval_runs.jsonl.gz", "eval_results.jsonl.gz", "SHA256SUMS"]
    for fn in order:
        p = OUT / fn
        client.put_object(Bucket=BUCKET, Key=PREFIX + fn, Body=p.read_bytes(), ContentType=ctype[fn])
        print("uploaded", fn, p.stat().st_size)
    for fn in order:
        url = PUBLIC_BASE + urllib.parse.quote(PREFIX + fn, safe="/")
        with urllib.request.urlopen(url, timeout=120) as resp:
            data = resp.read()
        got = hashlib.sha256(data).hexdigest()
        want = sha256_file(OUT / fn)
        assert got == want, (fn, got, want)
        assert len(data) == (OUT / fn).stat().st_size, fn
        print("verified public", fn, len(data), got[:12])


if __name__ == "__main__":
    asyncio.run(export())
    upload()
