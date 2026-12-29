#include "sandbox.hpp"
#include <fcntl.h>
#include <linux/landlock.h>
#include <linux/close_range.h>
#include <sched.h>
#include <seccomp.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <cerrno>

namespace {
bool allow(int rules, const char* path, uint64_t access) {
    int fd = open(path, O_PATH | O_CLOEXEC);
    if (fd < 0) return errno == ENOENT;
    landlock_path_beneath_attr rule{};
    rule.parent_fd = fd;
    rule.allowed_access = access;
    bool ok = syscall(SYS_landlock_add_rule, rules, LANDLOCK_RULE_PATH_BENEATH, &rule, 0) == 0;
    close(fd);
    return ok;
}
}

bool restrict_job(const std::string& work, bool compiler, bool jvm) {
    if (close_range(3, ~0U, CLOSE_RANGE_CLOEXEC) || chdir(work.c_str()) ||
        prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)) return false;

    // Landlock ABI 3 includes TRUNCATE. Fail closed on unsupported hosts.
    constexpr uint64_t read = LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR;
    constexpr uint64_t rx = read | LANDLOCK_ACCESS_FS_EXECUTE;
    constexpr uint64_t all = (LANDLOCK_ACCESS_FS_TRUNCATE << 1) - 1;
    landlock_ruleset_attr attr{};
    attr.handled_access_fs = all;
    int rules = syscall(SYS_landlock_create_ruleset, &attr, sizeof(attr), 0);
    if (rules < 0) return false;
    if (!allow(rules, work.c_str(), compiler ? all : rx) ||
        !allow(rules, "/usr", rx) ||
        !allow(rules, "/etc/ld.so.cache", LANDLOCK_ACCESS_FS_READ_FILE) ||
        !allow(rules, "/etc/java-17-openjdk", read) ||
        !allow(rules, "/dev/null", LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_WRITE_FILE) ||
        !allow(rules, "/dev/urandom", LANDLOCK_ACCESS_FS_READ_FILE) ||
        !allow(rules, "/dev/random", LANDLOCK_ACCESS_FS_READ_FILE) ||
        syscall(SYS_landlock_restrict_self, rules, 0)) return false;
    close(rules);

    auto ctx = seccomp_init(SCMP_ACT_ALLOW);
    if (!ctx) return false;
    const auto deny = SCMP_ACT_ERRNO(EPERM);
    for (int nr : {SCMP_SYS(socket), SCMP_SYS(connect), SCMP_SYS(ptrace),
                   SCMP_SYS(process_vm_readv), SCMP_SYS(process_vm_writev),
                   SCMP_SYS(kill), SCMP_SYS(tkill), SCMP_SYS(pidfd_send_signal),
                   SCMP_SYS(pidfd_getfd), SCMP_SYS(io_uring_setup), SCMP_SYS(unshare),
                   SCMP_SYS(setns)}) {
        if (seccomp_rule_add(ctx, deny, nr, 0)) return false;
    }
    if (seccomp_rule_add(ctx, deny, SCMP_SYS(tgkill), 1, SCMP_A0(SCMP_CMP_NE, getpid())) ||
        seccomp_rule_add(ctx, deny, SCMP_SYS(prlimit64), 1, SCMP_A0(SCMP_CMP_NE, 0))) return false;
    if (!compiler) {
        if (seccomp_rule_add(ctx, deny, SCMP_SYS(fork), 0) ||
            seccomp_rule_add(ctx, deny, SCMP_SYS(vfork), 0) ||
            seccomp_rule_add(ctx, SCMP_ACT_ERRNO(ENOSYS), SCMP_SYS(clone3), 0)) return false;
        if (jvm) {
            if (seccomp_rule_add(ctx, deny, SCMP_SYS(clone), 1,
                    SCMP_A0(SCMP_CMP_MASKED_EQ, CLONE_THREAD, 0))) return false;
        } else if (seccomp_rule_add(ctx, deny, SCMP_SYS(clone), 0)) return false;
    }
    bool ok = seccomp_load(ctx) == 0;
    seccomp_release(ctx);
    return ok;
}
