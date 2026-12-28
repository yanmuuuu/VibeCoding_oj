// Run against a dedicated test database with VIBEOJ_DB_* set. No table writes.
#include "../server/db/pool.hpp"
#include <cassert>
#include <atomic>
#include <cstdlib>
#include <future>
#include <iostream>
#include <thread>
#include <vector>

int main() {
    DbPool pool(getenv("VIBEOJ_DB_HOST"), std::stoi(getenv("VIBEOJ_DB_PORT")),
                getenv("VIBEOJ_DB_USER"), getenv("VIBEOJ_DB_PASSWORD"),
                getenv("VIBEOJ_DB_NAME"), 2);
    auto a = pool.acquire();
    auto b = pool.acquire();
    bool timed_out = false;
    try { pool.acquire(50); }
    catch (const std::runtime_error&) { timed_out = true; }
    assert(timed_out);
    auto id = mysql_thread_id(a->get());
    a->query("SET SESSION wait_timeout=1");
    a.reset();
    std::this_thread::sleep_for(std::chrono::seconds(2));
    a = pool.acquire();
    assert(mysql_thread_id(a->get()) != id);
    a.reset();
    b.reset();
    std::vector<std::future<void>> jobs;
    std::atomic<int> active{0};
    for (int i = 0; i < 16; ++i) {
        jobs.emplace_back(std::async(std::launch::async, [&] {
            for (int n = 0; n < 50; ++n) {
                auto db = pool.acquire();
                int count = ++active;
                assert(count <= 2);
                db->query("SELECT 1");
                auto result = db->store_result();
                assert(result && mysql_num_rows(result) == 1);
                mysql_free_result(result);
                --active;
            }
        }));
    }
    for (auto& job : jobs) job.get();
    std::cout << "timeout, stale recovery and 800 concurrent queries passed\n";
}
