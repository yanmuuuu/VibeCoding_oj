#include "../server/middleware/guard.hpp"
#include <cassert>

int main() {
    for (int mode : {0, 1, 2}) {
        httplib::Response res;
        guarded([mode](const auto&, auto& r) {
            r.status = 200;
            r.set_header("X-Partial", "yes");
            r.set_content("partial", "text/plain");
            if (mode == 1) throw std::runtime_error("private");
            if (mode == 2) throw 42;
        })(httplib::Request{}, res);
        assert(res.status == (mode ? 500 : 200));
        assert(res.has_header("X-Partial") == !mode);
        if (mode) assert(res.body == R"({"error":"服务器内部错误"})");
    }
}
