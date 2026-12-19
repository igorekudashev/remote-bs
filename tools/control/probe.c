// Only arm64-v8a is packaged. The entire activity runs as native AArch64 code.
#include <android_native_app_glue.h>
#include <android/log.h>
#include <EGL/egl.h>
#include <GLES3/gl3.h>
#include <vulkan/vulkan.h>
#include <stdlib.h>

#if !defined(__aarch64__)
#error This control must contain only AArch64 code
#endif

#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "ArmProbe", __VA_ARGS__)
#define VERIFY(x) do { if (!(x)) { LOG("ERROR %s at line %d", #x, __LINE__); abort(); } } while (0)
static EGLDisplay display = EGL_NO_DISPLAY;
static EGLSurface surface = EGL_NO_SURFACE;
static EGLContext context = EGL_NO_CONTEXT;
static int active, width, height;

static void query_size(void) {
    VERIFY(eglQuerySurface(display, surface, EGL_WIDTH, &width));
    VERIFY(eglQuerySurface(display, surface, EGL_HEIGHT, &height));
}

static void check_vulkan(void) {
    VkApplicationInfo app = {.sType=VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .pApplicationName="Local ArmProbe", .apiVersion=VK_API_VERSION_1_1};
    VkInstanceCreateInfo info = {.sType=VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo=&app};
    VkInstance instance;
    VkResult status = vkCreateInstance(&info, NULL, &instance);
    if (status != VK_SUCCESS) {
        LOG("Vulkan createInstance=%d", status);
        return;
    }
    VkPhysicalDevice devices[8];
    uint32_t count = 0;
    status = vkEnumeratePhysicalDevices(instance, &count, NULL);
    LOG("Vulkan enumerate status=%d count=%u", status, count);
    if (status == VK_SUCCESS && count > 0 && count <= 8 &&
        vkEnumeratePhysicalDevices(instance, &count, devices) == VK_SUCCESS) {
        for (uint32_t i=0; i<count; ++i) {
            VkPhysicalDeviceProperties props;
            vkGetPhysicalDeviceProperties(devices[i], &props);
            LOG("Vulkan %u.%u %s", VK_API_VERSION_MAJOR(props.apiVersion),
                VK_API_VERSION_MINOR(props.apiVersion), props.deviceName);
        }
    }
    vkDestroyInstance(instance, NULL);
}

static void release(void) {
    if (display == EGL_NO_DISPLAY) return;
    eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    eglDestroySurface(display, surface);
    eglDestroyContext(display, context);
    eglTerminate(display);
    display = EGL_NO_DISPLAY;
    surface = EGL_NO_SURFACE;
    context = EGL_NO_CONTEXT;
}

static void on_command(struct android_app *app, int32_t cmd) {
    if (cmd == APP_CMD_GAINED_FOCUS) active = 1;
    if (cmd == APP_CMD_LOST_FOCUS) active = 0;
    if (cmd == APP_CMD_TERM_WINDOW) release();
    if (cmd == APP_CMD_WINDOW_RESIZED && surface != EGL_NO_SURFACE) query_size();
    if (cmd != APP_CMD_INIT_WINDOW || !app->window) return;
    release();
    EGLConfig config;
    EGLint n;
    EGLint attrs[] = {EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
                      EGL_RED_SIZE,8, EGL_GREEN_SIZE,8, EGL_BLUE_SIZE,8, EGL_NONE};
    EGLint ctx[] = {EGL_CONTEXT_CLIENT_VERSION,3,EGL_NONE};
    display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    VERIFY(eglInitialize(display, NULL, NULL));
    VERIFY(eglChooseConfig(display, attrs, &config, 1, &n) && n == 1);
    surface = eglCreateWindowSurface(display, config, app->window, NULL);
    context = eglCreateContext(display, config, EGL_NO_CONTEXT, ctx);
    VERIFY(eglMakeCurrent(display, surface, surface, context));
    VERIFY(eglSwapInterval(display, 1));
    query_size();
    int rc = ANativeWindow_setFrameRate(app->window, 120, ANATIVEWINDOW_FRAME_RATE_COMPATIBILITY_DEFAULT);
    LOG("AArch64 GLES %s renderer=%s size=%dx%d setFrameRate=%d", glGetString(GL_VERSION),
        glGetString(GL_RENDERER), width, height, rc);
}

void android_main(struct android_app *app) {
    app->onAppCmd = on_command;
    check_vulkan();
    unsigned long frame = 0;
    while (!app->destroyRequested) {
        struct android_poll_source *source = NULL;
        int timeout = active && surface != EGL_NO_SURFACE ? 0 : -1;
        int result = ALooper_pollOnce(timeout, NULL, NULL, (void **)&source);
        if (result >= 0 && source) source->process(app, source);
        if (app->destroyRequested || !active || surface == EGL_NO_SURFACE) continue;
        // The first window may be a 1x1 placeholder until the orientation change completes.
        if (width <= 1 || height <= 1 || (frame % 120) == 0) query_size();
        if (width <= 0 || height <= 0) continue;
        glDisable(GL_SCISSOR_TEST);
        glClearColor(.05f, .12f, .21f, 1.f);
        glClear(GL_COLOR_BUFFER_BIT);
        glEnable(GL_SCISSOR_TEST);
        glScissor((int)((frame*7) % width), 0, width/10, height);
        glClearColor(.25f, .87f, .7f, 1.f);
        glClear(GL_COLOR_BUFFER_BIT);
        VERIFY(glGetError() == GL_NO_ERROR);
        VERIFY(eglSwapBuffers(display, surface));
        if ((++frame % 120) == 0) LOG("swapCount=%lu size=%dx%d", frame, width, height);
    }
    release();
}
