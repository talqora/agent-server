"""聊天索引(S3 面板聊天参考,方案 §4.3)。

职责:把用户开启「参考我的聊天记录」后的聊天消息建立 Milvus 索引
(独立集合 agent_chat_index),供 agent 工具 chat_search 语义检索、
chat_history 按会话拉窗口;关闭开关即清空索引。

隐私纪律:单聊消息索引标记 is_private;检索唯一出口强制 user_id 过滤
(同 RagRetriever 的多租户纪律);关闭开关后检索入口同步拒绝(防 delete
未生效窗口)。模块边界:不 import 其他 modules,依赖经注入。
"""
