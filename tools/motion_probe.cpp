// Hardware smoke test for the production D3D11 path. Only synthetic pixels.
#include "../stream/native/stream.cpp"
#include <vector>
#include <iostream>

constexpr int W=1496,H=672;
using Image=std::vector<unsigned>;
Image pattern(int offset,int vertical) {
    Image data(W*H);
    for(int y=0;y<H;y++) for(int x=0;x<W;x++) {
        unsigned a=(x+64-offset)/9,b=(y+64-vertical)/11;
        unsigned r=a*2654435761u+b*2246822519u;
        r=(r^(r>>15))*2246822519u;
        // Stationary HUD at the top and a translating textured plane.
        data[y*W+x]=0xff000000u|((y<70?unsigned(x*31847+y*7):r)&0xffffff);
    }
    return data;
}

double mae(const Image& a,const Image& b) {
    double sum=0;
    for(int y=88;y<H-24;y++) for(int x=24;x<W-24;x++) {
        int p=y*W+x;
        for(int i=0;i<24;i+=8)
            sum+=abs(int((a[p]>>i)&255)-int((b[p]>>i)&255));
    }
    return sum/((W-48)*(H-112)*3);
}

int main() try {
    Stream stream(W,H,W,H,0,120,18000000,1);
    auto ctx=stream.context.Get();
    auto target=stream.texture.Get();
    Motion motion(stream.device.Get(),target);
    D3D11_TEXTURE2D_DESC desc{};
    target->GetDesc(&desc);
    desc.Usage=D3D11_USAGE_STAGING;
    desc.BindFlags=0;
    desc.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
    ComPtr<ID3D11Texture2D> staging;
    CHECK(stream.device->CreateTexture2D(&desc,nullptr,&staging));
    auto read=[&]() {
        Image out(W*H);
        ctx->CopyResource(staging.Get(),target);
        D3D11_MAPPED_SUBRESOURCE m{};
        CHECK(ctx->Map(staging.Get(),0,D3D11_MAP_READ,0,&m));
        for(int y=0;y<H;y++)
            memcpy(&out[y*W],static_cast<const char*>(m.pData)+size_t(y)*m.RowPitch,W*4);
        ctx->Unmap(staging.Get(),0);
        return out;
    };
    auto feed=[&](double t,const Image& a) {
        motion.ingest(ctx,t,[&](ID3D11Texture2D* tex){ctx->UpdateSubresource(tex,0,nullptr,a.data(),W*4,0);});
    };
    auto draw=[&](float delay) {
        motion.render(ctx,target,stream.targetView.Get(),stream.ps.Get(),delay);
        return read();
    };
    {
        Image a=pattern(0,0),b=pattern(4,2),c=pattern(8,4),d=pattern(12,6);
        auto native=[&](const Image& image,unsigned hold) {
            if(draw(0)!=image || motion.stats[1] || motion.stats[4]!=hold)
                throw std::runtime_error("Native output changed pixels, order or age");
        };
        feed(0,a);
        native(a,0);
        // Two game frames arrive in one slot followed by an empty slot.
        feed(2,b); feed(5,b); feed(8,c);
        native(b,6000);
        feed(11,c); feed(14,c); feed(16,c);
        native(c,8000);
        if(!motion.stats[2]) throw std::runtime_error("Missing input repeat");
        feed(24,d);
        native(d,0);
        if(motion.stats[3]) throw std::runtime_error("False native output repeat");
        feed(25,a); feed(28,b); feed(32,c);
        native(a,7000);
        feed(41,d);
        native(d,0);
        feed(42,a); feed(49,b);
        native(a,7000);
        feed(50,c); feed(51,d);
        motion.reset();
        feed(0,c);
        native(c,0);
        feed(50,d);
        native(d,0);
        feed(53,d); feed(56,d);
        if(motion.render(ctx,target,stream.targetView.Get(),stream.ps.Get(),0,true))
            throw std::runtime_error("Early repeat should wait for next capture");
        feed(59,a);
        native(a,0);
        if(motion.stats[3]) throw std::runtime_error("Retry lost output comparison");
        feed(61,a); feed(64,a);
        if(motion.render(ctx,target,stream.targetView.Get(),stream.ps.Get(),0,true))
            throw std::runtime_error("Expected retry");
        feed(67,a);
        native(a,0);
        feed(75,d);
        native(d,0);
        if(!motion.stats[3]) throw std::runtime_error("Missed repeat after retry");
        feed(84,d);
        if(!motion.render(ctx,target,stream.targetView.Get(),stream.ps.Get(),0,true) || read()!=d)
            throw std::runtime_error("Slow capture must not defer an output");
        feed(85,a); feed(95,a);
        native(a,0);
        for(int i=1;i<=30;i++) {
            const auto& image=i%2 ? b:c;
            feed(95+i*8.33,image);
            native(image,0);
        }
    }
    for(auto [dx,dy]:{std::pair{8,0},{0,6},{-4,2},{12,-8},{2,0}}) {
        auto first=pattern(-dx,-dy),prev=pattern(0,0),now=pattern(dx,dy),half=pattern(dx/2,dy/2);
        motion.reset();
        feed(-72,first);
        if(draw(8)!=first) throw std::runtime_error("First picture changed");
        for(int i=1;i<=9;i++) {
            feed(-72+i*8,first);
            if(draw(8)!=first) throw std::runtime_error("Stationary image changed");
        }
        feed(16,prev);
        if(draw(8)!=prev) throw std::runtime_error("No previous interval");
        feed(18,prev);
        feed(21,prev);
        feed(24,prev);
        feed(27,prev);
        feed(30,prev);
        feed(32,now);
        auto mid=draw(8);
        if(!std::equal(mid.begin(),mid.begin()+W*70,prev.begin())) throw std::runtime_error("Moving HUD");
        double original=mae(now,half),interpolated=mae(mid,half);
        std::cout<<dx<<","<<dy<<" raw="<<original<<" motion="<<interpolated<<std::endl;
        if(!motion.stats[1] || interpolated>=original*.8) throw std::runtime_error("Motion mismatch");
        feed(40,now);
        if(draw(8)!=now || motion.stats[1] || motion.stats[3]) throw std::runtime_error("Stale motion");
        feed(48,now);
        if(draw(8)!=now || motion.stats[3]) throw std::runtime_error("Missing native frame");
        feed(56,now);
        if(draw(8)!=now || !motion.stats[3]) throw std::runtime_error("Repeat tracking failed");
        feed(100,first);
        if(draw(8)!=first || motion.stats[1]) throw std::runtime_error("History survived a stall");
        for(int i=1;i<5;i++) {
            const auto& distinct=i%2 ? now:prev;
            feed(100+i*8.33,distinct);
            if(draw(8)!=distinct || motion.stats[1] || motion.stats[4])
                throw std::runtime_error("Unnecessary processing of distinct frames");
        }
    }
    return 0;
} catch(const std::exception& e) {
    std::cerr<<e.what()<<std::endl;
    return 1;
}
