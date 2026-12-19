#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <nvEncodeAPI.h>
#include <stdexcept>
#include <string>
#include <memory>

using Microsoft::WRL::ComPtr;
#include "window.hpp"
static void check(long status, const char* call) {
    if (status != 0) throw std::runtime_error(std::string(call) + ": " + std::to_string(status));
}
#define CHECK(expr) check((expr), #expr)
#include "../../tools/encoder.hpp"
#include "changed.hpp"
#include "motion.hpp"

struct Stream {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<ID3D11Texture2D> source, texture;
    ComPtr<ID3D11ShaderResourceView> sourceView;
    ComPtr<ID3D11RenderTargetView> targetView;
    ComPtr<ID3D11VertexShader> vs;
    ComPtr<ID3D11PixelShader> ps;
    ComPtr<ID3D11SamplerState> sampler;
    UINT width, height;
    Encoder encoder;
    // The encoder thread outlives every peer. Keep WinRT and its factories valid across reattach.
    std::unique_ptr<WindowFrames::Apartment> apartment;
    std::unique_ptr<WindowFrames> window;
    std::unique_ptr<ImageChange> changes;
    std::unique_ptr<Motion> motion;
    double captureTime=0;
    float delay=0;
    bool resampling=false;

    void sample() {
        motion->ingest(context.Get(),captureTime,[&](ID3D11Texture2D* image) {
            window->copy(context.Get(),image);
        });
    }

    Stream(UINT sw, UINT sh, UINT w, UINT h, int angle, UINT fps, UINT bitrate, int codec)
        : width(sw), height(sh) {
        if (!sw || !sh || sw>4096 || sh>4096 || !w || !h || w>4096 || h>4096 ||
            (w|h)%2 || angle<0 || angle>3 || !fps || fps>240 || bitrate>200000000 || codec<0 || codec>2)
            throw std::invalid_argument("Invalid encoder parameters");
        CHECK(D3D11CreateDevice(nullptr,D3D_DRIVER_TYPE_HARDWARE,nullptr,D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            nullptr,0,D3D11_SDK_VERSION,&device,nullptr,&context));
        D3D11_TEXTURE2D_DESC t{};
        t.Width=sw; t.Height=sh;
        t.MipLevels=t.ArraySize=t.SampleDesc.Count=1;
        t.Format=DXGI_FORMAT_R8G8B8A8_UNORM;
        t.BindFlags=D3D11_BIND_SHADER_RESOURCE;
        CHECK(device->CreateTexture2D(&t,nullptr,&source));
        CHECK(device->CreateShaderResourceView(source.Get(),nullptr,&sourceView));
        t.Width=w; t.Height=h;
        t.Format=DXGI_FORMAT_B8G8R8A8_UNORM;
        t.BindFlags |= D3D11_BIND_RENDER_TARGET;
        CHECK(device->CreateTexture2D(&t,nullptr,&texture));
        CHECK(device->CreateRenderTargetView(texture.Get(),nullptr,&targetView));
        const char* shader=R"(
            Texture2D img : register(t0);
            SamplerState smp : register(s0);
            struct Coord { float4 pos:SV_POSITION; float2 uv:TEXCOORD; };
            Coord vert(uint i:SV_VertexID) {
                Coord c;
                float2 st=float2((i<<1)&2,i&2);
                c.pos=float4(st*float2(2,-2)+float2(-1,1),0,1);
                c.uv=ANGLE==1?float2(1-st.y,st.x):ANGLE==2?1-st:ANGLE==3?float2(st.y,1-st.x):st;
                return c;
            }
            float4 pixel(Coord c):SV_Target { return img.Sample(smp,c.uv); })";
        std::string turn=std::to_string(angle);
        D3D_SHADER_MACRO defs[]={{"ANGLE",turn.c_str()},{nullptr,nullptr}};
        ComPtr<ID3DBlob> v,p;
        CHECK(D3DCompile(shader,strlen(shader),nullptr,defs,nullptr,"vert","vs_5_0",0,0,&v,nullptr));
        CHECK(D3DCompile(shader,strlen(shader),nullptr,defs,nullptr,"pixel","ps_5_0",0,0,&p,nullptr));
        CHECK(device->CreateVertexShader(v->GetBufferPointer(),v->GetBufferSize(),nullptr,&vs));
        CHECK(device->CreatePixelShader(p->GetBufferPointer(),p->GetBufferSize(),nullptr,&ps));
        D3D11_SAMPLER_DESC ss{};
        ss.Filter=D3D11_FILTER_MIN_MAG_MIP_LINEAR;
        ss.AddressU=ss.AddressV=ss.AddressW=D3D11_TEXTURE_ADDRESS_CLAMP;
        ss.ComparisonFunc=D3D11_COMPARISON_NEVER;
        CHECK(device->CreateSamplerState(&ss,&sampler));
        D3D11_VIEWPORT viewport{0,0,float(w),float(h),0,1};
        context->RSSetViewports(1,&viewport);
        context->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        context->VSSetShader(vs.Get(),nullptr,0);
        context->PSSetShader(ps.Get(),nullptr,0);
        context->PSSetSamplers(0,1,sampler.GetAddressOf());
        context->PSSetShaderResources(0,1,sourceView.GetAddressOf());
        GUID codecs[]={NV_ENC_CODEC_H264_GUID,NV_ENC_CODEC_HEVC_GUID,NV_ENC_CODEC_AV1_GUID};
        encoder.open(*this,codecs[codec],w,h,bitrate,fps,true);
    }
};

