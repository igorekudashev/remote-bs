// Use a separate render context. A VirGL NOP makes QEMU service its fence
// queue even between frames, without touching any guest display or texture.
#include <drm/virtgpu_drm.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/system_properties.h>
#include <time.h>
#include <unistd.h>

static int64_t monotonic_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int submit(int fd) {
    const uint32_t nop = 0; // VIRGL_CCMD_NOP with no object type or payload
    struct drm_virtgpu_execbuffer buf = {
        .size = sizeof(nop), .command = (uintptr_t)&nop, .fence_fd = -1,
    };
    return ioctl(fd, DRM_IOCTL_VIRTGPU_EXECBUFFER, &buf);
}

int main(void) {
    char device[PROP_VALUE_MAX], name[32] = {0};
    __system_property_get("ro.product.device", device);
    if (strcmp(device, "virtio_x86_64")) return 1;
    int fd = open("/dev/dri/renderD128", O_RDWR | O_CLOEXEC);
    if (fd < 0) return 2;
    struct drm_version ver = {.name_len = sizeof(name)-1, .name = name};
    if (ioctl(fd, DRM_IOCTL_VERSION, &ver) || strcmp(name, "virtio_gpu")) return 3;
    uint64_t enabled = 0;
    struct drm_virtgpu_getparam p = {
        .param = VIRTGPU_PARAM_3D_FEATURES, .value = (uintptr_t)&enabled
    };
    if (ioctl(fd, DRM_IOCTL_VIRTGPU_GETPARAM, &p) || !enabled) return 4;
    if (submit(fd)) return 5;
    puts("READY");
    fflush(stdout);
    struct pollfd control = {.fd = STDIN_FILENO, .events = POLLIN};
    int period = 0;
    int64_t until = monotonic_ms() + 5000;
    while (monotonic_ms() < until) {
        int rc = poll(&control, 1, period ? period : 500);
        if (rc < 0 && errno == EINTR) continue;
        if (rc < 0 || control.revents & (POLLERR | POLLHUP | POLLNVAL)) break;
        if (rc > 0) {
            char c;
            if (read(STDIN_FILENO, &c, 1) != 1 || c < '0' || c > '4') break;
            period = c - '0';
            until = monotonic_ms() + 5000;
        } else if (period && submit(fd)) {
            return 6;
        }
    }
    close(fd);
    return 0;
}
