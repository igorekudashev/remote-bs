#pragma once
#include <array>
#include "motion_shader.hpp"

// Resample already captured frames. This never waits for a future game frame.
// WGC typically supplies 2-3 samples per encode tick on a fast desktop.
struct Motion {
    using Texture=ComPtr<ID3D11Texture2D>;
    using View=ComPtr<ID3D11ShaderResourceView>;
    using Compute=ComPtr<ID3D11ComputeShader>;
    struct Sample {
        Texture pixels;
        View view;
        double time=0;
        bool changed=false;
    };
    // At 360 Hz, 12 samples cover the target offset plus a 21 ms game gap.
    static constexpr unsigned count=12;
    static constexpr unsigned outputBit=count;
    Sample samples[count];
    Texture grid,previousOutput;
    View gridView,outputView,previousView;
    ComPtr<ID3D11UnorderedAccessView> gridWrite,flagWrite;
    ComPtr<ID3D11Buffer> params,flags,readback;
    Compute detect,search;
    ComPtr<ID3D11PixelShader> warp;
    UINT width,height;
    int head=-1,used=0,pending=0;
    bool previous=false,hasDelta=false;
    double lastNative=0;
    unsigned motionTicks=0;
    float offsetMs=0;
    // New input samples, interpolation attempts, repeated input slots,
    // repeated output slots (one tick late), intended hold in microseconds.
    std::array<unsigned,5> stats{};

