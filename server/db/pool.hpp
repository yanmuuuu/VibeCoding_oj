#pragma once
#include <mysql/mysql.h>
#include <string>
#include <memory>
#include <mutex>
#include <condition_variable>
#include <queue>
#include <thread>
#include <atomic>
#include <stdexcept>

class DbConn {
public:
    DbConn(MYSQL* conn) : conn_(conn) {}
    ~DbConn() {}
    MYSQL* get() { return conn_; }

    void query(const std::string& sql);
    MYSQL_RES* store_result();
    unsigned long long last_insert_id();
    unsigned long long affected_rows();
    std::string escape(const std::string& s);

private:
    MYSQL* conn_;
};

class DbPool {
public:
    DbPool(const std::string& host, int port, const std::string& user,
           const std::string& pass, const std::string& db, int size);
    ~DbPool();

    std::shared_ptr<DbConn> acquire(int timeout_ms = 5000);
    void release(MYSQL* conn);

private:
    MYSQL* create_connection();
    bool validate_connection(MYSQL* conn);
    void keepalive_loop();
    void keepalive_round();
    void keepalive_one();
    void refill_idle();

    std::string host_;
    int port_;
    std::string user_;
    std::string pass_;
    std::string db_;
    std::queue<MYSQL*> pool_;
    std::mutex mutex_;
    std::condition_variable cv_;
    int pool_size_;
    int in_use_;
    std::thread keepalive_thread_;
    std::mutex stop_mutex_;
    std::condition_variable stop_cv_;
    std::atomic<bool> stop_;
};

extern DbPool* g_db;
