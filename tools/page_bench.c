// Costs of committing transient anonymous memory in the disposable x86-64 guest.
#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>

static int64_t nanos(clockid_t clock) {
    struct timespec ts;
    if (clock_gettime(clock, &ts)) {
        perror("clock_gettime");
        exit(1);
    }
    return ts.tv_sec * INT64_C(1000000000) + ts.tv_nsec;
}

static int trial(int index, int huge, int fill) {
    const size_t size = 22u << 20;
    struct rusage before, after;
    getrusage(RUSAGE_SELF, &before);
    const int64_t start = nanos(CLOCK_MONOTONIC);
    unsigned char *p = mmap(NULL, size, PROT_READ | PROT_WRITE,
                            MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) return -1;
    if (huge && madvise(p, size, MADV_HUGEPAGE)) return -1;
    const int64_t run = nanos(CLOCK_THREAD_CPUTIME_ID);
    const int64_t begin = nanos(CLOCK_MONOTONIC);
    if (fill) {
        memset(p, 0x55, size);
        __asm__ volatile("" : : "r"(p) : "memory");
    } else {
        for (size_t n = 0; n < size; n += 4096) ((volatile unsigned char *)p)[n] = 0x55;
    }
    const int64_t written = nanos(CLOCK_MONOTONIC);
    const int64_t cpu = nanos(CLOCK_THREAD_CPUTIME_ID) - run;
    getrusage(RUSAGE_SELF, &after);
    if (munmap(p, size)) return -1;
    printf("%d %d %d %" PRId64 " %" PRId64 " %ld %ld %" PRId64 " %ld %ld\n",
           index, fill, huge, written-begin, nanos(CLOCK_MONOTONIC)-start,
           after.ru_minflt-before.ru_minflt, after.ru_majflt-before.ru_majflt,
           cpu, after.ru_nvcsw-before.ru_nvcsw, after.ru_nivcsw-before.ru_nivcsw);
    return 0;
}

int main(void) {
    for (int i = -4; i < 32; ++i) {
        for (int j = 0; j < 4; ++j) {
            const int mode = (i & 1) ? 3-j : j;
            if (trial(i, mode & 1, mode >> 1)) {
                perror("page benchmark");
                return 1;
            }
        }
        struct timespec pause = {0, 10000000};
        nanosleep(&pause, NULL);
    }
    return 0;
}
