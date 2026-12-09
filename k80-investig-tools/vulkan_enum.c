/*
 * vulkan_enum.c - enumerate Vulkan physical devices without Vulkan headers.
 *
 * Everything is resolved from libvulkan.so.1 with dlsym, and the handful of
 * structures used are declared here with the same layout the ABI defines.
 *
 * Build: gcc -O2 -o vulkan_enum vulkan_enum.c -ldl
 * Choose ICDs with VK_ICD_FILENAMES (or VK_DRIVER_FILES on newer loaders).
 *
 * Exit: 0 = at least one device, 1 = instance but no devices,
 *       2 = could not create an instance.
 */
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef void *VkInstance;
typedef void *VkPhysicalDevice;
typedef int32_t VkResult;
typedef uint32_t u32;
typedef uint64_t u64;

static VkResult (*p_vkCreateInstance)(const void *, const void *, VkInstance *);
static void (*p_vkDestroyInstance)(VkInstance, const void *);
static VkResult (*p_vkEnumeratePhysicalDevices)(VkInstance, u32 *, VkPhysicalDevice *);
static void (*p_vkGetPhysicalDeviceProperties)(VkPhysicalDevice, void *);
static void (*p_vkGetPhysicalDeviceMemoryProperties)(VkPhysicalDevice, void *);
static VkResult (*p_vkEnumerateDeviceExtensionProperties)(VkPhysicalDevice, const char *,
                                                          u32 *, void *);

/* Real layout only for what we read back from the driver. */
struct DevProps {                       /* VkPhysicalDeviceProperties prefix */
    u32 apiVersion, driverVersion, vendorID, deviceID, deviceType;
    char deviceName[256];
    unsigned char pipelineCacheUUID[16];
    /* limits + sparseProperties follow; we do not read them */
};
struct MemHeap { u64 size; u32 flags; /* pad */ u32 _p; };
struct MemProps {                       /* VkPhysicalDeviceMemoryProperties */
    u32 typeCount;
    struct { u32 flags, heapIndex; } types[32];
    u32 heapCount;
    struct MemHeap heaps[16];
};
struct ExtProps { char name[256]; u32 spec, _p; u32 version; };

struct AppInfo { u32 sType, _p; const char *app, *engine; u32 appVer, apiVer; };
struct InstanceCI { u32 sType, _p; const void *flags_; const struct AppInfo *ai;
                   u32 nLayers, nExt; const char *const *layers, *const *exts; };

int main(int argc, char **argv)
{
    void *h = dlopen(argc > 1 ? argv[1] : "libvulkan.so.1", RTLD_NOW);
    if (!h) {
        printf("cannot load the Vulkan loader: %s\n", dlerror());
        return 2;
    }
#define SYM(v) do { p_##v = dlsym(h, #v); if (!p_##v) { printf("loader lacks %s\n", #v); return 2; } } while (0)
    SYM(vkCreateInstance);
    SYM(vkDestroyInstance);
    SYM(vkEnumeratePhysicalDevices);
    SYM(vkGetPhysicalDeviceProperties);
    SYM(vkGetPhysicalDeviceMemoryProperties);
    SYM(vkEnumerateDeviceExtensionProperties);
#undef SYM

    struct AppInfo ai = {1, 0, "vulkan_enum", "vulkan_enum", 1, (1u << 22)}; /* api 1.0 */
    struct InstanceCI ci = {1, 0, NULL, &ai, 0, 0, NULL, NULL};
    VkInstance inst = NULL;

    VkResult r = p_vkCreateInstance(&ci, NULL, &inst);
    if (r != 0) {
        printf("vkCreateInstance failed, VkResult %d\n", r);
        return 2;
    }

    u32 n = 0;
    p_vkEnumeratePhysicalDevices(inst, &n, NULL);
    if (n == 0) {
        printf("no Vulkan physical devices\n");
        p_vkDestroyInstance(inst, NULL);
        return 1;
    }
    if (n > 16)
        n = 16;
    VkPhysicalDevice devs[16];
    p_vkEnumeratePhysicalDevices(inst, &n, devs);

    printf("%u Vulkan device(s)\n", n);
    for (u32 i = 0; i < n; i++) {
        struct DevProps p;
        struct MemProps m;
        memset(&p, 0, sizeof p);
        memset(&m, 0, sizeof m);
        p_vkGetPhysicalDeviceProperties(devs[i], &p);
        p_vkGetPhysicalDeviceMemoryProperties(devs[i], &m);

        u64 vram = 0;
        for (u32 h2 = 0; h2 < m.heapCount; h2++)
            if (m.heaps[h2].flags & 1)
                vram += m.heaps[h2].size;

        u32 count = 0;
        p_vkEnumerateDeviceExtensionProperties(devs[i], NULL, &count, NULL);
        u32 get = count > 96 ? 96 : count;
        struct ExtProps ext[96];
        memset(ext, 0, sizeof ext);
        p_vkEnumerateDeviceExtensionProperties(devs[i], NULL, &get, ext);

        int has16 = 0, has8 = 0, hasDed = 0;
        for (u32 e = 0; e < get; e++) {
            if (!strcmp(ext[e].name, "VK_KHR_16bit_storage")) has16 = 1;
            if (!strcmp(ext[e].name, "VK_KHR_8bit_storage")) has8 = 1;
            if (!strcmp(ext[e].name, "VK_KHR_dedicated_allocation")) hasDed = 1;
        }

        printf("  %u: %s\n", i, p.deviceName);
        printf("     api %u.%u.%u driver 0x%06x vendor 0x%04x device 0x%04x | device-local %llu MiB\n",
               p.apiVersion >> 22, (p.apiVersion >> 12) & 0x3ff, p.apiVersion & 0xfff,
               p.driverVersion & 0xffffff, p.vendorID, p.deviceID,
               (unsigned long long)(vram >> 20));
        printf("     VK_KHR_16bit_storage=%d VK_KHR_8bit_storage=%d dedicated_allocation=%d "
               "(%u extensions)\n", has16, has8, hasDed, count);
    }
    p_vkDestroyInstance(inst, NULL);
    return 0;
}
