#include "agent_notify.hpp"
#include "../config.hpp"
#include "logger.hpp"
#include <httplib.h>
#include <atomic>
#include <sstream>

static void post_agent(const std::string& path, const std::vector<int>& question_ids) {
    if (question_ids.empty()) return;
    if (g_config.agent_key.empty()) {
        static std::atomic<bool> warned{false};
        bool expected = false;
        if (warned.compare_exchange_strong(expected, true)) {
            LOG_WARNING("Agent notify skipped: VIBEOJ_AGENT_KEY is empty");
        }
        return;
    }
    std::string host;
    int port = 0;
    const std::string prefix = "http://";
    const std::string& url = g_config.agent_url;
    if (url.compare(0, prefix.size(), prefix) != 0) {
        LOG_WARNING("Agent notify skipped: VIBEOJ_AGENT_URL is not http");
        return;
    }
    std::string rest = url.substr(prefix.size());
    auto slash = rest.find('/');
    if (slash != std::string::npos) rest = rest.substr(0, slash);
    auto colon = rest.rfind(':');
    if (colon == std::string::npos) {
        host = rest;
        port = 80;
    } else {
        host = rest.substr(0, colon);
        try {
            port = std::stoi(rest.substr(colon + 1));
        } catch (...) {
            LOG_WARNING("Agent notify skipped: bad port");
            return;
        }
    }
    if (host.empty() || port <= 0) {
        LOG_WARNING("Agent notify skipped: bad url");
        return;
    }
    std::ostringstream body;
    body << "{\"question_ids\":[";
    for (size_t i = 0; i < question_ids.size(); ++i) {
        if (i) body << ",";
        body << question_ids[i];
    }
    body << "]}";
    try {
        httplib::Client cli(host, port);
        cli.set_connection_timeout(1, 0);
        cli.set_read_timeout(2, 0);
        httplib::Headers headers = {{"X-Agent-Key", g_config.agent_key}};
        auto res = cli.Post(path.c_str(), headers, body.str(), "application/json");
        if (!res) {
            LOG_WARNING("Agent notify failed: " + path);
            return;
        }
        if (res->status >= 400) {
            LOG_WARNING("Agent notify " + path + " status " + std::to_string(res->status));
        }
    } catch (...) {
        LOG_WARNING("Agent notify failed: " + path);
    }
}

void notify_agent_reindex(const std::vector<int>& question_ids) {
    post_agent("/internal/reindex", question_ids);
}

void notify_agent_delete(const std::vector<int>& question_ids) {
    post_agent("/internal/delete", question_ids);
}
