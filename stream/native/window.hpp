#pragma once
#include <dwmapi.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <cwchar>
#include <algorithm>
#include <utility>

namespace wc = winrt::Windows::Graphics::Capture;
namespace dx = winrt::Windows::Graphics::DirectX;

struct WindowFrames {
    struct Apartment {
        DPI_AWARENESS_CONTEXT dpi{};
        Apartment() {
            winrt::init_apartment(winrt::apartment_type::multi_threaded);
            dpi=SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        }
        ~Apartment() {
            if(dpi) SetThreadDpiAwarenessContext(dpi);
            winrt::clear_factory_cache();
            winrt::uninit_apartment();
        }
    };
    DWORD pid;
    HWND hwnd{};
    UINT width,height;
    UINT padX{};
    bool whpx{};
    UINT dpi{};
    ULONGLONG nextBoundsCheck{};
    RECT previousBounds{};
    wc::GraphicsCaptureItem item{nullptr};
    wc::Direct3D11CaptureFramePool pool{nullptr};
    wc::GraphicsCaptureSession session{nullptr};
    wc::Direct3D11CaptureFrame frame{nullptr};
    std::shared_ptr<winrt::handle> wake;
    wc::Direct3D11CaptureFramePool::FrameArrived_revoker notify;
    D3D11_BOX crop{};
    winrt::Windows::Graphics::SizeInt32 size{};

    static BOOL CALLBACK find(HWND win, LPARAM param) {
        auto self=reinterpret_cast<WindowFrames*>(param);
        DWORD owner=0;
        GetWindowThreadProcessId(win,&owner);
        if(owner==self->pid && IsWindowVisible(win)) {
            wchar_t name[256]{};
            GetWindowTextW(win,name,256);
            if(wcsstr(name,L"PixelStreamARM")) {
                self->whpx=wcsstr(name,L"PixelStreamARM64-WHPX")!=nullptr;
                if(wcsstr(name,L"PixelStreamARM64-WHPX-Pad2")) self->padX=2;
                self->hwnd=win;
                return FALSE;
            }
        }
        return TRUE;
    }

    // On Windows an OpenGL swap chain first captured partly outside a monitor
    // can retain an unpainted strip. Never resize or activate the guest window.
    void fitMonitor(DWORD thread, bool initial) {
        ULONGLONG now=GetTickCount64();
        if(!whpx || now<nextBoundsCheck) return;
        nextBoundsCheck=now+100;
        RECT r{};
        if(!GetWindowRect(hwnd,&r) || IsZoomed(hwnd)) return;
        bool moved=!EqualRect(&r,&previousBounds);
        previousBounds=r;
        if(!initial && moved) return;
        MONITORINFO info{};
        info.cbSize=sizeof(info);
        if(!GetMonitorInfoW(MonitorFromWindow(hwnd,MONITOR_DEFAULTTONEAREST),&info)) return;
        LONG w=r.right-r.left, h=r.bottom-r.top;
        RECT area=info.rcWork;
        if(w>area.right-area.left || h>area.bottom-area.top) area=info.rcMonitor;
        if(w>area.right-area.left || h>area.bottom-area.top) return;
        LONG x=std::clamp(r.left,area.left,area.right-w);
        LONG y=std::clamp(r.top,area.top,area.bottom-h);
        if(x==r.left && y==r.top) return;
        GUITHREADINFO state{};
        state.cbSize=sizeof(state);
        if(!GetGUIThreadInfo(thread,&state) || (state.flags&GUI_INMOVESIZE)) return;
        if(initial) {
            x=area.left+(area.right-area.left-w)/2;
            y=area.top+(area.bottom-area.top-h)/2;
        }
        if(!SetWindowPos(hwnd,nullptr,x,y,0,0,SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE|
                         SWP_NOOWNERZORDER|SWP_ASYNCWINDOWPOS) || !initial) return;
        // Only on attach. Allow SDL to move and the compositor to repaint
        // before WGC snapshots the original clipped swap chain.
        while(GetTickCount64()<nextBoundsCheck && GetWindowRect(hwnd,&r)) {
            if(r.left==x && r.top==y) {
                DwmFlush();
                break;
            }
            Sleep(1);
        }
    }

