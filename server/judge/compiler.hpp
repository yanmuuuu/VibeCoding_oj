#pragma once
#include <string>
#include <memory>

struct CompileResult {
    bool success = false;
    std::string error;
    std::string binary_path;
    std::shared_ptr<std::string> workspace;
    long binary_size = 0;
};

CompileResult compile_code(const std::string& code, const std::string& tmp_dir, int timeout_sec, const std::string& language = "cpp");
