#pragma once
#include <string>

// Applied in a fresh child before exec. Only the compiler can write in work.
bool restrict_job(const std::string& work, bool compiler, bool jvm);
