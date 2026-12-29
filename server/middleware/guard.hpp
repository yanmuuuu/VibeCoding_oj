#pragma once
#include <httplib.h>
#include "../util/logger.hpp"

// Discard partial bodies and headers if a handler fails.
inline httplib::Server::Handler guarded(httplib::Server::Handler handler) {
    return [handler = std::move(handler)](const httplib::Request& req, httplib::Response& res) {
        try {
            handler(req, res);
        } catch (...) {
            LOG_ERROR("Unhandled request exception: " + req.method + " " + req.path);
            res = httplib::Response{};
            res.status = 500;
            res.set_content(R"({"error":"服务器内部错误"})", "application/json");
        }
    };
}
