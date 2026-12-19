#pragma once

// Keep both images on the GPU. At most one flag, never a texture, is mapped.
struct ImageChange {
    UINT width,height;
    ComPtr<ID3D11Texture2D> history;
    ComPtr<ID3D11ShaderResourceView> current,previous;
    ComPtr<ID3D11Buffer> result,readback;
    ComPtr<ID3D11UnorderedAccessView> flag;
    ComPtr<ID3D11ComputeShader> compare;
    bool valid=false;

    ImageChange(ID3D11Device* device, ID3D11Texture2D* image) {
        D3D11_TEXTURE2D_DESC desc{};
        image->GetDesc(&desc);
        width=desc.Width;
        height=desc.Height;
        desc.BindFlags=D3D11_BIND_SHADER_RESOURCE;
        CHECK(device->CreateTexture2D(&desc,nullptr,&history));
        CHECK(device->CreateShaderResourceView(history.Get(),nullptr,&previous));
        CHECK(device->CreateShaderResourceView(image,nullptr,&current));
        D3D11_BUFFER_DESC b{};
        b.ByteWidth=sizeof(UINT);
        b.BindFlags=D3D11_BIND_UNORDERED_ACCESS;
        CHECK(device->CreateBuffer(&b,nullptr,&result));
        D3D11_UNORDERED_ACCESS_VIEW_DESC view{};
        view.Format=DXGI_FORMAT_R32_UINT;
        view.ViewDimension=D3D11_UAV_DIMENSION_BUFFER;
        view.Buffer.NumElements=1;
        CHECK(device->CreateUnorderedAccessView(result.Get(),&view,&flag));
        b.BindFlags=0;
        b.Usage=D3D11_USAGE_STAGING;
        b.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
        CHECK(device->CreateBuffer(&b,nullptr,&readback));
        const char* kernel=R"(
            Texture2D<float4> a : register(t0);
            Texture2D<float4> b : register(t1);
            RWBuffer<uint> changed : register(u0);
            groupshared uint local;
            [numthreads(16,16,1)]
            void main(uint3 pos:SV_DispatchThreadID, uint i:SV_GroupIndex) {
                if(i==0) local=0;
                GroupMemoryBarrierWithGroupSync();
                // Out-of-bounds Texture2D.Load returns zero for both images.
                if(any(a.Load(int3(pos.xy,0)).rgb!=b.Load(int3(pos.xy,0)).rgb))
                    InterlockedOr(local,1);
                GroupMemoryBarrierWithGroupSync();
                if(i==0 && local) InterlockedOr(changed[0],1);
            })";
        ComPtr<ID3DBlob> code;
        CHECK(D3DCompile(kernel,strlen(kernel),nullptr,nullptr,nullptr,"main","cs_5_0",0,0,&code,nullptr));
        CHECK(device->CreateComputeShader(code->GetBufferPointer(),code->GetBufferSize(),nullptr,&compare));
    }

    bool different(ID3D11DeviceContext* ctx) {
        const UINT zeros[4]{};
        ctx->ClearUnorderedAccessViewUint(flag.Get(),zeros);
        ID3D11ShaderResourceView* images[]={current.Get(),previous.Get()};
        ctx->CSSetShader(compare.Get(),nullptr,0);
        ctx->CSSetShaderResources(0,2,images);
        ctx->CSSetUnorderedAccessViews(0,1,flag.GetAddressOf(),nullptr);
        ctx->Dispatch((width+15)/16,(height+15)/16,1);
        ID3D11ShaderResourceView* empty[2]{};
        ID3D11UnorderedAccessView* none=nullptr;
        ctx->CSSetShaderResources(0,2,empty);
        ctx->CSSetUnorderedAccessViews(0,1,&none,nullptr);
        ctx->CopyResource(readback.Get(),result.Get());
        D3D11_MAPPED_SUBRESOURCE mapped{};
        CHECK(ctx->Map(readback.Get(),0,D3D11_MAP_READ,0,&mapped));
        const bool changed=*static_cast<const UINT*>(mapped.pData)!=0;
        ctx->Unmap(readback.Get(),0);
        return changed;
    }

    bool accept(ID3D11DeviceContext* ctx,ID3D11Texture2D* texture,bool force) {
        if(valid && !force && !different(ctx)) return false;
        ctx->CopyResource(history.Get(),texture);
        valid=true;
        return true;
    }
};
