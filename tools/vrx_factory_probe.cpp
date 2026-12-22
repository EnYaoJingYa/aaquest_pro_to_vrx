// Only for isolated ARM64 execution with the pinned Quest 2 v74 engine.
#include <dlfcn.h>
#include <link.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>

static uintptr_t base;

static int locate(struct dl_phdr_info *info, size_t size, void *unused) {
    (void)size;
    (void)unused;
    const char *name = strrchr(info->dlpi_name, '/');
    if (!strcmp(name ? name + 1 : info->dlpi_name, "libtrackingengines.so"))
        base = info->dlpi_addr;
    return 0;
}

int main(void) {
    if (!dlopen("libtrackingengines.so", RTLD_NOW)) _exit(1);
    dl_iterate_phdr(locate, NULL);
    if (!base) _exit(2);
    // Private channel to install read-only observations at relocated guest addresses.
    if (write(4, &base, sizeof(base)) != sizeof(base)) _exit(3);
    for (;;) {
        struct { uint32_t length, side; uint64_t address; double rate; } header;
        static char text[16384];
        ssize_t size = read(3, &header, sizeof(header));
        if (!size) _exit(0);
        if (size != sizeof(header) || header.side > 1 || !header.address) _exit(3);
        uint32_t n = header.length;
        if (n < 24 || n >= sizeof(text) || read(3, text, n) != n) _exit(3);
        text[n] = 0;

        // trackingservice 0xe7550. Only the calibration path is exercised.
        // The 500 Hz default and empty revision strings are fixture values.
        const char *name = header.side ? "CONTROLLER_JEDI_RIGHT" : "CONTROLLER_JEDI_LEFT";
        uintptr_t desc[0xf8/8] = {0};
        desc[0] = (uintptr_t)name;
        desc[1] = strlen(name);
        desc[0x20/8] = desc[0x40/8] = desc[0x68/8] = desc[0xb8/8] = (uintptr_t)"";
        desc[0x60/8] = header.address;
        memcpy(&desc[0x88/8], &header.rate, sizeof(header.rate));
        desc[0x90/8] = 0x101;
        desc[0x98/8] = (uintptr_t)text;
        desc[0xa0/8] = n;
        desc[0xd8/8] = (uintptr_t)"Oculus Touch Controller";
        desc[0xe0/8] = strlen((const char *)desc[0xd8/8]);
        auto accept = reinterpret_cast<int (*)(uintptr_t, const void *)>(base + 0xb91690);
        if (accept(header.address ^ 1, desc)) _exit(4);
        uint32_t result = accept(header.address, desc);
        if (write(1, &result, sizeof(result)) != sizeof(result)) _exit(5);
    }
}