static thread_local std::string error;
#define EXPORT extern "C" __declspec(dllexport)
EXPORT const char* last_error() { return error.c_str(); }
EXPORT Stream* create_stream(UINT sw,UINT sh,UINT w,UINT h,int angle,UINT fps,UINT rate,int codec) {
    try { return new Stream(sw,sh,w,h,angle,fps,rate,codec); }
    catch (const std::exception& e) { error=e.what(); return nullptr; }
}
EXPORT void destroy_stream(Stream* stream) { delete stream; }
EXPORT void detach_guest(Stream* stream) {
    if(stream) {
        stream->window.reset();
        stream->resampling=false;
        if(stream->motion) stream->motion->reset();
    }
}
EXPORT int prepare_motion(Stream* stream,UINT milliseconds) {
    try {
        if(!stream || milliseconds>8) throw std::invalid_argument("Invalid motion delay");
        stream->motion=std::make_unique<Motion>(stream->device.Get(),stream->texture.Get());
        stream->delay=float(milliseconds);
        return 0;
    } catch (const std::exception& e) { error=e.what(); return -1; }
}
EXPORT void motion_stats(Stream* stream,UINT* result) {
    if(stream && stream->motion && result) {
        const auto& data=stream->motion->stats;
        std::copy(data.begin(),data.end(),result);
    }
}
EXPORT int attach_guest(Stream* stream,DWORD pid) {
    try {
        if(!stream || !pid) throw std::runtime_error("Missing guest");
        if(!stream->apartment) stream->apartment=std::make_unique<WindowFrames::Apartment>();
        D3D11_TEXTURE2D_DESC desc{};
        stream->texture->GetDesc(&desc);
        if(desc.Width!=stream->width || desc.Height!=stream->height)
            throw std::runtime_error("Window capture needs native dimensions");
        stream->window=std::make_unique<WindowFrames>(stream->device.Get(),pid,desc.Width,desc.Height);
        return 0;
    } catch (const winrt::hresult_error& e) { error=winrt::to_string(e.message()); return -1; }
      catch (const std::exception& e) { error=e.what(); return -1; }
}
EXPORT int wait_guest(Stream* stream) {
    try {
        if(!stream || !stream->window) throw std::runtime_error("Missing guest capture");
        // Pacing may skip desktop refreshes. Preserve their timing for motion estimation.
        if(stream->resampling && stream->window->frame) stream->sample();
        int next=stream->window->next();
        if(next && stream->motion)
            stream->captureTime=stream->window->frame.SystemRelativeTime().count()/10000.0;
        return next;
    } catch (const winrt::hresult_error& e) { error=winrt::to_string(e.message()); return -1; }
      catch (const std::exception& e) { error=e.what(); return -1; }
}
EXPORT int encode_guest(Stream* stream,int frame,int flags,void* out,UINT cap) {
    try {
        if(!stream || !stream->window || !out || !cap) throw std::runtime_error("Invalid capture target");
        if(stream->motion && !(flags&2)) {
            if(flags&1) stream->motion->reset();
            stream->resampling=true;
            stream->sample();
            if(!stream->motion->render(stream->context.Get(),stream->texture.Get(),
                stream->targetView.Get(),stream->ps.Get(),stream->delay,(flags&8)!=0 && !(flags&1))) return 0;
        } else {
            stream->resampling=false;
            if(stream->motion) stream->motion->reset();
            stream->window->copy(stream->context.Get(),stream->texture.Get());
        }
        if(flags&2) {
            if(!stream->changes)
                stream->changes=std::make_unique<ImageChange>(stream->device.Get(),stream->texture.Get());
            if(!stream->changes->accept(stream->context.Get(),stream->texture.Get(),(flags&5)!=0)) return 0;
        } else if(stream->changes) stream->changes->valid=false;
        return (int)stream->encoder.encode(frame,out,cap,(flags&1)!=0);
    } catch (const winrt::hresult_error& e) { error=winrt::to_string(e.message()); return -1; }
      catch (const std::exception& e) { error=e.what(); return -1; }
}
EXPORT int change_rate(Stream* stream, UINT rate) {
    try {
        if (!stream) throw std::invalid_argument("Encoder closed");
        stream->encoder.bitrate(rate);
        return 0;
    } catch (const std::exception& e) { error=e.what(); return -1; }
}
EXPORT int encode_frame(Stream* stream,const void* rgba,UINT size,int frame,int force,void* out,UINT cap) {
    try {
        if (!stream || !rgba || size!=stream->width*stream->height*4 || !out || !cap)
            throw std::invalid_argument("Invalid frame storage");
        stream->context->UpdateSubresource(stream->source.Get(),0,nullptr,rgba,stream->width*4,0);
        stream->context->OMSetRenderTargets(1,stream->targetView.GetAddressOf(),nullptr);
        stream->context->Draw(3,0);
        stream->context->OMSetRenderTargets(0,nullptr,nullptr);
        if(stream->changes) stream->changes->valid=false;
        return (int)stream->encoder.encode(frame,out,cap,force!=0);
    } catch (const std::exception& e) { error=e.what(); return -1; }
}
