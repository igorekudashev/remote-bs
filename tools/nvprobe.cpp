// Standalone Windows measurement. No screen capture, network or file I/O in the timed path.
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <nvEncodeAPI.h>
#include <algorithm>
#include <chrono>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
using Clock = std::chrono::steady_clock;
static void check(long status, const char* call) {
    if (status != 0) throw std::runtime_error(std::string(call) + ": " + std::to_string(status));
}
#define CHECK(expr) check((expr), #expr)

// Generate a repeatable moving test pattern on the GPU. Never upload or map raw pixels.
struct Pattern {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<ID3D11Texture2D> texture;
    ComPtr<ID3D11RenderTargetView> view;
    ComPtr<ID3D11VertexShader> vs;
    ComPtr<ID3D11PixelShader> ps;
    ComPtr<ID3D11Buffer> params;
    Pattern(UINT w, UINT h) {
        CHECK(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION,
            &device, nullptr, &context));
        ComPtr<IDXGIDevice> dxgi;
        ComPtr<IDXGIAdapter> adapter;
        DXGI_ADAPTER_DESC desc{};
        CHECK(device.As(&dxgi));
        CHECK(dxgi->GetAdapter(&adapter));
        CHECK(adapter->GetDesc(&desc));
        std::wcerr << L"D3D11: " << desc.Description << L"\n";
        D3D11_TEXTURE2D_DESC t{};
        t.Width = w; t.Height = h; t.MipLevels = t.ArraySize = t.SampleDesc.Count = 1;
        t.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        t.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
        CHECK(device->CreateTexture2D(&t, nullptr, &texture));
        CHECK(device->CreateRenderTargetView(texture.Get(), nullptr, &view));
        D3D11_BUFFER_DESC b{};
        b.ByteWidth = 16; b.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        CHECK(device->CreateBuffer(&b, nullptr, &params));
        const char* shader = R"(
            cbuffer Input : register(b0) { float tick; };
            float4 vert(uint id : SV_VertexID) : SV_Position {
                return float4(id == 2 ? 3 : -1, id == 1 ? 3 : -1, 0, 1);
            }
            float4 pixel(float4 p : SV_Position) : SV_Target {
                float2 q = p.xy + tick * float2(3.0, 1.0);
                float3 gradient = 0.5 + 0.37 * sin(float3(q * .017, length(q)*.08));
                float grid = fmod(floor(q.x/24) + floor(q.y/32), 2);
                return float4(gradient + .13 * grid, 1);
            })";
        ComPtr<ID3DBlob> v, p;
        CHECK(D3DCompile(shader, strlen(shader), nullptr, nullptr, nullptr,
                         "vert", "vs_5_0", 0, 0, &v, nullptr));
        CHECK(D3DCompile(shader, strlen(shader), nullptr, nullptr, nullptr,
                         "pixel", "ps_5_0", 0, 0, &p, nullptr));
        CHECK(device->CreateVertexShader(v->GetBufferPointer(), v->GetBufferSize(), nullptr, &vs));
        CHECK(device->CreatePixelShader(p->GetBufferPointer(), p->GetBufferSize(), nullptr, &ps));
        D3D11_VIEWPORT viewport{0, 0, float(w), float(h), 0, 1};
        context->RSSetViewports(1, &viewport);
        context->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        context->OMSetRenderTargets(1, view.GetAddressOf(), nullptr);
        context->VSSetShader(vs.Get(), nullptr, 0);
        context->PSSetShader(ps.Get(), nullptr, 0);
        context->PSSetConstantBuffers(0, 1, params.GetAddressOf());
    }
    void draw(int i) {
        float frame[4]{float(i)};
        context->UpdateSubresource(params.Get(), 0, nullptr, frame, 0, 0);
        context->Draw(3, 0);
    }
};

#include "encoder.hpp"

int main(int argc, char** argv) try {
    if (argc != 6) throw std::runtime_error("nvprobe h264|hevc|av1 width height Mbps frames");
    const std::string name = argv[1];
    GUID codec = name == "h264" ? NV_ENC_CODEC_H264_GUID : name == "hevc" ? NV_ENC_CODEC_HEVC_GUID :
                 name == "av1" ? NV_ENC_CODEC_AV1_GUID : throw std::runtime_error("Unknown codec");
    UINT w = std::stoul(argv[2]), h = std::stoul(argv[3]), mbps = std::stoul(argv[4]);
    int count = std::stoi(argv[5]);
    if (count < 1 || count > 100000 || !mbps || mbps > 500) throw std::runtime_error("Bad parameters");
    Pattern gpu(w, h);
    Encoder encoder;
    encoder.open(gpu, codec, w, h, mbps * 1000000);
    struct Sample { double ms; UINT bytes; };
    std::vector<Sample> samples;
    samples.reserve(count);
    constexpr int warmup = 120;
    for (int i = 0; i < warmup + count; ++i) {
        auto start = Clock::now();
        gpu.draw(i);
        auto bytes = encoder.encode(i);
        double ms = std::chrono::duration<double, std::milli>(Clock::now() - start).count();
        if (i >= warmup) samples.push_back({ms, bytes});
    }
    std::cout << "ms,bytes\n";
    for (const auto& s : samples) std::cout << s.ms << ',' << s.bytes << '\n';
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
