/*
 * k80_driver_test.c - compute test for an NVIDIA driver without a CUDA toolkit.
 *
 * Uses the CUDA driver API (libcuda) and the hand-written PTX kernels in
 * k80_kernels.ptx, so it needs only a C compiler. No root is required.
 *
 * For each CUDA device it:
 *   1. runs a vector-add kernel and checks the result on the host, then
 *   2. runs a longer floating-point kernel and reports throughput.
 *
 * Options:
 *   --hold SECONDS      keep contexts and memory alive at the end (so that
 *                      `nvidia-smi` can show this process on the GPUs)
 *   --spin N ITERS     threads and iterations for the load kernel
 *   --managed          also probe CUDA managed (unified) memory
 *
 * Build: gcc -O2 -Wall -Wextra -o k80_driver_test k80_driver_test.c -ldl -lm
 * Run:   ./k80_driver_test /path/to/k80_kernels.ptx [--hold N] [--spin N I] [--managed]
 *
 * Exit code: 0 = the kernel test passed on every device, 1 = a failure,
 *            2 = no usable CUDA driver or device.
 */
#include <dlfcn.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

typedef int CUresult;
typedef int CUdevice;
typedef struct CUctx_st *CUcontext;
typedef struct CUmod_st *CUmodule;
typedef struct CUfunc_st *CUfunction;
typedef struct CUstream_st *CUstream;
typedef unsigned long long CUdeviceptr;

#define CUDA_SUCCESS 0
#define CU_MEM_ATTACH_GLOBAL 1

/* Driver entry points, resolved from libcuda.so.1 at run time. */
#define DRV(name, params) static CUresult (*p_##name) params;
DRV(cuInit, (unsigned int))
DRV(cuDriverGetVersion, (int *))
DRV(cuDeviceGetCount, (int *))
DRV(cuDeviceGet, (CUdevice *, int))
DRV(cuDeviceGetName, (char *, int, CUdevice))
DRV(cuDeviceTotalMem, (size_t *, CUdevice))
DRV(cuDeviceComputeCapability, (int *, int *, CUdevice))
DRV(cuDeviceGetPCIBusId, (char *, int, CUdevice))
DRV(cuDevicePrimaryCtxRetain, (CUcontext *, CUdevice))
DRV(cuDevicePrimaryCtxRelease, (CUdevice))
DRV(cuCtxSetCurrent, (CUcontext))
DRV(cuModuleLoadData, (CUmodule *, const void *))
DRV(cuModuleGetFunction, (CUfunction *, CUmodule, const char *))
DRV(cuMemAlloc, (CUdeviceptr *, size_t))
DRV(cuMemFree, (CUdeviceptr))
DRV(cuMemsetD32, (CUdeviceptr, unsigned int, size_t))
DRV(cuMemcpyDtoH, (void *, CUdeviceptr, size_t))
DRV(cuLaunchKernel, (CUfunction, unsigned, unsigned, unsigned, unsigned, unsigned, unsigned,
                     unsigned, CUstream, void **, void **))
DRV(cuCtxSynchronize, (void))
DRV(cuGetErrorName, (CUresult, const char **))
DRV(cuGetErrorString, (CUresult, const char **))
DRV(cuMemAllocManaged, (CUdeviceptr *, size_t, unsigned))
typedef int CUjit_option;
static CUresult (*p_cuModuleLoadDataEx)(CUmodule *, const void *, unsigned int,
                                         CUjit_option *, void **);
#undef DRV

