#include "../middleware/guard.hpp"
#include "../middleware/auth.hpp"
#include "../db/pool.hpp"
#include "../util/json_extract.hpp"
#include <set>
#include <sstream>

namespace {
void change_set(const httplib::Request& req, httplib::Response& res) {
    auto fail = [&](int status, const std::string& message) {
        res.status = status;
        res.set_content("{\"error\":\"" + message + "\"}", "application/json");
    };
    auto user = authenticate(req);
    if (!user.valid) return fail(401, "未登录");
    const auto uid = std::to_string(user.id);
    std::string id = req.method == "POST" ? "" : req.matches[1].str();
    auto db = g_db->acquire();
    if (req.method == "DELETE") {
        db->query("DELETE FROM problem_sets WHERE id=" + id + " AND user_id=" + uid);
        if (!db->affected_rows()) return fail(404, "题单不存在");
        res.set_content("{\"ok\":true}", "application/json");
        return;
    }
    auto title = extract_json_string(req.body, "title");
    auto count = std::count_if(title.begin(), title.end(), [](unsigned char c) {
        return (c & 0xc0) != 0x80;
    });
    if (title.find_first_not_of(" \t\r\n") == std::string::npos || count > 60)
        return fail(400, "题单名称应为 1 至 60 个字符");
    auto ids = extract_json_string(req.body, "question_ids");
    if (ids.empty() || ids.size() > 5500 || ids.back() == ',')
        return fail(400, "请选择 1 至 500 道题");
    std::istringstream input(ids);
    std::set<std::string> unique;
    for (std::string item; std::getline(input, item, ',');) {
        if (item.empty() || item.size() > 10 || item[0] == '0' ||
            item.find_first_not_of("0123456789") != std::string::npos ||
            !unique.insert(item).second || unique.size() > 500)
            return fail(400, "题目编号无效、重复或超过 500 道");
    }

    db->query("START TRANSACTION");
    try {
        if (id.empty()) {
            db->query("INSERT INTO problem_sets(user_id,title) VALUES(" + uid + ",'" + db->escape(title) + "')");
            id = std::to_string(db->last_insert_id());
        } else {
            db->query("SELECT id FROM problem_sets WHERE id=" + id + " AND user_id=" + uid + " FOR UPDATE");
            std::unique_ptr<MYSQL_RES, decltype(&mysql_free_result)> rows(db->store_result(), mysql_free_result);
            if (!rows || !mysql_num_rows(rows.get())) {
                db->query("ROLLBACK");
                return fail(404, "题单不存在");
            }
            db->query("UPDATE problem_sets SET title='" + db->escape(title) + "' WHERE id=" + id);
            db->query("DELETE FROM problem_set_items WHERE set_id=" + id);
        }
        db->query("INSERT INTO problem_set_items(set_id,question_id) SELECT " + id +
                  ",id FROM questions WHERE is_visible=1 AND id IN (" + ids + ")");
        if (db->affected_rows() != unique.size()) {
            db->query("ROLLBACK");
            return fail(400, "包含不存在或未公开的题目");
        }
        db->query("COMMIT");
    } catch (...) {
        db->query("ROLLBACK");
        throw;
    }
    res.set_content("{\"id\":\"mine-" + id + "\"}", "application/json");
}
}

void register_set_routes(httplib::Server& svr) {
    svr.Post("/api/problem-sets", guarded(change_set));
    svr.Put(R"(/api/problem-sets/mine-([1-9][0-9]{0,9}))", guarded(change_set));
    svr.Delete(R"(/api/problem-sets/mine-([1-9][0-9]{0,9}))", guarded(change_set));
}
