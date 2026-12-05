#include "pool.hpp"
#include "../util/logger.hpp"
#include <chrono>
#include <cstring>

namespace {

const unsigned int kConnectTimeoutSec = 3;
const unsigned int kRwTimeoutSec = 5;
const int kKeepaliveIntervalSec = 60;

}  // namespace

void DbConn::query(const std::string& sql) {
    if (mysql_query(conn_, sql.c_str()) != 0) {
        throw std::runtime_error(std::string("MySQL query error: ") + mysql_error(conn_) + " | SQL: " + sql);
    }
}

MYSQL_RES* DbConn::store_result() {
    MYSQL_RES* res = mysql_store_result(conn_);
    if (!res && mysql_field_count(conn_) > 0) {
        throw std::runtime_error(std::string("mysql_store_result failed: ") + mysql_error(conn_));
    }
    return res;
}

unsigned long long DbConn::last_insert_id() {
    return mysql_insert_id(conn_);
}

unsigned long long DbConn::affected_rows() {
    return mysql_affected_rows(conn_);
}

std::string DbConn::escape(const std::string& s) {
    std::string buf(s.size() * 2 + 1, '\0');
    unsigned long len = mysql_real_escape_string(conn_, &buf[0], s.c_str(), s.size());
    buf.resize(len);
    return buf;
}

MYSQL* DbPool::create_connection() {
    MYSQL* conn = mysql_init(nullptr);
    if (!conn) {
        LOG_ERROR("DB pool: mysql_init() failed");
        throw std::runtime_error("mysql_init failed");
    }
    mysql_options(conn, MYSQL_SET_CHARSET_NAME, "utf8mb4");
    unsigned int connect_timeout = kConnectTimeoutSec;
    unsigned int rw_timeout = kRwTimeoutSec;
    bool reconnect = false;
    mysql_options(conn, MYSQL_OPT_CONNECT_TIMEOUT, &connect_timeout);
    mysql_options(conn, MYSQL_OPT_READ_TIMEOUT, &rw_timeout);
    mysql_options(conn, MYSQL_OPT_WRITE_TIMEOUT, &rw_timeout);
    mysql_options(conn, MYSQL_OPT_RECONNECT, &reconnect);
    if (!mysql_real_connect(conn, host_.c_str(), user_.c_str(), pass_.c_str(),
                            db_.c_str(), port_, nullptr, 0)) {
        std::string err = mysql_error(conn);
        mysql_close(conn);
        LOG_ERROR("DB pool: mysql_real_connect() failed: " + err);
        throw std::runtime_error("MySQL connect failed: " + err);
    }
    if (mysql_query(conn, "SET time_zone = '+08:00'") != 0) {
        std::string err = mysql_error(conn);
        mysql_close(conn);
        LOG_ERROR("DB pool: SET time_zone failed: " + err);
        throw std::runtime_error("MySQL set time_zone failed: " + err);
    }
    if (mysql_query(conn, "SET SESSION wait_timeout = 604800") != 0) {
        LOG_WARNING(std::string("DB pool: SET wait_timeout failed: ") + mysql_error(conn));
    }
    return conn;
}

bool DbPool::validate_connection(MYSQL* conn) {
    if (mysql_ping(conn) == 0) return true;
    LOG_WARNING("DB pool: stale connection detected, will replace");
    mysql_close(conn);
    return false;
}

void DbPool::keepalive_one() {
    MYSQL* conn = nullptr;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (stop_ || pool_.empty()) return;
        conn = pool_.front();
        pool_.pop();
        ++in_use_;
    }

    bool ok = false;
    try {
        if (!validate_connection(conn)) {
            conn = create_connection();
        }
        ok = true;
    } catch (const std::exception& e) {
        LOG_ERROR(std::string("DB pool: keepalive replace failed: ") + e.what());
        conn = nullptr;
    } catch (...) {
        LOG_ERROR("DB pool: keepalive replace failed");
        conn = nullptr;
    }

    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (ok && conn) pool_.push(conn);
        --in_use_;
    }
    cv_.notify_one();
}