#define CK(call)                                                          \
    do {                                                                  \
        CUresult r_ = (call);                                             \
        if (r_ != CUDA_SUCCESS) {                                         \
            const char *n_ = "?", *s_ = "?";                              \
            p_cuGetErrorName(r_, &n_);                                    \
            p_cuGetErrorString(r_, &s_);                                  \
            printf("  FAIL: %s -> %s (%s)\n", #call, n_, s_);             \
            return 1;                                                     \
        }                                                                 \
    } while (0)

static void *read_file(const char *path, size_t *len)
{
    FILE *f = fopen(path, "rb");
    char *buf;
    long n;

    if (!f)
        return NULL;
    if (fseek(f, 0, SEEK_END) || (n = ftell(f)) < 0 || fseek(f, 0, SEEK_SET))
        return (void *)(fclose(f), NULL);
    buf = malloc((size_t)n + 1);
    if (!buf)
        return (void *)(fclose(f), NULL);
    if (fread(buf, 1, (size_t)n, f) != (size_t)n)
        return (void *)(fclose(f), free(buf), NULL);
    fclose(f);
    buf[n] = 0;
    *len = (size_t)n;
    return buf;
}

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

/* One vector-add launch and a host-side check of the first and last element. */
static int test_add(CUfunction add, size_t n)
{
    CUdeviceptr a, b, c;
    float host[2];
    unsigned int un = (unsigned int)n;
    void *params[4];

    CK(p_cuMemAlloc(&a, n * sizeof(float)));
    CK(p_cuMemAlloc(&b, n * sizeof(float)));
    CK(p_cuMemAlloc(&c, n * sizeof(float)));
    /* Device memory is filled by bit pattern: 0x42200000 is 40.0f, 0x40000000 is 2.0f. */
    CK(p_cuMemsetD32(a, 0x42200000u, n));
    CK(p_cuMemsetD32(b, 0x40000000u, n));

    params[0] = &a;
    params[1] = &b;
    params[2] = &c;
    params[3] = &un;
    CK(p_cuLaunchKernel(add, (unsigned)((n + 255) / 256), 1, 1, 256, 1, 1, 0, NULL, params, NULL));
    CK(p_cuCtxSynchronize());

    CK(p_cuMemcpyDtoH(&host[0], c, sizeof(host[0])));
    CK(p_cuMemcpyDtoH(&host[1], c + (n - 1) * sizeof(float), sizeof(host[1])));
    p_cuMemFree(a);
    p_cuMemFree(b);
    p_cuMemFree(c);

    if (host[0] != 42.0f || host[1] != 42.0f) {
        printf("  FAIL: vector add gave %g and %g, expected 42 and 42\n", host[0], host[1]);
        return 1;
    }
    printf("  vector-add kernel: OK (%zu elements, 40 + 2 = %g, first and last checked)\n",
           n, host[0]);
    return 0;
}

/* Reference value of one thread of the load kernel, computed in double precision. */
static double spin_reference(size_t index, unsigned int iters)
{
    double x = (double)index;
    unsigned int j;

    for (j = 0; j < iters; ++j)
        x = x * 1.0000001 + 1.0;
    return x;
}

/* Sustained floating-point load; returns the device buffer so the caller can free it later. */
static int test_spin(CUfunction spin, size_t threads, unsigned int iters, CUdeviceptr *out,
                     double *seconds, double *gflops)
{
    float sample[3];
    void *params[2];
    double t0;
    int k;

    CK(p_cuMemAlloc(out, threads * sizeof(float)));
    params[0] = out;
    params[1] = &iters;
    t0 = now_s();
    CK(p_cuLaunchKernel(spin, (unsigned)((threads + 255) / 256), 1, 1, 256, 1, 1, 0, NULL,
                        params, NULL));
    CK(p_cuCtxSynchronize());
    *seconds = now_s() - t0;
    *gflops = (double)threads * iters * 2.0 / (*seconds) / 1e9;

    CK(p_cuMemcpyDtoH(&sample[0], *out, sizeof(sample[0])));
    CK(p_cuMemcpyDtoH(&sample[1], *out + (threads / 2) * sizeof(float), sizeof(sample[1])));
    CK(p_cuMemcpyDtoH(&sample[2], *out + (threads - 1) * sizeof(float), sizeof(sample[2])));
    /* Each thread ends at a value the CPU can reproduce exactly: start at the thread
       index, then x = x * 1.0000001 + 1.0, `iters` times. */
    for (k = 0; k < 3; k++) {
        size_t index = (k == 0) ? 0 : (k == 1 ? threads / 2 : threads - 1);
        double ref = spin_reference(index, iters);
        if (!isfinite(sample[k]) || fabs((double)sample[k] - ref) > 0.01 * fabs(ref) + 1.0) {
            printf("  FAIL: load kernel thread %zu gave %.1f, reference %.1f\n",
                   index, (double)sample[k], ref);
            return 1;
        }
    }
    printf("  load kernel: OK (%zu threads x %u FMAs in %.2f s = %.0f GFLOP/s; 3 samples "
           "(%.1f, %.1f, %.1f) match the CPU reference within 1%%)\n",
           threads, iters, *seconds, *gflops,
           (double)sample[0], (double)sample[1], (double)sample[2]);
    return 0;
}

/*
 * Managed memory needs a CPU mapping of /dev/nvidia-uvm, which the community patch
 * disables on Linux >= 6.15. The CPU access is done in a forked child so that, if the
 * mapping is missing, only the child is lost.
 */
static void probe_managed(void)
{
    CUdeviceptr m = 0;
    CUresult r = p_cuMemAllocManaged(&m, 2 * sizeof(float), CU_MEM_ATTACH_GLOBAL);
    pid_t pid;
    int status = 0;

    if (r != CUDA_SUCCESS) {
        const char *n_ = "?", *s_ = "?";
        p_cuGetErrorName(r, &n_);
        p_cuGetErrorString(r, &s_);
        printf("  managed memory: not available (%s: %s)\n", n_, s_);
        return;
    }
    pid = fork();
    if (pid == 0) {
        volatile float *p = (volatile float *)(uintptr_t)m;
        p[0] = 41.0f;
        p[1] = 1.0f;
        _exit((p[0] == 41.0f && p[1] == 1.0f) ? 0 : 3);
    }
    if (pid < 0 || waitpid(pid, &status, 0) != pid) {
        printf("  managed memory: allocated, but the CPU-access check could not run\n");
    } else if (WIFSIGNALED(status)) {
        printf("  managed memory: allocated, but CPU access faulted (signal %d)\n",
               WTERMSIG(status));
    } else if (WEXITSTATUS(status) != 0) {
        printf("  managed memory: CPU access returned wrong data\n");
    } else {
        printf("  managed memory: CPU access OK\n");
    }
    p_cuMemFree(m);
}

int main(int argc, char **argv)
{
    void *h;
    char *ptx, bus[32] = "?", jit_log[4096] = "";
    size_t ptx_len = 0, threads = 1u << 22;
    unsigned int iters = 500000u;
    int count = 0, rc = 0, i, driver_version = 0, hold = 0, managed = 0;
    struct { CUdevice dev; CUdeviceptr out; int keep; } held[16] = {{0}};

    for (i = 2; i < argc; i++) {
        if (!strcmp(argv[i], "--hold") && i + 1 < argc)
            hold = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--managed"))
            managed = 1;
        else if (!strcmp(argv[i], "--spin") && i + 2 < argc) {
            threads = (size_t)strtoul(argv[++i], NULL, 10);
            iters = (unsigned int)strtoul(argv[++i], NULL, 10);
        } else {
            fprintf(stderr, "unknown or incomplete option: %s\n", argv[i]);
            return 2;
        }
    }
    if (argc < 2) {
        fprintf(stderr, "usage: %s K80_KERNELS.ptx [--hold SECONDS] [--spin N ITERS] [--managed]\n",
                argv[0]);
        return 2;
    }
    ptx = read_file(argv[1], &ptx_len);
    if (!ptx) {
        fprintf(stderr, "cannot read %s\n", argv[1]);
        return 2;
    }

    h = dlopen("libcuda.so.1", RTLD_NOW);
    if (!h) {
        fprintf(stderr, "cannot load libcuda.so.1: %s\n", dlerror());
        return 2;
    }
#define DRV(name, params)                                                   \
    p_##name = (CUresult (*) params)dlsym(h, #name);                        \
    if (!p_##name) {                                                        \
        fprintf(stderr, "libcuda.so.1 has no %s\n", #name);                 \
        return 2;                                                           \
    }
    DRV(cuInit, (unsigned int))
    DRV(cuDriverGetVersion, (int *))
    DRV(cuDeviceGetCount, (int *))
    DRV(cuDeviceGet, (CUdevice *, int))
    DRV(cuDeviceGetName, (char *, int, CUdevice))
    DRV(cuDeviceTotalMem, (size_t *, CUdevice))
    DRV(cuDeviceComputeCapability, (int *, int *, CUdevice))
    DRV(cuDeviceGetPCIBusId, (char *, int, CUdevice))
    DRV(cuDevicePrimaryCtxRetain, (CUcontext *, CUdevice))
    DRV(cuDevicePrimaryCtxRelease, (CUdevice))
    DRV(cuCtxSetCurrent, (CUcontext))
    DRV(cuModuleLoadData, (CUmodule *, const void *))
    DRV(cuModuleGetFunction, (CUfunction *, CUmodule, const char *))
    DRV(cuMemAlloc, (CUdeviceptr *, size_t))
    DRV(cuMemFree, (CUdeviceptr))
    DRV(cuMemsetD32, (CUdeviceptr, unsigned int, size_t))
    DRV(cuMemcpyDtoH, (void *, CUdeviceptr, size_t))
    DRV(cuLaunchKernel, (CUfunction, unsigned, unsigned, unsigned, unsigned, unsigned, unsigned,
                         unsigned, CUstream, void **, void **))
    DRV(cuCtxSynchronize, (void))
    DRV(cuGetErrorName, (CUresult, const char **))
    DRV(cuGetErrorString, (CUresult, const char **))
    DRV(cuMemAllocManaged, (CUdeviceptr *, size_t, unsigned))
#undef DRV
    /* Functions that take a size have a _v2 entry point using 64-bit sizes. The
       un-suffixed names are the legacy 32-bit-size variants (they cap reported memory
       at 4 GiB), so re-resolve those. */
    p_cuDeviceTotalMem = (CUresult (*)(size_t *, CUdevice))dlsym(h, "cuDeviceTotalMem_v2");
    p_cuMemAlloc = (CUresult (*)(CUdeviceptr *, size_t))dlsym(h, "cuMemAlloc_v2");
    p_cuMemFree = (CUresult (*)(CUdeviceptr))dlsym(h, "cuMemFree_v2");
    p_cuMemsetD32 = (CUresult (*)(CUdeviceptr, unsigned int, size_t))dlsym(h, "cuMemsetD32_v2");
    p_cuMemcpyDtoH = (CUresult (*)(void *, CUdeviceptr, size_t))dlsym(h, "cuMemcpyDtoH_v2");
    p_cuModuleLoadDataEx = (CUresult (*)(CUmodule *, const void *, unsigned int,
                                          CUjit_option *, void **))dlsym(h, "cuModuleLoadDataEx");
    if (!p_cuDeviceTotalMem || !p_cuMemAlloc || !p_cuMemFree || !p_cuMemsetD32 ||
        !p_cuMemcpyDtoH || !p_cuModuleLoadDataEx) {
        fprintf(stderr, "libcuda.so.1 lacks a required _v2 entry point\n");
        return 2;
    }

    if (p_cuInit(0) != CUDA_SUCCESS || p_cuDeviceGetCount(&count) != CUDA_SUCCESS || count == 0) {
        fprintf(stderr, "no usable CUDA device (is the NVIDIA driver loaded?)\n");
        return 2;
    }
    p_cuDriverGetVersion(&driver_version);
    printf("CUDA driver API version %d.%d; %d device(s) usable\n", driver_version / 1000,
           driver_version % 1000 / 10, count);
    if (count > 16)
        count = 16;

    for (i = 0; i < count; i++) {
        CUdevice dev;
        CUmodule mod;
        CUfunction add, spin;
        CUcontext ctx;
        char name[256];
        size_t mem = 0;
        int major = 0, minor = 0, dev_rc = 0;
        CUresult load_rc = CUDA_SUCCESS;
        double secs = 0.0, gflops = 0.0;

        if (p_cuDeviceGet(&dev, i) != CUDA_SUCCESS) {
            printf("device %d: FAIL: cannot open\n", i);
            rc = 1;
            continue;
        }
        p_cuDeviceGetName(name, sizeof(name), dev);
        p_cuDeviceTotalMem(&mem, dev);
        p_cuDeviceComputeCapability(&major, &minor, dev);
        p_cuDeviceGetPCIBusId(bus, sizeof(bus), dev);
        printf("device %d: %s (sm_%d%d, %zu MiB, PCI %s)\n", i, name, major, minor, mem >> 20, bus);

        dev_rc = 1;
        if (p_cuDevicePrimaryCtxRetain(&ctx, dev) != CUDA_SUCCESS) {
            printf("  FAIL: cannot create a context\n");
            rc = 1;
            continue;
        }
        p_cuCtxSetCurrent(ctx);
        load_rc = p_cuModuleLoadData(&mod, ptx);
        if (load_rc == CUDA_SUCCESS)
            load_rc = p_cuModuleGetFunction(&add, mod, "k80_add");
        if (load_rc == CUDA_SUCCESS)
            load_rc = p_cuModuleGetFunction(&spin, mod, "k80_spin");
        if (load_rc == CUDA_SUCCESS) {
            dev_rc = test_add(add, 1u << 20);
            if (dev_rc == 0)
                dev_rc = test_spin(spin, threads, iters, &held[i].out, &secs, &gflops);
        } else {
            const char *n_ = "?", *s_ = "?";
            p_cuGetErrorName(load_rc, &n_);
            p_cuGetErrorString(load_rc, &s_);
            printf("  FAIL: cannot load the PTX module -> %s (%s)\n", n_, s_);
            {
                /* Ask the JIT for its own message. Options 5 and 6 are the error-log
                   buffer and its size; the size is passed as a value, not a pointer. */
                CUjit_option opt[2] = { 5, 6 };
                void *val[2] = { jit_log, (void *)(uintptr_t)sizeof(jit_log) };
                CUmodule junk = NULL;
                jit_log[0] = 0;
                p_cuModuleLoadDataEx(&junk, ptx, 2, opt, val);
                if (jit_log[0])
                    printf("  JIT error log: %s", jit_log);
            }
        }
        if (dev_rc == 0 && managed)
            probe_managed();
        rc |= dev_rc;
        if (hold > 0 && dev_rc == 0) {
            held[i].dev = dev;
            held[i].keep = 1;
        } else {
            if (held[i].out)
                p_cuMemFree(held[i].out);
            p_cuDevicePrimaryCtxRelease(dev);
        }
        fflush(stdout);
    }

    if (hold > 0) {
        printf("holding contexts and memory for %d s so nvidia-smi can list this process...\n",
               hold);
        fflush(stdout);
        sleep((unsigned)hold);
        for (i = 0; i < count; i++) {
            if (!held[i].keep)
                continue;
            p_cuMemFree(held[i].out);
            p_cuDevicePrimaryCtxRelease(held[i].dev);
        }
    }
    puts(rc == 0 ? "RESULT: PASS (the kernel test passed on every device)"
                 : "RESULT: FAIL (see above)");
    return rc;
}