    Motion(ID3D11Device* dev,ID3D11Texture2D* target) {
        D3D11_TEXTURE2D_DESC t{};
        target->GetDesc(&t);
        width=t.Width;
        height=t.Height;
        t.BindFlags=D3D11_BIND_SHADER_RESOURCE;
        for(auto& s:samples) {
            CHECK(dev->CreateTexture2D(&t,nullptr,&s.pixels));
            CHECK(dev->CreateShaderResourceView(s.pixels.Get(),nullptr,&s.view));
        }
        CHECK(dev->CreateTexture2D(&t,nullptr,&previousOutput));
        CHECK(dev->CreateShaderResourceView(previousOutput.Get(),nullptr,&previousView));
        CHECK(dev->CreateShaderResourceView(target,nullptr,&outputView));
        t.Width=(width+7)/8;
        t.Height=(height+7)/8;
        t.Format=DXGI_FORMAT_R16G16B16A16_FLOAT;
        t.BindFlags|=D3D11_BIND_UNORDERED_ACCESS;
        CHECK(dev->CreateTexture2D(&t,nullptr,&grid));
        CHECK(dev->CreateShaderResourceView(grid.Get(),nullptr,&gridView));
        CHECK(dev->CreateUnorderedAccessView(grid.Get(),nullptr,&gridWrite));
        D3D11_BUFFER_DESC b{};
        b.ByteWidth=16;
        b.BindFlags=D3D11_BIND_CONSTANT_BUFFER;
        CHECK(dev->CreateBuffer(&b,nullptr,&params));
        b.ByteWidth=(count+1)*sizeof(UINT);
        b.BindFlags=D3D11_BIND_UNORDERED_ACCESS;
        CHECK(dev->CreateBuffer(&b,nullptr,&flags));
        D3D11_UNORDERED_ACCESS_VIEW_DESC u{};
        u.Format=DXGI_FORMAT_R32_UINT;
        u.ViewDimension=D3D11_UAV_DIMENSION_BUFFER;
        u.Buffer.NumElements=count+1;
        CHECK(dev->CreateUnorderedAccessView(flags.Get(),&u,&flagWrite));
        b.BindFlags=0;
        b.Usage=D3D11_USAGE_STAGING;
        b.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
        CHECK(dev->CreateBuffer(&b,nullptr,&readback));
        auto compile=[](const char* entry,const char* profile) {
            ComPtr<ID3DBlob> code,msg;
            HRESULT hr=D3DCompile(motionShader,strlen(motionShader),nullptr,nullptr,nullptr,
                entry,profile,D3DCOMPILE_OPTIMIZATION_LEVEL3,0,&code,&msg);
            if(FAILED(hr) && msg) throw std::runtime_error(static_cast<const char*>(msg->GetBufferPointer()));
            CHECK(hr);
            return code;
        };
        auto make=[&](const char* entry,Compute& shader) {
            auto code=compile(entry,"cs_5_0");
            CHECK(dev->CreateComputeShader(code->GetBufferPointer(),code->GetBufferSize(),nullptr,&shader));
        };
        make("detect",detect);
        make("search",search);
        auto code=compile("warp","ps_5_0");
        CHECK(dev->CreatePixelShader(code->GetBufferPointer(),code->GetBufferSize(),nullptr,&warp));
    }
    void reset() {
        head=-1;
        pending=used=0;
        previous=hasDelta=false;
        lastNative=0;
        motionTicks=0;
        offsetMs=0;
        stats={};
    }
    void set(ID3D11DeviceContext* ctx,float phase,UINT slot) {
        struct { float x,y,phase; UINT slot; } values{1.f/width,1.f/height,phase,slot};
        ctx->UpdateSubresource(params.Get(),0,nullptr,&values,0,0);
        ctx->CSSetConstantBuffers(0,1,params.GetAddressOf());
    }
    void dispatch(ID3D11DeviceContext* ctx,ID3D11ShaderResourceView* a,ID3D11ShaderResourceView* b,
                  ID3D11ComputeShader* cs,UINT offset,ID3D11UnorderedAccessView* output) {
        ID3D11ShaderResourceView* pair[]={a,b};
        ctx->CSSetShader(cs,nullptr,0);
        ctx->CSSetShaderResources(0,2,pair);
        ctx->CSSetUnorderedAccessViews(offset,1,&output,nullptr);
        ctx->Dispatch((width+63)/64,(height+63)/64,1);
        ID3D11ShaderResourceView* empty[2]{};
        ID3D11UnorderedAccessView* none=nullptr;
        ctx->CSSetShaderResources(0,2,empty);
        ctx->CSSetUnorderedAccessViews(offset,1,&none,nullptr);
    }
    void clear(ID3D11DeviceContext* ctx) {
        const UINT zeros[4]{};
        ctx->ClearUnorderedAccessViewUint(flagWrite.Get(),zeros);
    }
    template<class Copy>
    void ingest(ID3D11DeviceContext* ctx,double now,Copy copy) {
        if(pending>=int(count)-1 || (used && (now<=samples[head].time || now-samples[head].time>32))) reset();
        if(!used) clear(ctx);
        unsigned i=(head+1)%count;
        Sample& s=samples[i];
        s.time=now;
        s.changed=false;
        copy(s.pixels.Get());
        if(used) {
            set(ctx,0,i);
            dispatch(ctx,samples[head].view.Get(),s.view.Get(),detect.Get(),1,flagWrite.Get());
        }
        head=i;
        used=std::min(used+1,int(count));
        ++pending;
    }
    // At 120 Hz two changes can land just before one output tick and none
    // before the next. Take the oldest fresh, unused capture. The bound
    // is one output period plus a small WGC timestamp tolerance. Never wait
    // for a capture, return to an earlier image, or synthesize pixels here.
    bool nativeFrame(ID3D11DeviceContext* ctx,ID3D11Texture2D* target,bool retry) {
        const auto now=samples[head].time;
        bool unseen=false;
        const Sample* selected=nullptr;
        if(previous) for(int j=0;j<used;j++) {
            const auto& s=samples[(head+count-j)%count];
            if(s.time<=lastNative) break;
            if(!s.changed) continue;
            unseen=true;
            if(now-s.time>8.65) break;
            selected=&s;
        }
        // Only defer when desktop capture is faster than the stream. At
        // 120 Hz or slower a retry would consume the next delivery slot.
        if(!unseen && previous && retry && used>1 && now-samples[(head+count-1)%count].time<=4.2)
            return false;
        if(!selected) selected=&samples[head];
        lastNative=selected->time;
        stats[4]=UINT((now-selected->time)*1000);
        ctx->CopyResource(target,selected->pixels.Get());
        return true;
    }
    void trackOutput(ID3D11DeviceContext* ctx,ID3D11Texture2D* target) {
        if(previous) {
            set(ctx,0,outputBit);
            dispatch(ctx,previousView.Get(),outputView.Get(),detect.Get(),1,flagWrite.Get());
            hasDelta=true;
        }
        ctx->CopyResource(previousOutput.Get(),target);
        previous=true;
    }
    bool render(ID3D11DeviceContext* ctx,ID3D11Texture2D* target,ID3D11RenderTargetView* rtv,
                ID3D11PixelShader* regular,float delay,bool retry=false) {
        if(!pending) throw std::logic_error("No motion sample");
        ctx->CopyResource(readback.Get(),flags.Get());
        D3D11_MAPPED_SUBRESOURCE mapped{};
        CHECK(ctx->Map(readback.Get(),0,D3D11_MAP_READ,0,&mapped));
        auto bits=static_cast<const UINT*>(mapped.pData);
        stats={};
        for(int j=0;j<pending;j++) {
            unsigned i=(head+count-j)%count;
            samples[i].changed=bits[i]!=0;
            stats[0]+=bits[i]!=0;
        }
        stats[2]=previous && !stats[0];
        stats[3]=hasDelta && !bits[outputBit];
        ctx->Unmap(readback.Get(),0);
        // A retry preserves the comparison flags, including the previous
        // output's repeat bit, until an image is actually submitted.
        if(!delay && !nativeFrame(ctx,target,retry)) return false;
        clear(ctx);
        pending=0;
        if(delay==0) {
            trackOutput(ctx,target);
            return true;
        }
        // An uninterrupted source can already fill every output slot. Use the
        // latest capture directly. Ease the offset in/out to avoid a time jump.
        if(stats[2]) motionTicks=60;
        else if(motionTicks) --motionTicks;
        offsetMs=motionTicks ? std::min(delay,offsetMs+1.f) : std::max(0.f,offsetMs-1.f);
        delay=offsetMs;
        const auto now=samples[head].time;
        Sample *right=nullptr,*left=nullptr;
        for(int j=0;j<used;j++) {
            auto& s=samples[(head+count-j)%count];
            if(!s.changed) continue;
            if(s.time<=now-delay){ left=&s; break; }
            right=&s;
        }
        const double span=left && right ? right->time-left->time : 0;
        const float phase=span>0 ? float((now-delay-left->time)/span) : -1;
        if(phase>.025f && phase<.975f && span>=3 && span<=23) {
            set(ctx,phase,0);
            dispatch(ctx,left->view.Get(),right->view.Get(),search.Get(),0,gridWrite.Get());
            ID3D11ShaderResourceView* images[]={left->view.Get(),right->view.Get(),gridView.Get()};
            ctx->PSSetShaderResources(0,3,images);
            ctx->PSSetConstantBuffers(0,1,params.GetAddressOf());
            ctx->PSSetShader(warp.Get(),nullptr,0);
            ctx->OMSetRenderTargets(1,&rtv,nullptr);
            ctx->Draw(3,0);
            ctx->OMSetRenderTargets(0,nullptr,nullptr);
            ID3D11ShaderResourceView* nulls[3]{};
            ctx->PSSetShaderResources(0,3,nulls);
            ctx->PSSetShader(regular,nullptr,0);
            stats[1]=1;
            stats[4]=UINT(delay*1000);
        } else {
            // Never extrapolate during a stall. Keep an exact endpoint at the
            // start of an interval, including perfectly synchronized 120/120.
            auto& closest=span>0 && span<=23 && phase<=.025f ? *left:samples[head];
            ctx->CopyResource(target,closest.pixels.Get());
            if(&closest!=&samples[head]) stats[4]=UINT((now-closest.time)*1000);
        }
        trackOutput(ctx,target);
        return true;
    }
};
