#pragma once

// Temporal resampling for the 120 Hz WHPX source. No game-specific information.
static constexpr char motionShader[] = R"(
Texture2D<float4> older:register(t0);
Texture2D<float4> newer:register(t1);
Texture2D<float4> vectors:register(t2);
RWTexture2D<float4> field:register(u0);
RWBuffer<uint> flags:register(u1);
SamplerState linearClamp:register(s0);
cbuffer Mode:register(b0) { float2 texel; float phase; uint slot; }

[numthreads(8,8,1)]
void detect(uint3 id:SV_DispatchThreadID) {
    // A sparse sample distinguishes video frames from repeated DWM updates.
    int3 p=int3(id.xy*8+4,0);
    if(any(older.Load(p).rgb!=newer.Load(p).rgb)) InterlockedOr(flags[slot],1);
}
float distanceRGB(float3 a,float3 b) {
    return dot(abs(a-b),float3(.299,.587,.114));
}
float blockCost(float2 center,float2 shift) {
    float cost=0;
    [unroll] for(int y=0;y<4;y++) [unroll] for(int x=0;x<4;x++) {
        float2 p=center+float2(x,y)*3-4.5;
        float3 a=older.SampleLevel(linearClamp,(p-shift*.5)*texel,0).rgb;
        float3 b=newer.SampleLevel(linearClamp,(p+shift*.5)*texel,0).rgb;
        cost+=min(distanceRGB(a,b),.25);
    }
    return cost/16+dot(shift,shift)*.000012;
}
[numthreads(8,8,1)]
void search(uint3 id:SV_DispatchThreadID) {
    float2 center=id.xy*8+4;
    float2 best=0;
    float initial=blockCost(center,0);
    float score=initial;
    if(initial>.002) {
        [loop] for(int y=-3;y<=3;y++) [loop] for(int x=-3;x<=3;x++) {
            float2 d=float2(x,y)*4;
            float s=blockCost(center,d);
            if(s<score){ best=d; score=s; }
        }
        float2 coarse=best;
        [loop] for(int j=-2;j<=2;j++) [loop] for(int i=-2;i<=2;i++) {
            float2 d=coarse+float2(i,j);
            float s=blockCost(center,d);
            if(s<score){ best=d; score=s; }
        }
    }
    // A poor match must not move HUD text, newly visible surfaces or hard cuts.
    if(score>.075 || score>initial*.85) best=0;
    field[id.xy]=float4(best,score,initial);
}

float4 warp(float4 pos:SV_POSITION):SV_Target {
    int3 ip=int3(pos.xy,0);
    float4 a=older.Load(ip),b=newer.Load(ip);
    float4 native=phase<.5?a:b;
    if(all(a.rgb==b.rgb)) return native;
    float threshold=min(.09,distanceRGB(a.rgb,b.rgb)*.9);
    float2 grid=pos.xy/8-.5;
    int2 base=int2(floor(grid));
    [unroll] for(int y=0;y<2;y++) [unroll] for(int x=0;x<2;x++) {
        int2 tile=base+int2(x,y);
        float4 v=vectors.Load(int3(tile,0));
        if(any(v.xy!=0)) {
            float4 p=older.SampleLevel(linearClamp,(pos.xy-v.xy*phase)*texel,0);
            float4 q=newer.SampleLevel(linearClamp,(pos.xy+v.xy*(1-phase))*texel,0);
            float2 off=grid-tile;
            float err=distanceRGB(p.rgb,q.rgb)+v.z*.24+dot(off,off)*.004;
            if(err<threshold){ threshold=err; native=lerp(p,q,phase); }
        }
    }
    return native;
}
)";
