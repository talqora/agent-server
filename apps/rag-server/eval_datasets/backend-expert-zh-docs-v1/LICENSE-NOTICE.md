# 数据来源与许可证声明（backend-expert-zh-docs-v1）

本数据集由多个开源项目的**中文官方文档**精选汇编而成（非社区问答）；每篇文档在正文头部与 `corpus.jsonl` 元数据中保留来源、原文链接与许可证。
汇总抓取清单（仓库、分支、固定 commit、路径、文件哈希）见 `provenance/zh-docs-fetch.json`；各源许可证原文见 `provenance/licenses/`。

| 来源 | 仓库 | Commit | 许可证 | 入选文档数 |
|---|---|---|---|---:|
| Kubernetes 中文文档 | `kubernetes/website` | `fb6f79ec4d7a` | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) | 38 |
| TiDB 中文文档 | `pingcap/docs-cn` | `a7475c5600bd` | [CC-BY-SA-3.0](https://creativecommons.org/licenses/by-sa/3.0/) | 30 |
| Apache APISIX 中文文档 | `apache/apisix` | `e4d364e74fdf` | [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) | 27 |
| Apache RocketMQ 中文文档 | `apache/rocketmq` | `2f5b5a4a2158` | [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) | 25 |
| Apache Dubbo 中文文档 | `apache/dubbo-website` | `61552b91fbb5` | [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) | 22 |
| Apache DolphinScheduler 中文文档 | `apache/dolphinscheduler` | `6670934236f7` | [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) | 13 |

## 逐源说明

### Kubernetes 中文文档（`kubernetes/website`）
- 仓库：https://github.com/kubernetes/website.git（分支 `main`，commit `fb6f79ec4d7a599f0f6aee7c707ec3c0f48aa986`，2026-12-15T19:01:24Z）
- 许可证：**CC-BY-4.0**，https://creativecommons.org/licenses/by/4.0/（原文见 `provenance/licenses/kubernetes-website-CC-BY-4.0.txt`）
- 署名：保留原文链接（GitHub 源文件固定 commit URL）与项目名；文档正文已转纯文本（去除 Markdown 前置元数据、HTML 注释、Hugo/Docusaurus 模板标记与图片语法，保留标题/列表/代码/表格）。

### TiDB 中文文档（`pingcap/docs-cn`）
- 仓库：https://github.com/pingcap/docs-cn.git（分支 `master`，commit `a7475c5600bdf0855dfc319086ae71aab9756bda`，2026-12-16T02:11:56Z）
- 许可证：**CC-BY-SA-3.0**，https://creativecommons.org/licenses/by-sa/3.0/（原文见 `provenance/licenses/pingcap-docs-cn-CC-BY-SA-3.0.txt`）
- 署名：保留原文链接（GitHub 源文件固定 commit URL）与项目名；文档正文已转纯文本（去除 Markdown 前置元数据、HTML 注释、Hugo/Docusaurus 模板标记与图片语法，保留标题/列表/代码/表格）。

### Apache APISIX 中文文档（`apache/apisix`）
- 仓库：https://github.com/apache/apisix.git（分支 `master`，commit `e4d364e74fdfaad04b1a76ae39049daafd5688e3`，2026-12-16T12:21:43+08:00）
- 许可证：**Apache-2.0**，https://www.apache.org/licenses/LICENSE-2.0（原文见 `provenance/licenses/Apache-2.0.txt`）
- 署名：保留原文链接（GitHub 源文件固定 commit URL）与项目名；文档正文已转纯文本（去除 Markdown 前置元数据、HTML 注释、Hugo/Docusaurus 模板标记与图片语法，保留标题/列表/代码/表格）。

### Apache RocketMQ 中文文档（`apache/rocketmq`）
- 仓库：https://github.com/apache/rocketmq.git（分支 `develop`，commit `2f5b5a4a21589344600ccbd5ca66b927e1596ef4`，2026-12-14T15:57:03+08:00）
- 许可证：**Apache-2.0**，https://www.apache.org/licenses/LICENSE-2.0（原文见 `provenance/licenses/Apache-2.0.txt`）
- 署名：保留原文链接（GitHub 源文件固定 commit URL）与项目名；文档正文已转纯文本（去除 Markdown 前置元数据、HTML 注释、Hugo/Docusaurus 模板标记与图片语法，保留标题/列表/代码/表格）。

### Apache Dubbo 中文文档（`apache/dubbo-website`）
- 仓库：https://github.com/apache/dubbo-website.git（分支 `master`，commit `61552b91fbb5c5f119102831cdff36025b3da6b5`，2026-12-16T12:52:33+08:00）
- 许可证：**Apache-2.0**，https://www.apache.org/licenses/LICENSE-2.0（原文见 `provenance/licenses/Apache-2.0.txt`）
- 署名：保留原文链接（GitHub 源文件固定 commit URL）与项目名；文档正文已转纯文本（去除 Markdown 前置元数据、HTML 注释、Hugo/Docusaurus 模板标记与图片语法，保留标题/列表/代码/表格）。

### Apache DolphinScheduler 中文文档（`apache/dolphinscheduler`）
- 仓库：https://github.com/apache/dolphinscheduler.git（分支 `dev`，commit `6670934236f7799bcdc5c60011672eb16f237225`，2026-12-15T22:35:09+08:00）
- 许可证：**Apache-2.0**，https://www.apache.org/licenses/LICENSE-2.0（原文见 `provenance/licenses/Apache-2.0.txt`）
- 署名：保留原文链接（GitHub 源文件固定 commit URL）与项目名；文档正文已转纯文本（去除 Markdown 前置元数据、HTML 注释、Hugo/Docusaurus 模板标记与图片语法，保留标题/列表/代码/表格）。

## 合规提示

- K8s 文档为 CC BY 4.0（需署名）；TiDB 文档为 CC BY-SA 3.0（署名 + 相同方式共享，衍生部分需沿用相同许可）；三个 Apache 项目文档为 Apache-2.0（需保留版权与许可声明）。
- 内部评测/研究使用需保留本声明、署名与许可证文件；对外再分发或商用前请按各源许可证复核。
- 本数据集为静态语料与用例，不含任何真实用户数据、密钥或内部制度。
