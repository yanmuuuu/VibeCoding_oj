#include "pool.hpp"
#include "../util/logger.hpp"
#include <chrono>
#include <cstring>

namespace {

const unsigned int kConnectTimeoutSec = 3;
const unsigned int kRwTimeoutSec = 5;


}  // namespace

void DbConn::query(const std::string& sql) {
    if (mysql_query(conn_, sql.c_str()) != 0) {
        throw std::runtime_error(std::string("MySQL query error: ") + mysql_error(conn_));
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
    mysql_options(conn, MYSQL_OPT_CONNECT_TIMEOUT, &connect_timeout);
    mysql_options(conn, MYSQL_OPT_READ_TIMEOUT, &rw_timeout);
    mysql_options(conn, MYSQL_OPT_WRITE_TIMEOUT, &rw_timeout);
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
    return conn;
}

bool DbPool::validate_connection(MYSQL* conn) {
    if (mysql_ping(conn) == 0) return true;
    LOG_WARNING("DB pool: stale connection detected, will replace");
    mysql_close(conn);
    return false;
}

DbPool::DbPool(const std::string& host, int port, const std::string& user,
               const std::string& pass, const std::string& db, int size)
    : host_(host), port_(port), user_(user), pass_(pass), db_(db), pool_size_(size), in_use_(0) {
    if (size < 1) throw std::invalid_argument("DB pool size must be positive");
    // Verify credentials once. Grow on demand, never refill in the background.
    pool_.push(create_connection());
    LOG_INFO("DB pool ready, limit " + std::to_string(size));
}

DbPool::~DbPool() {
    while (!pool_.empty()) {
        mysql_close(pool_.front());
        pool_.pop();
    }
}

std::shared_ptr<DbConn> DbPool::acquire(int timeout_ms) {
    using Clock = std::chrono::steady_clock;
    const auto deadline = Clock::now() + std::chrono::milliseconds(timeout_ms);
    MYSQL* conn = nullptr;
    std::unique_lock<std::mutex> lock(mutex_);
    for (;;) {
        if (!pool_.empty()) {
            conn = pool_.front();
            pool_.pop();
            ++in_use_;
            lock.unlock();
            if (validate_connection(conn)) break;
            lock.lock();
            --in_use_;
            cv_.notify_one();
        }
        const auto now = Clock::now();
        if (now >= deadline) throw std::runtime_error("DB pool: acquire timeout");
        if (!pool_.empty()) continue;
        if (connecting_ || in_use_ >= pool_size_) {
            cv_.wait_until(lock, deadline);
        } else if (now < retry_after_) {
            cv_.wait_until(lock, std::min(deadline, retry_after_));
        } else {
            // Reserve the slot before unlocking. Only one handshake at a time.
            connecting_ = true;
            ++in_use_;
            lock.unlock();
            try {
                conn = create_connection();
            } catch (...) {
                lock.lock();
                --in_use_;
                connecting_ = false;
                retry_after_ = Clock::now() + std::chrono::milliseconds(500);
                cv_.notify_all();
                throw;
            }
            lock.lock();
            connecting_ = false;
            lock.unlock();
            cv_.notify_one();
            break;
        }
    }

    DbConn* handle;
    try {
        handle = new DbConn(conn);
    } catch (...) {
        release(conn);
        throw;
    }
    // shared_ptr also invokes the deleter if allocating its control block fails.
    return std::shared_ptr<DbConn>(handle, [this](DbConn* dc) {
        release(dc->get());
        delete dc;
    });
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
