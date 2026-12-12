"""记忆体系(S4 需求 3a,方案 §4.4):画像 + 长期记忆(事实/情景/纠正案例)。

存储:PG(user_profiles/memories)为权威,Milvus 集合 agent_memories 存向量
(行删除软删向量);写入走 worker 离线提取(面板对话结束后),群聊默认不写入;
检索按需注入(画像进 system、语义记忆按需),用户可见可改可删。
模块边界:不 import 其他 modules,依赖经注入。
"""
