// Replay the device OMC argument order in the native CANN 9.2 simulator.
#include <runtime/rt.h>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#define CHECK(call) do { auto rc = (call); if (rc) { std::cerr << #call << " failed " << rc << "\n"; return 2; } } while (0)

static std::vector<char> ReadFile(const std::string &path)
{
    std::ifstream input(path, std::ios::binary | std::ios::ate);
    if (!input || input.tellg() <= 0) throw std::runtime_error("Missing argument " + path);
    std::vector<char> bytes(static_cast<size_t>(input.tellg()));
    input.seekg(0);
    if (!input.read(bytes.data(), bytes.size())) throw std::runtime_error("Truncated argument " + path);
    return bytes;
}

int main(int argc, char **argv)
{
    if (argc < 6) return 1;
    auto kernel = ReadFile("kernel.o");
    rtDevBinary_t binary{RT_DEV_BINARY_MAGIC_ELF, 0, kernel.data(), kernel.size()};
    void *module = nullptr;
    rtStream_t stream = nullptr;
    CHECK(rtSetDevice(0));
    CHECK(rtStreamCreate(&stream, 0));
    CHECK(rtDevBinaryRegister(&binary, &module));
    CHECK(rtFunctionRegister(module, argv[1], argv[1], argv[1], 0));
    std::vector<void *> buffers;
    for (int i = 3; i < argc; ++i) {
        auto bytes = ReadFile(argv[i]);
        void *ptr = nullptr;
        CHECK(rtMalloc(&ptr, bytes.size(), RT_MEMORY_HBM, 0));
        CHECK(rtMemcpy(ptr, bytes.size(), bytes.data(), bytes.size(), RT_MEMCPY_HOST_TO_DEVICE));
        buffers.push_back(ptr);
    }
    CHECK(rtKernelLaunch(argv[1], std::stoul(argv[2]), buffers.data(), buffers.size() * sizeof(void *), nullptr, stream));
    CHECK(rtStreamSynchronize(stream));
    for (auto ptr : buffers) CHECK(rtFree(ptr));
    CHECK(rtDevBinaryUnRegister(module));
    CHECK(rtStreamDestroy(stream));
    CHECK(rtDeviceReset(0));
    return 0;
}
