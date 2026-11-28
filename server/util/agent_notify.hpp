#pragma once
#include <vector>

// 题目保存已经成功之后通知本机助手。失败只记日志，不回滚题目。
void notify_agent_reindex(const std::vector<int>& question_ids);
void notify_agent_delete(const std::vector<int>& question_ids);
