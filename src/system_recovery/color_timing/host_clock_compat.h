#pragma once
#include <cerrno>
#include <ctime>
using clockid_t=int;
inline int clock_gettime(clockid_t,timespec*) noexcept { errno=ENOSYS; return -1; }
#ifndef ESTALE
#define ESTALE 116
#endif
