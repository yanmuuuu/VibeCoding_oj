#include "compiler.hpp"
#include "sandbox.hpp"
#include <filesystem>
#include "../util/tmpfile.hpp"
#include "../util/logger.hpp"
#include <unistd.h>
#include <sys/wait.h>
#include <sys/stat.h>
#include <sys/resource.h>
#include <signal.h>
#include <fcntl.h>
#include <cstring>
#include <iostream>
#include <cerrno>

static bool write_all(int fd, const char* data, size_t size) {
    size_t written = 0;
    while (written < size) {
        ssize_t n = write(fd, data + written, size - written);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (n == 0) return false;
        written += static_cast<size_t>(n);
    }
    return true;
}

CompileResult compile_code(const std::string& code, const std::string& tmp_dir, int timeout_sec,
                           const std::string& language) {
    CompileResult result;
    const bool java = language == "java";
    const bool python = language == "python";
    std::string work = std::filesystem::absolute(tmp_dir).string() + "/job_XXXXXX";
    if (!mkdtemp(work.data())) {
        result.error = "创建工作目录失败";
        return result;
    }
    result.workspace.reset(new std::string(work), [](std::string* dir) {
        std::error_code ec;
        std::filesystem::remove_all(*dir, ec);
        delete dir;
    });
    std::string source = work + (java ? "/Main.java" : python ? "/main.py" : "/main.cpp");
    std::string bin_path = python ? source : work + (java ? "/Main.class" : "/main");
    int fd = open(source.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd < 0 || !write_all(fd, code.data(), code.size())) {
        if (fd >= 0) close(fd);
        result.error = "写入源码失败";
        return result;
    }
    close(fd);
    std::string temp = "TMPDIR=" + work;
    char* env[] = {temp.data(), const_cast<char*>("PATH=/usr/bin:/bin"),
                   const_cast<char*>("LANG=C.UTF-8"), nullptr};
    // Create stderr capture file
    TmpFile err_file(tmp_dir, "oj_ce_", ".txt");
    if (!err_file.valid()) {
        result.error = "创建编译日志失败";
        return result;
    }

    pid_t pid = fork();
    if (pid == 0) {
        setpgid(0, 0);
        struct rlimit rl;
        rl.rlim_cur = timeout_sec > 0 ? timeout_sec : 10;
        rl.rlim_max = rl.rlim_cur + 1;
        setrlimit(RLIMIT_CPU, &rl);

        rl.rlim_cur = (java ? 2048LL : 1024LL) * 1024 * 1024;
        rl.rlim_max = (java ? 2048LL : 1024LL) * 1024 * 1024;
        setrlimit(RLIMIT_AS, &rl);

        rl.rlim_cur = 0;
        rl.rlim_max = 0;
        setrlimit(RLIMIT_CORE, &rl);

        rl.rlim_cur = 64 * 1024 * 1024;
        rl.rlim_max = 64 * 1024 * 1024;
        setrlimit(RLIMIT_FSIZE, &rl);

        dup2(err_file.fd(), STDERR_FILENO);
        close(err_file.fd());
        int nullfd = open("/dev/null", O_RDWR);
        if (nullfd < 0 || dup2(nullfd, STDIN_FILENO) < 0 ||
            dup2(STDERR_FILENO, STDOUT_FILENO) < 0 || !restrict_job(work, true, java)) _exit(125);
        if (python) {
            execle("/usr/bin/python3", "python3", "-I", "-S", "-B", "-c",
                   "compile(open('main.py','rb').read(),'main.py','exec')", nullptr, env);
        } else if (java) {
            execle("/usr/bin/javac", "javac", "-J-XX:ActiveProcessorCount=1", "-J-XX:+UseSerialGC",
                   "-J-XX:-UsePerfData", "-J-XX:-UseCompressedClassPointers", "-J-Xmx192m",
                   "-J-XX:ReservedCodeCacheSize=32m", "-proc:none", "-encoding", "UTF-8",
                   "Main.java", nullptr, env);
        } else {
            execle("/usr/bin/g++", "g++", "-O2", "-std=c++17", "-o", "main", "main.cpp", nullptr, env);
        }
        _exit(125);
    } else if (pid > 0) {
        err_file.close();

        // Wait with timeout
        setpgid(pid, pid);
        int status = 0;
        bool timed_out = false;
        int waited = 0;
        while (waited < timeout_sec * 10) {
            pid_t w = waitpid(pid, &status, WNOHANG);
            if (w == pid) break;
            if (w < 0 && errno == EINTR) continue;
            if (w < 0) throw std::runtime_error("compiler wait failed");
            usleep(100000); // 100ms
            waited++;
        }
        if (waited >= timeout_sec * 10) {
            timed_out = true;
            kill(-pid, SIGKILL);
            while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
        }

        // Read stderr
        std::string stderr_output;
        {
            int fd = open(err_file.path().c_str(), O_RDONLY);
            if (fd >= 0) {
                char buf[4096];
                ssize_t n;
                while ((n = read(fd, buf, sizeof(buf))) > 0) {
                    stderr_output.append(buf, n);
                    if (stderr_output.size() >= 16384) break;
                }
                close(fd);
            }
        }

        if (timed_out) {
            result.error = "编译超时";
            LOG_WARNING("Compile: timed out after " + std::to_string(timeout_sec) + "s");
            return result;
        }

        if (WIFEXITED(status) && WEXITSTATUS(status) == 125) throw std::runtime_error("compiler setup failed");
        if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
            result.error = stderr_output.empty() ? "编译失败" : stderr_output;
            LOG_WARNING("Compile: failed - " + result.error);
            return result;
        }

        // Check binary exists
        struct stat st;
        if (stat(bin_path.c_str(), &st) != 0) {
            result.error = "编译后未找到目标文件，Java 请使用 Main 类";
            LOG_ERROR("Compile: binary not found at " + bin_path + " after successful compilation");
            return result;
        }

        result.success = true;
        result.binary_path = bin_path;
        result.binary_size = st.st_size;
        if (java) {
            result.binary_size = 0;
            for (auto& file : std::filesystem::recursive_directory_iterator(work))
                if (file.path().extension() == ".class") result.binary_size += file.file_size();
        }
        LOG_DEBUG("Compile: success -> " + bin_path + " (" + std::to_string(st.st_size) + " bytes)");
        return result;
    } else {
        result.error = "创建编译进程失败";
        LOG_ERROR("Compile: fork() failed");
        return result;
    }
}