    void validate() {
        DWORD owner=0;
        DWORD thread=hwnd?GetWindowThreadProcessId(hwnd,&owner):0;
        if(!thread || owner!=pid || IsIconic(hwnd))
            throw std::runtime_error("QEMU SDL window unavailable or minimized");
        RECT area{}, outer{};
        POINT origin{};
        if(!GetClientRect(hwnd,&area))
            throw std::runtime_error("Cannot determine window bounds");
        if(area.right!=LONG(width+2*padX) || area.bottom!=LONG(height))
            throw std::runtime_error("QEMU client size is "+std::to_string(area.right)+"x"+
                                      std::to_string(area.bottom)+". Restore original size.");
        // The crop is window-relative. Sampling DWM and client origins during
        // the same drag can pair two positions and invalidate a correct crop.
        fitMonitor(thread,!crop.right);
        UINT currentDpi=GetDpiForWindow(hwnd);
        if(crop.right) {
            if(currentDpi!=dpi)
                throw std::runtime_error("Window resized during capture: DPI changed");
            return;
        }
        dpi=currentDpi;
        if(!ClientToScreen(hwnd,&origin) ||
           FAILED(DwmGetWindowAttribute(hwnd,DWMWA_EXTENDED_FRAME_BOUNDS,&outer,sizeof(outer))))
            throw std::runtime_error("Cannot determine window bounds");
        // A 2244x1008 logical display is centered in 2248x1008 CVT scanout.
        int left=origin.x-outer.left+int(padX), top=origin.y-outer.top;
        // The frame excludes the invisible resize margins included in item.Size().
        size={outer.right-outer.left,outer.bottom-outer.top};
        if(left<0 || top<0 || left+int(width)>size.Width || top+int(height)>size.Height)
            throw std::runtime_error("Unexpected client area in graphics capture");
        crop={UINT(left),UINT(top),0,UINT(left)+width,UINT(top)+height,1};
    }

    WindowFrames(ID3D11Device* device, DWORD p, UINT w, UINT h):pid(p),width(w),height(h) {
        if(!wc::GraphicsCaptureSession::IsSupported()) throw std::runtime_error("Windows capture unavailable");
        EnumWindows(find,reinterpret_cast<LPARAM>(this));
        if(!hwnd) throw std::runtime_error("Dedicated QEMU window was not found");
        validate();
        auto create=winrt::get_activation_factory<wc::GraphicsCaptureItem,IGraphicsCaptureItemInterop>();
        winrt::check_hresult(create->CreateForWindow(hwnd,winrt::guid_of<wc::GraphicsCaptureItem>(),winrt::put_abi(item)));
        ComPtr<IDXGIDevice> adapter;
        winrt::check_hresult(device->QueryInterface(IID_PPV_ARGS(&adapter)));
        winrt::com_ptr<IInspectable> wrapper;
        winrt::check_hresult(CreateDirect3D11DeviceFromDXGIDevice(adapter.Get(),wrapper.put()));
        auto runtime=wrapper.as<dx::Direct3D11::IDirect3DDevice>();
        pool=wc::Direct3D11CaptureFramePool::CreateFreeThreaded(runtime,dx::DirectXPixelFormat::B8G8R8A8UIntNormalized,2,size);
        wake=std::make_shared<winrt::handle>(CreateEventW(nullptr,FALSE,FALSE,nullptr));
        if(!*wake) winrt::throw_last_error();
        notify=pool.FrameArrived(winrt::auto_revoke,[event=wake](auto const&,auto const&) noexcept {
            SetEvent(event->get());
        });
        session=pool.CreateCaptureSession(item);
        session.IsCursorCaptureEnabled(false);
        session.StartCapture();
    }

    ~WindowFrames() {
        try {
            notify.revoke();
            if(frame) frame.Close();
            if(session) session.Close();
            if(pool) pool.Close();
        } catch(...) {}
    }

    int next() {
        if(frame) {
            frame.Close();
            frame=nullptr;
        }
        validate();
        if(WaitForSingleObject(wake->get(),50)==WAIT_TIMEOUT) return 0;
        frame=pool.TryGetNextFrame();
        if(!frame) return 0;
        if(auto newer=pool.TryGetNextFrame()) {
            frame.Close();
            frame=std::move(newer);
        }
        auto actual=frame.ContentSize();
        if(size.Width!=actual.Width || size.Height!=actual.Height)
            throw std::runtime_error("Window resized during capture: "+std::to_string(size.Width)+"x"+
                std::to_string(size.Height)+" -> "+std::to_string(actual.Width)+"x"+std::to_string(actual.Height));
        return 1;
    }

    void copy(ID3D11DeviceContext* context,ID3D11Texture2D* target) {
        if(!frame) throw std::runtime_error("No captured frame");
        auto access=frame.Surface().as<Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>();
        ComPtr<ID3D11Texture2D> texture;
        winrt::check_hresult(access->GetInterface(IID_PPV_ARGS(&texture)));
        context->CopySubresourceRegion(target,0,0,0,0,texture.Get(),0,&crop);
        frame.Close();
        frame=nullptr;
    }
};
