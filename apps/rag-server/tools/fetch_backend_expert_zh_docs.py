#!/usr/bin/env python3
"""构建「后端专家」中文官方文档评测数据集（backend-expert-zh-docs-v1）。

与社区问答数据集（backend-expert-so-v1）的差异：
- 语料全部来自权威开源项目的**中文官方文档**（结构化 Markdown），不是社区问答；
- 覆盖后端核心技术栈：Kubernetes 中文文档、TiDB 中文文档、Apache APISIX 中文文档、
  Apache RocketMQ 中文文档、Apache Dubbo 中文文档；
- 每个来源固定到具体 Git commit，保留原文路径、许可证与链接（可复现、可追溯）；
- 输出符合 eval_datasets README schema 2.0 的语料部分：
  corpus.jsonl + documents/<doc_id>.txt（可直接上传知识库）+ provenance + LICENSE-NOTICE。

用法（apps/rag-server 目录）：
  uv run python tools/fetch_backend_expert_zh_docs.py \
      --out-dir eval_datasets/backend-expert-zh-docs-v1 \
      --cache-dir /tmp/zh_docs_repos
  # 仅上传现有目录到 COS/S3 兼容桶（本地 LocalStack）：
  uv run python tools/fetch_backend_expert_zh_docs.py \
      --out-dir eval_datasets/backend-expert-zh-docs-v1 --upload-only

依赖：Python 标准库 + git；--upload-only/--upload-cos 需要 boto3（虚拟环境已装）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SLUG = "backend-expert-zh-docs-v1"


def _docs(prefix: str, category: str, items: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"path": p, "doc_id": i, "category": category} for p, i in items]


SOURCES: dict[str, dict[str, Any]] = {
    "k8s": {
        "repo_dir": "kubernetes-website",
        "repo_url": "https://github.com/kubernetes/website.git",
        "repo_name": "kubernetes/website",
        "display_name": "Kubernetes 中文文档",
        "branch": "main",
        "commit": "fb6f79ec4d7a599f0f6aee7c707ec3c0f48aa986",
        "commit_date": "2026-12-15T19:01:24Z",
        "license": "CC-BY-4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "license_file": "LICENSE",
        "license_out": "kubernetes-website-CC-BY-4.0.txt",
        "category": "容器与编排",
        "docs": _docs(
            "k8s",
            "容器与编排",
            [
                ("content/zh-cn/docs/concepts/overview/components.md", "k8s-components"),
                ("content/zh-cn/docs/concepts/overview/working-with-objects/names.md", "k8s-object-names"),
                ("content/zh-cn/docs/concepts/overview/working-with-objects/labels.md", "k8s-labels"),
                ("content/zh-cn/docs/concepts/overview/working-with-objects/namespaces.md", "k8s-namespaces"),
                ("content/zh-cn/docs/concepts/architecture/nodes.md", "k8s-nodes"),
                ("content/zh-cn/docs/concepts/architecture/controller.md", "k8s-controller"),
                ("content/zh-cn/docs/concepts/architecture/control-plane-node-communication.md", "k8s-control-plane-communication"),
                ("content/zh-cn/docs/concepts/architecture/garbage-collection.md", "k8s-garbage-collection"),
                ("content/zh-cn/docs/concepts/architecture/leases.md", "k8s-leases"),
                ("content/zh-cn/docs/concepts/architecture/self-healing.md", "k8s-self-healing"),
                ("content/zh-cn/docs/concepts/workloads/controllers/statefulset.md", "k8s-statefulset"),
                ("content/zh-cn/docs/concepts/workloads/controllers/daemonset.md", "k8s-daemonset"),
                ("content/zh-cn/docs/concepts/workloads/controllers/cron-jobs.md", "k8s-cronjob"),
                ("content/zh-cn/docs/concepts/workloads/pods/init-containers.md", "k8s-init-containers"),
                ("content/zh-cn/docs/concepts/workloads/pods/probes.md", "k8s-probes"),
                ("content/zh-cn/docs/concepts/workloads/pods/disruptions.md", "k8s-disruptions"),
                ("content/zh-cn/docs/concepts/workloads/pods/pod-qos.md", "k8s-pod-qos"),
                ("content/zh-cn/docs/concepts/services-networking/service.md", "k8s-service"),
                ("content/zh-cn/docs/concepts/services-networking/ingress.md", "k8s-ingress"),
                ("content/zh-cn/docs/concepts/services-networking/network-policies.md", "k8s-network-policies"),
                ("content/zh-cn/docs/concepts/services-networking/dns-pod-service.md", "k8s-dns"),
                ("content/zh-cn/docs/concepts/storage/storage-classes.md", "k8s-storage-classes"),
                ("content/zh-cn/docs/concepts/storage/projected-volumes.md", "k8s-projected-volumes"),
                ("content/zh-cn/docs/concepts/configuration/configmap.md", "k8s-configmap"),
                ("content/zh-cn/docs/concepts/configuration/secret.md", "k8s-secret"),
                ("content/zh-cn/docs/concepts/security/controlling-access.md", "k8s-controlling-access"),
                ("content/zh-cn/docs/concepts/security/rbac-good-practices.md", "k8s-rbac"),
                ("content/zh-cn/docs/concepts/security/service-accounts.md", "k8s-service-accounts"),
                ("content/zh-cn/docs/concepts/security/secrets-good-practices.md", "k8s-secrets-practices"),
                ("content/zh-cn/docs/concepts/scheduling-eviction/kube-scheduler.md", "k8s-scheduler"),
                ("content/zh-cn/docs/concepts/scheduling-eviction/taint-and-toleration.md", "k8s-taint-toleration"),
                ("content/zh-cn/docs/concepts/scheduling-eviction/pod-priority-preemption.md", "k8s-priority-preemption"),
                ("content/zh-cn/docs/concepts/cluster-administration/logging.md", "k8s-logging"),
                ("content/zh-cn/docs/concepts/cluster-administration/system-metrics.md", "k8s-system-metrics"),
                ("content/zh-cn/docs/concepts/cluster-administration/observability.md", "k8s-observability"),
                ("content/zh-cn/docs/concepts/cluster-administration/node-autoscaling.md", "k8s-node-autoscaling"),
                ("content/zh-cn/docs/concepts/containers/container-lifecycle-hooks.md", "k8s-lifecycle-hooks"),
                ("content/zh-cn/docs/concepts/extend-kubernetes/operator.md", "k8s-operator"),
            ],
        ),
    },
    "tidb": {
        "repo_dir": "tidb-docs-cn",
        "repo_url": "https://github.com/pingcap/docs-cn.git",
        "repo_name": "pingcap/docs-cn",
        "display_name": "TiDB 中文文档",
        "branch": "master",
        "commit": "a7475c5600bdf0855dfc319086ae71aab9756bda",
        "commit_date": "2026-12-16T02:11:56Z",
        "license": "CC-BY-SA-3.0",
        "license_url": "https://creativecommons.org/licenses/by-sa/3.0/",
        "license_file": "LICENSE",
        "license_out": "pingcap-docs-cn-CC-BY-SA-3.0.txt",
        "category": "数据库",
        "docs": _docs(
            "tidb",
            "数据库",
            [
                ("overview.md", "tidb-overview"),
                ("tidb-architecture.md", "tidb-architecture"),
                ("tikv-overview.md", "tidb-tikv-overview"),
                ("tidb-computing.md", "tidb-computing"),
                ("tidb-storage.md", "tidb-storage"),
                ("tidb-scheduling.md", "tidb-scheduling"),
                ("transaction-overview.md", "tidb-transaction-overview"),
                ("transaction-isolation-levels.md", "tidb-isolation-levels"),
                ("optimistic-transaction.md", "tidb-optimistic-transaction"),
                ("pessimistic-transaction.md", "tidb-pessimistic-transaction"),
                ("metadata-lock.md", "tidb-metadata-lock"),
                ("troubleshoot-lock-conflicts.md", "tidb-lock-conflicts"),
                ("clustered-indexes.md", "tidb-clustered-indexes"),
                ("explain-overview.md", "tidb-explain-overview"),
                ("garbage-collection-overview.md", "tidb-gc-overview"),
                ("garbage-collection-configuration.md", "tidb-gc-config"),
                ("read-historical-data.md", "tidb-read-historical-data"),
                ("stale-read.md", "tidb-stale-read"),
                ("follower-read.md", "tidb-follower-read"),
                ("performance-tuning-overview.md", "tidb-perf-tuning-overview"),
                ("performance-tuning-practices.md", "tidb-perf-tuning-practices"),
                ("best-practices/tidb-best-practices.md", "tidb-best-practices"),
                ("best-practices/high-concurrency-best-practices.md", "tidb-high-concurrency"),
                ("best-practices/index-management-best-practices.md", "tidb-index-management"),
                ("best-practices/massive-regions-best-practices.md", "tidb-massive-regions"),
                ("br/backup-and-restore-overview.md", "tidb-br-overview"),
                ("dumpling-overview.md", "tidb-dumpling-overview"),
                ("tidb-troubleshooting-map.md", "tidb-troubleshooting-map"),
                ("troubleshoot-hot-spot-issues.md", "tidb-hot-spot"),
                ("troubleshoot-tidb-oom.md", "tidb-oom"),
            ],
        ),
    },
    "apisix": {
        "repo_dir": "apisix",
        "repo_url": "https://github.com/apache/apisix.git",
        "repo_name": "apache/apisix",
        "display_name": "Apache APISIX 中文文档",
        "branch": "master",
        "commit": "e4d364e74fdfaad04b1a76ae39049daafd5688e3",
        "commit_date": "2026-12-16T12:21:43+08:00",
        "license": "Apache-2.0",
        "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
        "license_file": "LICENSE",
        "license_out": "Apache-2.0.txt",
        "category": "API 网关",
        "docs": _docs(
            "apisix",
            "API 网关",
            [
                ("docs/zh/latest/FAQ.md", "apisix-faq"),
                ("docs/zh/latest/architecture-design/apisix.md", "apisix-architecture"),
                ("docs/zh/latest/terminology/route.md", "apisix-route"),
                ("docs/zh/latest/terminology/router.md", "apisix-router"),
                ("docs/zh/latest/terminology/upstream.md", "apisix-upstream"),
                ("docs/zh/latest/terminology/service.md", "apisix-service"),
                ("docs/zh/latest/terminology/consumer.md", "apisix-consumer"),
                ("docs/zh/latest/terminology/plugin.md", "apisix-plugin"),
                ("docs/zh/latest/getting-started/configure-routes.md", "apisix-configure-routes"),
                ("docs/zh/latest/getting-started/key-authentication.md", "apisix-key-auth-guide"),
                ("docs/zh/latest/getting-started/load-balancing.md", "apisix-load-balancing"),
                ("docs/zh/latest/getting-started/rate-limiting.md", "apisix-rate-limiting"),
                ("docs/zh/latest/discovery/dns.md", "apisix-dns"),
                ("docs/zh/latest/discovery/kubernetes.md", "apisix-kubernetes-discovery"),
                ("docs/zh/latest/discovery/nacos.md", "apisix-nacos-discovery"),
                ("docs/zh/latest/router-radixtree.md", "apisix-radixtree"),
                ("docs/zh/latest/grpc-proxy.md", "apisix-grpc-proxy"),
                ("docs/zh/latest/stream-proxy.md", "apisix-stream-proxy"),
                ("docs/zh/latest/plugins/cors.md", "apisix-cors"),
                ("docs/zh/latest/plugins/ip-restriction.md", "apisix-ip-restriction"),
                ("docs/zh/latest/plugins/api-breaker.md", "apisix-api-breaker"),
                ("docs/zh/latest/plugins/proxy-cache.md", "apisix-proxy-cache"),
                ("docs/zh/latest/plugins/opentelemetry.md", "apisix-opentelemetry"),
                ("docs/zh/latest/tutorials/cache-api-responses.md", "apisix-cache-tutorial"),
                ("docs/zh/latest/tutorials/observe-your-api.md", "apisix-observe-tutorial"),
                ("docs/zh/latest/tutorials/protect-api.md", "apisix-protect-tutorial"),
                ("docs/zh/latest/tutorials/health-check.md", "apisix-health-check-tutorial"),
            ],
        ),
    },
    "rocketmq": {
        "repo_dir": "rocketmq",
        "repo_url": "https://github.com/apache/rocketmq.git",
        "repo_name": "apache/rocketmq",
        "display_name": "Apache RocketMQ 中文文档",
        "branch": "develop",
        "commit": "2f5b5a4a21589344600ccbd5ca66b927e1596ef4",
        "commit_date": "2026-12-14T15:57:03+08:00",
        "license": "Apache-2.0",
        "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
        "license_file": "LICENSE",
        "license_out": "Apache-2.0.txt",
        "category": "消息队列",
        "docs": _docs(
            "rocketmq",
            "消息队列",
            [
                ("docs/cn/concept.md", "rocketmq-concept"),
                ("docs/cn/architecture.md", "rocketmq-architecture"),
                ("docs/cn/design.md", "rocketmq-design"),
                ("docs/cn/features.md", "rocketmq-features"),
                ("docs/cn/best_practice.md", "rocketmq-best-practice"),
                ("docs/cn/Deployment.md", "rocketmq-deployment"),
                ("docs/cn/operation.md", "rocketmq-operation"),
                ("docs/cn/FAQ.md", "rocketmq-faq"),
                ("docs/cn/BrokerContainer.md", "rocketmq-broker-container"),
                ("docs/cn/QuorumACK.md", "rocketmq-quorum-ack"),
                ("docs/cn/SlaveActingMasterMode.md", "rocketmq-slave-acting-master"),
                ("docs/cn/controller/design.md", "rocketmq-controller-design"),
                ("docs/cn/controller/deploy.md", "rocketmq-controller-deploy"),
                ("docs/cn/controller/quick_start.md", "rocketmq-controller-quickstart"),
                ("docs/cn/controller/persistent_unique_broker_id.md", "rocketmq-controller-broker-id"),
                ("docs/cn/dledger/deploy_guide.md", "rocketmq-dledger-deploy"),
                ("docs/cn/dledger/quick_start.md", "rocketmq-dledger-quickstart"),
                ("docs/cn/msg_trace/user_guide.md", "rocketmq-msg-trace"),
                ("docs/cn/acl/user_guide.md", "rocketmq-acl"),
                ("docs/cn/acl/RocketMQ_Multiple_ACL_Files_设计.md", "rocketmq-multiple-acl"),
                ("docs/cn/Configuration_System.md", "rocketmq-config-system"),
                ("docs/cn/Configuration_TLS.md", "rocketmq-config-tls"),
                ("docs/cn/rpc_request.md", "rocketmq-rpc-request"),
                ("docs/cn/statictopic/The_Scope_Of_Static_Topic.md", "rocketmq-static-topic"),
                ("docs/cn/proxy/deploy_guide.md", "rocketmq-proxy-deploy"),
            ],
        ),
    },
    "dubbo": {
        "repo_dir": "dubbo-website",
        "repo_url": "https://github.com/apache/dubbo-website.git",
        "repo_name": "apache/dubbo-website",
        "display_name": "Apache Dubbo 中文文档",
        "branch": "master",
        "commit": "61552b91fbb5c5f119102831cdff36025b3da6b5",
        "commit_date": "2026-12-16T12:52:33+08:00",
        "license": "Apache-2.0",
        "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
        "license_file": "LICENSE",
        "license_out": "Apache-2.0.txt",
        "category": "微服务/RPC",
        "docs": _docs(
            "dubbo",
            "微服务/RPC",
            [
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/architecture/code-architecture.md", "dubbo-code-architecture"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/architecture/multi-protocol.md", "dubbo-multi-protocol"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/architecture/service-invocation.md", "dubbo-service-invocation"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/architecture/multi-instance/model.md", "dubbo-multi-instance-model"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/architecture/multi-instance/multi-instance.md", "dubbo-multi-instance"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/config-center/nacos.md", "dubbo-config-center-nacos"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/config-center/zookeeper.md", "dubbo-config-center-zookeeper"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/config-center/apollo.md", "dubbo-config-center-apollo"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/protocol/overview.md", "dubbo-protocol-overview"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/protocol/dubbo.md", "dubbo-protocol-dubbo"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/protocol/triple.md", "dubbo-protocol-triple"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/protocol/multi-protocols.md", "dubbo-protocol-multi"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/protocol/triple-3.3.md", "dubbo-protocol-triple33"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/registry/overview.md", "dubbo-registry-overview"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/registry/nacos.md", "dubbo-registry-nacos"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/registry/zookeeper.md", "dubbo-registry-zookeeper"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/registry/multiple-registry.md", "dubbo-registry-multiple"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/registry/service-discovery-application-vs-interface.md", "dubbo-service-discovery"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/serialization/serialization.md", "dubbo-serialization"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/serialization/serialization-upgrade.md", "dubbo-serialization-upgrade"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/qos/overview.md", "dubbo-qos"),
                ("content/zh-cn/overview/mannual/java-sdk/reference-manual/metadata-center/overview.md", "dubbo-metadata-center"),
            ],
        ),
    },
    "dolphinscheduler": {
        "repo_dir": "dolphinscheduler",
        "repo_url": "https://github.com/apache/dolphinscheduler.git",
        "repo_name": "apache/dolphinscheduler",
        "display_name": "Apache DolphinScheduler 中文文档",
        "branch": "dev",
        "commit": "6670934236f7799bcdc5c60011672eb16f237225",
        "commit_date": "2026-12-15T22:35:09+08:00",
        "license": "Apache-2.0",
        "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
        "license_file": "LICENSE",
        "license_out": "Apache-2.0.txt",
        "category": "任务调度与运维",
        "docs": _docs(
            "ds",
            "任务调度与运维",
            [
                ("docs/docs/zh/about/glossary.md", "ds-glossary"),
                ("docs/docs/zh/architecture/design.md", "ds-architecture-design"),
                ("docs/docs/zh/architecture/load-balance.md", "ds-load-balance"),
                ("docs/docs/zh/architecture/metadata.md", "ds-metadata"),
                ("docs/docs/zh/faq.md", "ds-faq"),
                ("docs/docs/zh/guide/monitor.md", "ds-monitor"),
                ("docs/docs/zh/guide/metrics/metrics.md", "ds-metrics"),
                ("docs/docs/zh/guide/project/workflow-definition.md", "ds-workflow-definition"),
                ("docs/docs/zh/guide/project/workflow-instance.md", "ds-workflow-instance"),
                ("docs/docs/zh/guide/task/sub-workflow.md", "ds-sub-workflow"),
                ("docs/docs/zh/guide/task/shell.md", "ds-shell-task"),
                ("docs/docs/zh/guide/task/sql.md", "ds-sql-task"),
                ("docs/docs/zh/guide/parameter/priority.md", "ds-parameter-priority"),
            ],
        ),
    },
}


def _run(cmd: list[str], *, cwd: Path | None = None, check: bool = True) -> str:
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, text=True,
                          capture_output=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"命令失败: {' '.join(cmd)}\n{proc.stderr[-800:]}")
    return proc.stdout.strip()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ensure_repo(cache_dir: Path, key: str, src: dict[str, Any]) -> Path:
    """确保本地有固定 commit 的仓库；缺失时稀疏克隆（只拉取所选文档）。"""
    repo_dir = cache_dir / src["repo_dir"]
    desired = src["commit"]
    docs_paths = [item["path"] for item in src["docs"]]
    if repo_dir.is_dir():
        head = _run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], check=False)
        if head == desired:
            return repo_dir
        # 已有仓库但 commit 不同：尝试 fetch 固定 commit
        _run(["git", "-C", str(repo_dir), "fetch", "--depth", "1", "origin", desired], check=False)
        if _run(["git", "-C", str(repo_dir), "cat-file", "-t", desired], check=False) == "commit":
            pass
        else:
            raise RuntimeError(f"{repo_dir} 存在但无法定位固定 commit {desired}（请清理缓存后重试）")
    else:
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        print(f"[clone] {src['repo_url']} ({src['branch']}@{desired[:10]}) ...")
        _run([
            "git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout",
            "--branch", src["branch"], src["repo_url"], str(repo_dir),
        ])
        head = _run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"])
        if head != desired:
            _run(["git", "-C", str(repo_dir), "fetch", "--depth", "1", "origin", desired])
            _run(["git", "-C", str(repo_dir), "checkout", "-q", desired])
    # 稀疏检出（只拉取所选文档 + LICENSE）——如果本地已有文件也会补齐缺失项
    patterns = [f"/{p}" for p in docs_paths] + [f"/{src['license_file']}"]
    try:
        _run(["git", "-C", str(repo_dir), "sparse-checkout", "init", "--no-cone"], check=False)
        _run(["git", "-C", str(repo_dir), "sparse-checkout", "set", "--no-cone", *patterns], check=False)
        _run(["git", "-C", str(repo_dir), "checkout", "-q", desired], check=False)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] sparse checkout 调整失败（继续按 git show 读取）: {exc}")
    return repo_dir


def _read_repo_file(repo_dir: Path, commit: str, rel_path: str) -> str:
    """优先读工作区，缺失则用 git show 从固定 commit 取。"""
    local = repo_dir / rel_path
    if local.is_file():
        return local.read_text(encoding="utf-8", errors="replace")
    return _run(["git", "-C", str(repo_dir), "show", f"{commit}:{rel_path}"])


def _extract_title_and_body(raw: str) -> tuple[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", raw, re.S)
    if not m:
        return "", raw
    fm = m.group(1)
    body = raw[m.end():]
    title = ""
    tm = re.search(r'^title:\s*["\']?(.+?)["\']?\s*$', fm, re.M)
    if tm:
        title = tm.group(1).strip().strip("\"'")
    return title, body


def clean_markdown(raw: str) -> tuple[str, str]:
    """把官方 Markdown 清洗成适合 RAG 的纯文本（保留标题/列表/代码/表格）。"""
    title, body = _extract_title_and_body(raw)
    if not title:
        hm = re.search(r"^#\s+(.+)$", body, re.M)
        if hm:
            title = hm.group(1).strip()
    # HTML 注释（Kubernetes 英文原文、APISIX ASF license header 等）
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    # Docusaurus 组件 import
    body = re.sub(r"^import\s+.+?from\s+['\"].+?['\"];?\s*$", "", body, flags=re.M)
    # Hugo shortcodes（含多行与花括号表达式）
    body = re.sub(r"\{\{[<%].*?[>%]\}\}", "", body, flags=re.S)
    body = re.sub(r"\{\{.*?\}\}", "", body, flags=re.S)
    # 脚本/样式/HTML 标签（保留内部文字）
    body = re.sub(r"<script.*?</script>", "", body, flags=re.S | re.I)
    body = re.sub(r"<style.*?</style>", "", body, flags=re.S | re.I)
    body = re.sub(r"</?[A-Za-z][^>]*>", "", body)
    # 图片语法移除（知识库不存图片）
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body)
    # Markdown 链接保留文本
    body = re.sub(r"\[([^\]]+)\]\((?:https?://|/|#|\.\.?/)[^)]*\)", r"\1", body)
    # Docusaurus 告示块标记
    body = re.sub(r"^\s*:::+.*$", "", body, flags=re.M)
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    # 清理标题中的 Markdown 强调
    title = re.sub(r"[`*_]", "", title).strip()
    return title, body.strip()


def build_corpus(out_dir: Path, cache_dir: Path) -> list[dict[str, Any]]:
    docs_root = out_dir / "documents"
    prov_root = out_dir / "provenance"
    licenses_root = prov_root / "licenses"
    docs_root.mkdir(parents=True, exist_ok=True)
    licenses_root.mkdir(parents=True, exist_ok=True)
    # 清理旧文档
    for old in docs_root.glob("*.txt"):
        old.unlink()

    corpus_rows: list[dict[str, Any]] = []
    provenance_docs: list[dict[str, Any]] = []
    source_summaries: list[dict[str, Any]] = []
    copied_licenses: dict[str, str] = {}

    for key, src in SOURCES.items():
        repo_dir = ensure_repo(cache_dir, key, src)
        print(f"[build] {key} {src['repo_name']}@{src['commit'][:10]} docs={len(src['docs'])}")
        # 许可证文件
        lic_out = src["license_out"]
        if lic_out not in copied_licenses:
            lic_path = licenses_root / lic_out
            try:
                lic_text = _read_repo_file(repo_dir, src["commit"], src["license_file"])
            except Exception:  # noqa: BLE001
                lic_text = f"See {src['license_url']}\n"
            lic_path.write_text(lic_text.strip() + "\n", encoding="utf-8")
            copied_licenses[lic_out] = _sha256_bytes(lic_path.read_bytes())

        kept = 0
        for item in src["docs"]:
            rel_path = item["path"]
            doc_id = item["doc_id"]
            raw = _read_repo_file(repo_dir, src["commit"], rel_path)
            title, body = clean_markdown(raw)
            if not title:
                title = Path(rel_path).stem
            if len(body) < 300:
                print(f"  [skip-short] {doc_id} chars={len(body)}")
                continue
            source_url = (
                f"https://github.com/{src['repo_name']}/blob/{src['commit']}/{rel_path}"
            )
            header = (
                f"标题：{title}\n"
                f"来源：{src['display_name']}（{src['repo_name']}）\n"
                f"原文：{source_url}\n"
                f"许可证：{src['license']}\n\n"
            )
            full_text = header + body + "\n"
            filename = f"{doc_id}.txt"
            file_bytes = full_text.encode("utf-8")
            (docs_root / filename).write_bytes(file_bytes)
            metadata = {
                "source": key,
                "source_name": src["display_name"],
                "source_repo": src["repo_name"],
                "source_path": rel_path,
                "source_url": source_url,
                "commit": src["commit"],
                "category": item["category"],
                "license": src["license"],
                "license_url": src["license_url"],
                "title": title,
                "filename": filename,
                "char_count": len(full_text),
                "sha256": _sha256_bytes(file_bytes),
            }
            corpus_rows.append({
                "id": doc_id,
                "title": f"[{src['display_name']}] {title}",
                "text": full_text,
                "metadata": metadata,
            })
            provenance_docs.append({"id": doc_id, **metadata})
            kept += 1
        source_summaries.append({
            "key": key,
            "display_name": src["display_name"],
            "repo": src["repo_name"],
            "repo_url": src["repo_url"],
            "branch": src["branch"],
            "commit": src["commit"],
            "commit_date": src["commit_date"],
            "license": src["license"],
            "license_url": src["license_url"],
            "license_out": src["license_out"],
            "category": src["category"],
            "selected_paths": len(src["docs"]),
            "doc_count": kept,
        })

    if len(corpus_rows) < 100:
        raise RuntimeError(f"文档数量不足 100：{len(corpus_rows)}")

    with (out_dir / "corpus.jsonl").open("w", encoding="utf-8") as fh:
        for row in corpus_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary = {
        "slug": SLUG,
        "built_at": fetched_at,
        "type": "curated-official-chinese-docs",
        "doc_count": len(corpus_rows),
        "total_chars": sum(r["metadata"]["char_count"] for r in corpus_rows),
        "sources": source_summaries,
        "licenses_sha256": copied_licenses,
        "documents": provenance_docs,
    }
    (prov_root / "zh-docs-fetch.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # LICENSE-NOTICE.md（逐源署名 + 许可）
    lines = [
        f"# 数据来源与许可证声明（{SLUG}）",
        "",
        "本数据集由多个开源项目的**中文官方文档**精选汇编而成（非社区问答）；每篇文档在正文头部与 `corpus.jsonl` 元数据中保留来源、原文链接与许可证。",
        "汇总抓取清单（仓库、分支、固定 commit、路径、文件哈希）见 `provenance/zh-docs-fetch.json`；各源许可证原文见 `provenance/licenses/`。",
        "",
        "| 来源 | 仓库 | Commit | 许可证 | 入选文档数 |",
        "|---|---|---|---|---:|",
    ]
    for s in source_summaries:
        lines.append(
            f"| {s['display_name']} | `{s['repo']}` | `{s['commit'][:12]}` | [{s['license']}]({s['license_url']}) | {s['doc_count']} |"
        )
    lines += [
        "",
        "## 逐源说明",
        "",
    ]
    for s in source_summaries:
        lines += [
            f"### {s['display_name']}（`{s['repo']}`）",
            f"- 仓库：{s['repo_url']}（分支 `{s['branch']}`，commit `{s['commit']}`，{s['commit_date']}）",
            f"- 许可证：**{s['license']}**，{s['license_url']}（原文见 `provenance/licenses/{s['license_out']}`）",
            f"- 署名：保留原文链接（GitHub 源文件固定 commit URL）与项目名；文档正文已转纯文本（去除 Markdown 前置元数据、HTML 注释、Hugo/Docusaurus 模板标记与图片语法，保留标题/列表/代码/表格）。",
            "",
        ]
    lines += [
        "## 合规提示",
        "",
        "- K8s 文档为 CC BY 4.0（需署名）；TiDB 文档为 CC BY-SA 3.0（署名 + 相同方式共享，衍生部分需沿用相同许可）；三个 Apache 项目文档为 Apache-2.0（需保留版权与许可声明）。",
        "- 内部评测/研究使用需保留本声明、署名与许可证文件；对外再分发或商用前请按各源许可证复核。",
        "- 本数据集为静态语料与用例，不含任何真实用户数据、密钥或内部制度。",
        "",
    ]
    (out_dir / "LICENSE-NOTICE.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[write] docs={len(corpus_rows)} sources={len(source_summaries)} total_chars={summary['total_chars']} out={out_dir}")
    return corpus_rows


def upload_cos(out_dir: Path, *, endpoint: str, bucket: str, prefix: str,
               access_key: str, secret_key: str, region: str) -> None:
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("--upload-only/--upload-cos 需要 boto3（请用 rag-server 虚拟环境）") from exc

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      connect_timeout=10, read_timeout=60),
    )
    try:
        client.head_bucket(Bucket=bucket)
    except Exception:
        client.create_bucket(Bucket=bucket)
    base_prefix = prefix.strip("/")
    uploaded: list[dict[str, Any]] = []
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(out_dir).as_posix()
        key = f"{base_prefix}/{rel}" if base_prefix else rel
        data = path.read_bytes()
        content_type = ("application/json; charset=utf-8" if path.suffix in (".json", ".jsonl")
                        else "text/markdown; charset=utf-8" if path.suffix == ".md"
                        else "text/plain; charset=utf-8")
        client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)
        uploaded.append({
            "key": key,
            "size_bytes": len(data),
            "sha256": _sha256_bytes(data),
        })
    manifest = {
        "slug": SLUG,
        "uploaded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bucket": bucket,
        "prefix": base_prefix,
        "endpoint": endpoint,
        "object_count": len(uploaded),
        "objects": uploaded,
    }
    manifest_key = f"{base_prefix}/_cos-manifest.json" if base_prefix else "_cos-manifest.json"
    client.put_object(
        Bucket=bucket,
        Key=manifest_key,
        Body=json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json; charset=utf-8",
    )
    print(f"[cos] uploaded={len(uploaded)} bucket={bucket} prefix={base_prefix} -> {manifest_key}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--cache-dir", default="/tmp/talqora-zh-docs-repos")
    parser.add_argument("--upload-cos", action="store_true")
    parser.add_argument("--upload-only", action="store_true")
    parser.add_argument("--endpoint", default=os.environ.get("DOCUMENT_S3_ENDPOINT", "http://localhost:4566"))
    parser.add_argument("--bucket", default=os.environ.get("DOCUMENT_S3_BUCKET", "agent-documents"))
    parser.add_argument("--prefix", default=f"eval-datasets/{SLUG}")
    parser.add_argument("--access-key", default=os.environ.get("DOCUMENT_S3_ACCESS_KEY", "minioadmin"))
    parser.add_argument("--secret-key", default=os.environ.get("DOCUMENT_S3_SECRET_KEY", "minioadmin"))
    parser.add_argument("--region", default=os.environ.get("DOCUMENT_S3_REGION", "us-east-1"))
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    if not args.upload_only:
        build_corpus(out_dir, Path(args.cache_dir).resolve())
    if args.upload_cos or args.upload_only:
        upload_cos(
            out_dir,
            endpoint=args.endpoint,
            bucket=args.bucket,
            prefix=args.prefix,
            access_key=args.access_key,
            secret_key=args.secret_key,
            region=args.region,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
