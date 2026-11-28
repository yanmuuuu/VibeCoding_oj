-- 题目助手只读视图。由能读取基表的账号执行。
-- 助手账号只授予这三张视图的 SELECT，不授予基表权限。
-- 视图默认以定义者身份读取基表，因此助手账号执行 SELECT * 也只有下面这些列。

CREATE OR REPLACE SQL SECURITY DEFINER VIEW agent_question_public AS
SELECT
    id,
    display_index,
    title,
    description,
    input_format,
    output_format,
    sample_input,
    sample_output,
    difficulty,
    time_limit,
    memory_limit,
    is_visible,
    updated_at
FROM questions;

CREATE OR REPLACE SQL SECURITY DEFINER VIEW agent_session_auth AS
SELECT
    u.id AS user_id,
    u.username,
    u.is_banned,
    s.token
FROM sessions s
INNER JOIN users u ON u.id = s.user_id;

CREATE OR REPLACE SQL SECURITY DEFINER VIEW agent_submission_status AS
SELECT
    user_id,
    question_id,
    status
FROM submissions;
