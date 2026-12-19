// Independent instruction-set diagnostic. Only the test process executes the
// selected operation. No signal interception. Android records its default action.
#include <android/native_activity.h>
#include <android/log.h>
#include <signal.h>

#ifndef __aarch64__
#error Only build this diagnostic for ARM64.
#endif

void ANativeActivity_onCreate(ANativeActivity *activity, void *saved, size_t length) {
    JNIEnv *env = activity->env;
    jclass cls = (*env)->GetObjectClass(env, activity->clazz);
    jmethodID get_intent = (*env)->GetMethodID(env, cls, "getIntent", "()Landroid/content/Intent;");
    jobject intent = (*env)->CallObjectMethod(env, activity->clazz, get_intent);
    jclass icls = (*env)->GetObjectClass(env, intent);
    jmethodID read_int = (*env)->GetMethodID(env, icls, "getIntExtra", "(Ljava/lang/String;I)I");
    jstring key = (*env)->NewStringUTF(env, "test_case");
    jint mode = (*env)->CallIntMethod(env, intent, read_int, key, 0);
    if ((*env)->ExceptionCheck(env) || mode < 1 || mode > 2) return;
    __android_log_print(ANDROID_LOG_INFO, "ArmFault", "case=%d abi=arm64-v8a", mode);
    if (mode == 1) {
        raise(SIGTRAP);
    } else {
        __asm__ volatile ("brk #1");
    }
    __android_log_print(ANDROID_LOG_INFO, "ArmFault", "operation returned");
}
