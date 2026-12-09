// k80_cuda_test.cu - minimal functional test for Tesla K80 (Kepler, sm_37) under NVIDIA driver 470.
//
// Build where a CUDA 11.x toolkit is available (CUDA 12 cannot target sm_37):
//   nvcc -arch=sm_37 -o k80_cuda_test k80_cuda_test.cu
// Run: ./k80_cuda_test
//
// For each CUDA device it reports the device name, runs a small kernel and
// checks the result, then separately probes CUDA managed (unified) memory.
// Exit code 0 = every device passed the kernel test (managed memory is
// informational and does not affect the exit code).

#include <cstdio>
#include <cuda_runtime.h>

#define CK(expr)                                                        \
    do {                                                                \
        cudaError_t e_ = (expr);                                        \
        if (e_ != cudaSuccess) {                                        \
            printf("  FAIL: %s -> %s\n", #expr, cudaGetErrorString(e_)); \
            return 1;                                                   \
        }                                                               \
    } while (0)

__global__ void fill(float *x, float value, int n)
{
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n)
        x[i] = value;
}

__global__ void add(const float *a, const float *b, float *c, int n)
{
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n)
        c[i] = a[i] + b[i];
}

static int run_kernel_test()
{
    const int N = 1 << 20;
    float *a, *b, *c, host[2];
    dim3 grid((N + 255) / 256), block(256);

    CK(cudaMalloc(&a, N * sizeof(float)));
    CK(cudaMalloc(&b, N * sizeof(float)));
    CK(cudaMalloc(&c, N * sizeof(float)));

    fill<<<grid, block>>>(a, 40.0f, N);
    fill<<<grid, block>>>(b, 2.0f, N);
    add<<<grid, block>>>(a, b, c, N);
    CK(cudaGetLastError());
    CK(cudaDeviceSynchronize());

    CK(cudaMemcpy(&host[0], c, sizeof(host[0]), cudaMemcpyDeviceToHost));
    CK(cudaMemcpy(&host[1], c + N - 1, sizeof(host[1]), cudaMemcpyDeviceToHost));
    cudaFree(a);
    cudaFree(b);
    cudaFree(c);

    if (host[0] != 42.0f || host[1] != 42.0f) {
        printf("  FAIL: kernel result wrong (first %g, last %g, expected 42)\n", host[0], host[1]);
        return 1;
    }
    printf("  kernel: OK (1M elements, 40 + 2 = %g)\n", host[0]);
    return 0;
}

static void run_managed_test()
{
    float *m = NULL;
    cudaError_t e = cudaMallocManaged(&m, sizeof(float) * 2);
    if (e != cudaSuccess) {
        printf("  managed memory: NOT available (%s)\n", cudaGetErrorString(e));
        return;
    }
    m[0] = 41.0f;
    m[1] = 1.0f;                       /* written on the CPU */
    e = cudaDeviceSynchronize();
    if (e == cudaSuccess)
        printf("  managed memory: available (CPU wrote %.0f + %.0f)\n", m[0], m[1]);
    else
        printf("  managed memory: allocation OK, CPU access failed (%s)\n", cudaGetErrorString(e));
    cudaFree(m);
}

int main()
{
    int count = 0, rc = 0;
    cudaError_t e = cudaGetDeviceCount(&count);
    if (e != cudaSuccess || count == 0) {
        printf("no CUDA devices: %s\n", cudaGetErrorString(e != cudaSuccess ? e : cudaGetLastError()));
        return 2;
    }
    printf("CUDA runtime reports %d device(s)\n", count);

    for (int d = 0; d < count; ++d) {
        cudaDeviceProp p;
        if (cudaGetDeviceProperties(&p, d) != cudaSuccess) {
            printf("device %d: FAIL: cannot read properties\n", d);
            rc = 1;
            continue;
        }
        printf("device %d: %s (sm_%d%d, %zu MiB)\n", d, p.name, p.major, p.minor,
               (size_t)(p.totalGlobalMem >> 20));
        cudaSetDevice(d);
        rc |= run_kernel_test();
        run_managed_test();
    }
    puts(rc == 0 ? "RESULT: PASS (all devices ran the kernel correctly)"
                 : "RESULT: FAIL (see above)");
    return rc;
}
