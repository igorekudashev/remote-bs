#include <android/native_activity.h>
#include <android/log.h>
#include <arm_neon.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdint.h>
#include <time.h>

#if !defined(__aarch64__)
#error Only an ARM64 binary may be used for this comparison
#endif

#define WORDS 16384
static uint32_t src[WORDS], dst[WORDS];

static uint64_t ns(clockid_t timer) {
    struct timespec t;
    if(clock_gettime(timer,&t)!=0) return 0;
    return t.tv_sec*UINT64_C(1000000000)+t.tv_nsec;
}

// Two fixed workloads. No rendering, disk I/O, callbacks or timers inside the loops.
static __attribute__((noinline)) uint32_t dependent(uint32_t x) {
    for(unsigned i=0;i<524288;i++) {
        x^=src[x&(WORDS-1)];
        x=(x<<9)|(x>>23);
        x+=i*2654435761u;
    }
    return x;
}

static __attribute__((noinline)) uint32_t vectors(uint32_t seed) {
    const uint32x4_t add=vdupq_n_u32(seed);
    for(unsigned pass=0;pass<64;pass++) {
        for(unsigned i=0;i<WORDS;i+=4) {
            uint32x4_t v=vld1q_u32(dst+i);
            uint32x4_t w=vld1q_u32(src+i);
            v=vmlaq_u32(add,v,w);
            vst1q_u32(dst+i,veorq_u32(v,vshrq_n_u32(v,13)));
        }
    }
    uint32_t sum=0;
    for(unsigned i=0;i<WORDS;i++) sum+=dst[i];
    return sum;
}

static void* work(void* arg) {
    uint32_t x=17;
    for(unsigned i=0;i<WORDS;i++) {
        x=x*1664525u+1013904223u;
        src[i]=(x>>1)|1u;
        dst[i]=x;
    }
    for(unsigned i=0;i<90;i++) {
        uint64_t start=ns(CLOCK_MONOTONIC),cpu=ns(CLOCK_THREAD_CPUTIME_ID);
        x=dependent(x);
        uint64_t c1=ns(CLOCK_THREAD_CPUTIME_ID),t1=ns(CLOCK_MONOTONIC);
        x=vectors(x);
        uint64_t c2=ns(CLOCK_THREAD_CPUTIME_ID),end=ns(CLOCK_MONOTONIC);
        __android_log_print(ANDROID_LOG_INFO,"ArmWork",
            "%u %"PRIu64" %"PRIu64" %"PRIu64" %"PRIu64" %u",
            i,t1-start,end-t1,c1-cpu,c2-c1,x);
    }
    return NULL;
}

void ANativeActivity_onCreate(ANativeActivity *activity,void *saved,size_t length) {
    pthread_t thread;
    if(!pthread_create(&thread,NULL,work,NULL)) pthread_detach(thread);
}