void DbPool::refill_idle() {
    while (!stop_) {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (static_cast<int>(pool_.size()) + in_use_ >= pool_size_) return;
            ++in_use_;
        }
        MYSQL* conn = nullptr;
        try {
            conn = create_connection();
        } catch (const std::exception& e) {
            LOG_ERROR(std::string("DB pool: refill failed: ") + e.what());
            std::lock_guard<std::mutex> lock(mutex_);
            --in_use_;
            cv_.notify_one();
            return;
        }
        {
            std::lock_guard<std::mutex> lock(mutex_);
            pool_.push(conn);
            --in_use_;
        }
        cv_.notify_one();
    }
}

void DbPool::keepalive_round() {
    int n = 0;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        n = static_cast<int>(pool_.size());
    }
    for (int i = 0; i < n && !stop_; ++i) {
        keepalive_one();
    }
    if (!stop_) refill_idle();
}

void DbPool::keepalive_loop() {
    mysql_thread_init();
    std::unique_lock<std::mutex> lock(stop_mutex_);
    while (!stop_) {
        if (stop_cv_.wait_for(lock, std::chrono::seconds(kKeepaliveIntervalSec),
                              [this] { return stop_.load(); })) {
            break;
        }
        lock.unlock();
        keepalive_round();
        lock.lock();
    }
    lock.unlock();
    mysql_thread_end();
}

DbPool::DbPool(const std::string& host, int port, const std::string& user,
               const std::string& pass, const std::string& db, int size)
    : host_(host), port_(port), user_(user), pass_(pass), db_(db), pool_size_(size), in_use_(0), stop_(false) {
    for (int i = 0; i < size; ++i) {
        pool_.push(create_connection());
    }
    LOG_INFO("DB pool initialized with " + std::to_string(size) + " connections to " + host + ":" + std::to_string(port) + "/" + db);
    keepalive_thread_ = std::thread([this] { keepalive_loop(); });
}

DbPool::~DbPool() {
    {
        std::lock_guard<std::mutex> lock(stop_mutex_);
        stop_ = true;
    }
    stop_cv_.notify_all();
    if (keepalive_thread_.joinable()) keepalive_thread_.join();
    while (!pool_.empty()) {
        mysql_close(pool_.front());
        pool_.pop();
    }
    LOG_INFO("DB pool destroyed");
}

std::shared_ptr<DbConn> DbPool::acquire(int timeout_ms) {
    MYSQL* conn = nullptr;
    bool need_create = false;
    {
        std::unique_lock<std::mutex> lock(mutex_);
        auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
        while (pool_.empty() && in_use_ >= pool_size_) {
            if (cv_.wait_until(lock, deadline) == std::cv_status::timeout &&
                pool_.empty() && in_use_ >= pool_size_) {
                throw std::runtime_error("DB pool: acquire timeout after " + std::to_string(timeout_ms) + "ms, all connections busy");
            }
        }
        if (!pool_.empty()) {
            conn = pool_.front();
            pool_.pop();
        } else {
            need_create = true;
        }
        ++in_use_;
    }

    try {
        if (need_create || !validate_connection(conn)) {
            conn = create_connection();
        }
    } catch (...) {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            --in_use_;
        }
        cv_.notify_one();
        throw;
    }

    try {
        return std::shared_ptr<DbConn>(new DbConn(conn), [this](DbConn* dc) {
            release(dc->get());
            delete dc;
        });
    } catch (...) {
        mysql_close(conn);
        {
            std::lock_guard<std::mutex> lock(mutex_);
            --in_use_;
        }
        cv_.notify_one();
        throw;
    }
}

void DbPool::release(MYSQL* conn) {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        pool_.push(conn);
        --in_use_;
    }
    cv_.notify_one();
}

DbPool* g_db = nullptr;
