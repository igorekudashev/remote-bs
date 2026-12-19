// Diagnostic build only. A single green component from the known TouchScope marker.
#include "stream.cpp"

// Exercise the exact same comparison as window capture with known BGRA data.
EXPORT int probe_change(Stream* stream,const void* image,UINT bytes,int force) {
    try {
        D3D11_TEXTURE2D_DESC desc{};
        stream->texture->GetDesc(&desc);
        if(!image || bytes!=desc.Width*desc.Height*4) throw std::invalid_argument("Invalid test texture");
        if(!stream->changes)
            stream->changes=std::make_unique<ImageChange>(stream->device.Get(),stream->texture.Get());
        stream->context->UpdateSubresource(stream->texture.Get(),0,nullptr,image,desc.Width*4,0);
        return stream->changes->accept(stream->context.Get(),stream->texture.Get(),force!=0);
    } catch (const std::exception& e) { error=e.what(); return -1; }
}

EXPORT int marker_green(Stream* stream) {
    try {
        if(!stream || !stream->window) throw std::runtime_error("No test window");
        D3D11_TEXTURE2D_DESC desc{};
        desc.MipLevels=desc.ArraySize=desc.SampleDesc.Count=desc.Width=desc.Height=1;
        desc.Format=DXGI_FORMAT_B8G8R8A8_UNORM;
        desc.Usage=D3D11_USAGE_STAGING;
        desc.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
        ComPtr<ID3D11Texture2D> staging;
        CHECK(stream->device->CreateTexture2D(&desc,nullptr,&staging));
        UINT left=stream->width*4/100, top=stream->height*915/1000;
        D3D11_BOX src{left,top,0,left+1,top+1,1};
        stream->context->CopySubresourceRegion(staging.Get(),0,0,0,0,stream->texture.Get(),0,&src);
        D3D11_MAPPED_SUBRESOURCE mapped{};
        CHECK(stream->context->Map(staging.Get(),0,D3D11_MAP_READ,0,&mapped));
        int green=static_cast<const unsigned char*>(mapped.pData)[1];
        stream->context->Unmap(staging.Get(),0);
        return green;
    } catch (const std::exception& e) { error=e.what(); return -1; }
}
