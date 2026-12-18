/*
 * vulkan_test.c - enumerate Vulkan physical devices through the system loader.
 *
 * Build: gcc -O2 -o vulkan_test vulkan_test.c -lvulkan
 * Point the loader at a chosen ICD with VK_ICD_FILENAMES / VK_DRIVER_FILES.
 *
 * Prints each device's name, driver, API version, and the extensions that
 * llama.cpp's Vulkan backend cares about (16-bit and 8-bit storage, float16/int8
 * shader features, dedicated allocation). Exit 0 when at least one device was
 * enumerated, 1 when none, 2 when instance creation failed.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

int main(void)
{
    VkApplicationInfo app = {0};
    VkInstanceCreateInfo ci = {0};
    VkInstance inst = VK_NULL_HANDLE;
    VkResult r;
    uint32_t n = 0;
    static VkPhysicalDevice devs[16];

    app.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO;
    app.pApplicationName = "vulkan_test";
    app.apiVersion = VK_API_VERSION_1_1;
    ci.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO;
    ci.pApplicationInfo = &app;

    r = vkCreateInstance(&ci, NULL, &inst);
    if (r != VK_SUCCESS) {
        printf("vkCreateInstance failed: %d\n", r);
        return 2;
    }
    if (vkEnumeratePhysicalDevices(inst, &n, NULL) != VK_SUCCESS || n == 0) {
        printf("no Vulkan physical devices\n");
        return 1;
    }
    if (n > 16)
        n = 16;
    vkEnumeratePhysicalDevices(inst, &n, devs);

    printf("%u Vulkan device(s)\n", n);
    for (uint32_t i = 0; i < n; i++) {
        VkPhysicalDeviceProperties p;
        VkPhysicalDeviceMemoryProperties m;
        VkPhysicalDeviceVulkan12Features f12 = {0};
        VkPhysicalDeviceFeatures2 f2 = {0};
        uint32_t next = 0, count = 0;

        vkGetPhysicalDeviceProperties(devs[i], &p);
        vkGetPhysicalDeviceMemoryProperties(devs[i], &m);
        /* shaderInt8 / shaderFloat16 live in VkPhysicalDeviceVulkan12Features,
           not in VkPhysicalDeviceFeatures -- query them through the pNext
           chain of VkPhysicalDeviceFeatures2. */
        f12.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES;
        f2.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
        f2.pNext = &f12;
        vkGetPhysicalDeviceFeatures2(devs[i], &f2);
        vkEnumerateDeviceExtensionProperties(devs[i], NULL, &count, NULL);

        size_t vram = 0;
        for (uint32_t h = 0; h < m.memoryHeapCount; h++)
            if (m.memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT)
                vram += m.memoryHeaps[h].size;

        /* only ask for the names; a static cap keeps this dependency-free */
        static VkExtensionProperties ext[64];
        next = count > 64 ? 64 : count;
        if (vkEnumerateDeviceExtensionProperties(devs[i], NULL, &next, ext) == VK_SUCCESS) {
            int has_16bit = 0, has_8bit = 0, has_ded = 0;
            for (uint32_t e = 0; e < next; e++) {
                if (!strcmp(ext[e].extensionName, "VK_KHR_16bit_storage")) has_16bit = 1;
                if (!strcmp(ext[e].extensionName, "VK_KHR_8bit_storage")) has_8bit = 1;
                if (!strcmp(ext[e].extensionName, "VK_KHR_dedicated_allocation")) has_ded = 1;
            }
            printf("  %u: %s (driver %u, Vulkan %u.%u.%u, ~%zu MiB device-local)\n",
                   i, p.deviceName, p.driverVersion,
                   VK_API_VERSION_MAJOR(p.apiVersion), VK_API_VERSION_MINOR(p.apiVersion),
                   VK_API_VERSION_PATCH(p.apiVersion), vram >> 20);
            printf("     vendorID 0x%04x deviceID 0x%04x | 16bit_storage=%d 8bit_storage=%d "
                   "shaderInt8=%d shaderFloat16=%d dedicated_alloc=%d\n",
                   p.vendorID, p.deviceID, has_16bit, has_8bit,
                   f12.shaderInt8, f12.shaderFloat16, has_ded);
        }
    }
    vkDestroyInstance(inst, NULL);
    return 0;
}
