#include "runner.hpp"
#include "sandbox.hpp"
#include <algorithm>
#include "../util/tmpfile.hpp"
#include "../config.hpp"
#include "../util/logger.hpp"
#include <unistd.h>
#include <sys/wait.h>
#include <sys/time.h>
#include <signal.h>
#include <fcntl.h>
#include <cstring>
#include <iostream>
#include <errno.h>

extern Config g_config;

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

RunResult run_single(const std::string& binary_path, const TestCase& tc,
                     int time_limit_sec, int memory_limit_mb, const std::string& language) {
    RunResult result;
    result.index = tc.order_index;
    result.expected_output = tc.expected_output;
    result.input_data = tc.input_data;
    result.time_ms = 0;
    result.memory_kb = 0;

    TmpFile input_file(g_config.tmp_dir, "oj_in_", ".txt");
    TmpFile output_file(g_config.tmp_dir, "oj_out_", ".txt");
    TmpFile err_file(g_config.tmp_dir, "oj_err_", ".txt");

    if (!input_file.valid() || !output_file.valid() || !err_file.valid()) {
        result.status = "SE";
        LOG_ERROR("Runner: failed to create temp files for test case #" + std::to_string(tc.order_index));
        return result;
    }

    if (!write_all(input_file.fd(), tc.input_data.c_str(), tc.input_data.size())) {
        result.status = "SE";
        LOG_ERROR("Runner: failed to write input file for test case #" + std::to_string(tc.order_index));
        return result;
    }
    input_file.close();
    output_file.close();
    err_file.close();

    int input_fd = open(input_file.path().c_str(), O_RDONLY);
    int output_fd = open(output_file.path().c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600);
    int err_fd = open(err_file.path().c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600);

    if (input_fd < 0 || output_fd < 0 || err_fd < 0) {
        if (input_fd >= 0) close(input_fd);
        if (output_fd >= 0) close(output_fd);
        if (err_fd >= 0) close(err_fd);
        result.status = "SE";
        return result;
    }

    struct timeval start_tv, end_tv;
    gettimeofday(&start_tv, nullptr);

    const bool java = language == "java";
    const bool python = language == "python";
    auto work = binary_path.substr(0, binary_path.rfind('/'));
    auto heap = "-Xmx" + std::to_string(std::max(8, memory_limit_mb - 32)) + "m";
    char* env[] = {const_cast<char*>("LANG=C.UTF-8"), nullptr};
    // EOF means exec succeeded. A setup failure is distinct from user exit codes.
    int setup[2];
    if (pipe2(setup, O_CLOEXEC)) {
        close(input_fd);
        close(output_fd);
        close(err_fd);
        result.status = "SE";
        return result;
    }
    pid_t pid = fork();
    if (pid == 0) {
        struct rlimit rl;

        rl.rlim_cur = time_limit_sec;
        rl.rlim_max = time_limit_sec + 1;
        setrlimit(RLIMIT_CPU, &rl);

        rlim_t mem_bytes = (rlim_t)memory_limit_mb * 1024 * 1024;
        // HotSpot reserves virtual address space. Check actual RSS below.
        if (java) mem_bytes += 1024ULL * 1024 * 1024;
        rl.rlim_cur = mem_bytes;
        rl.rlim_max = mem_bytes + (1 * 1024 * 1024);
        setrlimit(RLIMIT_AS, &rl);

        rl.rlim_cur = 0;
        rl.rlim_max = 0;
        setrlimit(RLIMIT_CORE, &rl);

        // JVM threads also count towards the UID-wide Linux process limit.
        rl.rlim_cur = rl.rlim_max = java ? 160 : 1;
        setrlimit(RLIMIT_NPROC, &rl);

        // Allow file writes up to 10MB for output buffering
        rl.rlim_cur = 10 * 1024 * 1024;
        rl.rlim_max = 10 * 1024 * 1024;
        setrlimit(RLIMIT_FSIZE, &rl);

        dup2(input_fd, STDIN_FILENO);
        dup2(output_fd, STDOUT_FILENO);
        dup2(err_fd, STDERR_FILENO);

        close(input_fd);
        close(output_fd);
        close(err_fd);

        if (!restrict_job(work, false, java)) {
            write_all(setup[1], "!", 1);
            _exit(125);
        }
        if (java) {
            execle("/usr/bin/java", "java", "-XX:ActiveProcessorCount=1", "-XX:+UseSerialGC",
                   "-XX:-UsePerfData", "-XX:-UseCompressedClassPointers", "-Xms4m", heap.c_str(),
                   "-XX:ReservedCodeCacheSize=32m", "-XX:MaxMetaspaceSize=64m",
                   "-XX:+ExitOnOutOfMemoryError", "-cp", ".", "Main", nullptr, env);
        } else if (python) {
            execle("/usr/bin/python3", "python3", "-I", "-S", "-B", "main.py", nullptr, env);
        } else {
            execle(binary_path.c_str(), "main", nullptr, env);
        }
        write_all(setup[1], "!", 1);
        _exit(127);
    } else if (pid > 0) {
        close(setup[1]);
        close(input_fd);
        close(output_fd);
        close(err_fd);

        int status = 0;
        struct rusage rusage;
        memset(&rusage, 0, sizeof(rusage));

        // Wall-clock timeout: poll with WNOHANG, kill child if exceeded
        int max_wait_ms = (time_limit_sec + 2) * 1000;
        int waited = 0;
        bool timed_out = false;

        bool over_memory = false;
        while (waited < max_wait_ms) {
            pid_t w = wait4(pid, &status, WNOHANG, &rusage);
            if (w > 0) break;
            if (w < 0) {
                if (errno != EINTR) break;
            }
            if (java) {
                auto path = "/proc/" + std::to_string(pid) + "/statm";
                if (FILE* stats = fopen(path.c_str(), "r")) {
                    long pages = 0;
                    if (fscanf(stats, "%*d %ld", &pages) == 1 &&
                        pages * sysconf(_SC_PAGESIZE) > memory_limit_mb * 1024LL * 1024) {
                        over_memory = true;
                        kill(pid, SIGKILL);
                    }
                    fclose(stats);
                }
            }
            usleep(50000); // 50ms
            waited += 50;
        }

        if (waited >= max_wait_ms) {
            timed_out = true;
            kill(pid, SIGKILL);
            waitpid(pid, &status, 0);
        }

        gettimeofday(&end_tv, nullptr);

        result.time_ms = (rusage.ru_utime.tv_sec + rusage.ru_stime.tv_sec) * 1000 +
                         (rusage.ru_utime.tv_usec + rusage.ru_stime.tv_usec) / 1000;
        result.memory_kb = rusage.ru_maxrss;

        // Read output
        {
            int fd = open(output_file.path().c_str(), O_RDONLY);
            if (fd >= 0) {
                char buf[8192];
                ssize_t n;
                while ((n = read(fd, buf, sizeof(buf))) > 0) {
                    result.actual_output.append(buf, n);
                }
                close(fd);
            }
        }

        auto trim = [](std::string& s) {
            while (!s.empty() && (s.back() == '\n' || s.back() == '\r' || s.back() == ' ')) {
                s.pop_back();
            }
        };
        trim(result.actual_output);
        trim(result.expected_output);

        char failure;
        bool failed_setup = read(setup[0], &failure, 1) == 1;
        close(setup[0]);
        int memory_limit_kb = memory_limit_mb * 1024;
        if (over_memory || result.memory_kb > memory_limit_kb) {
            result.status = "MLE";
        } else if (timed_out) {
            result.status = "TLE";
        } else if (WIFEXITED(status)) {
            int exit_code = WEXITSTATUS(status);
            if (failed_setup) {
                result.status = "SE";
            } else if (java && exit_code == 3 && result.actual_output.find("OutOfMemoryError") != std::string::npos) {
                result.status = "MLE";
            } else if (exit_code == 0) {
                if (result.actual_output == result.expected_output) {
                    result.status = "AC";
                } else {
                    result.status = "WA";
                }
            } else {
                result.status = "RE";
            }
        } else if (WIFSIGNALED(status)) {
            int sig = WTERMSIG(status);
            if (sig == SIGXCPU || sig == SIGKILL) {
                long wall_ms = (end_tv.tv_sec - start_tv.tv_sec) * 1000 +
                               (end_tv.tv_usec - start_tv.tv_usec) / 1000;
                if (wall_ms >= time_limit_sec * 1000) {
                    result.status = "TLE";
                } else {
                    result.status = "MLE";
                }
            } else if (sig == SIGSEGV) {
                if (result.memory_kb > 0 && memory_limit_kb > 0 &&
                    static_cast<long>(result.memory_kb) >= memory_limit_kb * 80 / 100) {
                    result.status = "MLE";
                } else {
                    result.status = "RE";
                }
            } else {
                result.status = "RE";
            }
        } else {
            result.status = "SE";
        }
    } else {
        if (input_fd >= 0) close(input_fd);
        if (output_fd >= 0) close(output_fd);
        if (err_fd >= 0) close(err_fd);
        result.status = "SE";
        close(setup[0]);
        close(setup[1]);
        LOG_ERROR("Runner: fork() failed for test case #" + std::to_string(tc.order_index));
    }

    return result;
}
