"""Start only a private guest. No port forwarding into the LAN, no physical USB by default."""
import asyncio
from contextlib import ExitStack
from dataclasses import dataclass
import json
import socket
import subprocess
import time

from sdk import LOCAL
from boot_timing import record, mark
import guest
from stream.server import Server, PORT, Mode
from stream.pair import private, credentials
from stream.relay import open_relay, MotionWriter, MOVE_RATES
from stream.avd import Capture, SOURCE
from stream.lab import source
from stream.lineage import machine, game, scope
from stream.netgate import Gate

WIDE = ("armwide","armscope","whpx","whpxscope")
GAMES = ("armwide","arm64","whpx")
SCENES = ("armscope","whpxscope")
WIDE_WIDTHS = (1122,1496)
WHPX = ("whpx","whpxscope")
WHPX_WIDTHS = (*WIDE_WIDTHS,2244,2992)


def whpx_profile(target, saved):
    if target not in WHPX:
        return None
    if not saved:
        return "temporary"
    import virtio_x64 as whpx
    if (whpx.ARENA/"active.json").is_file():
        return "arena-v1"
    return "fast-v1" if whpx.ACTIVE.is_file() else "profile-play"


def core_choices(target):
    return (4,5,6,8) if target in WHPX else (4,6,8)


def stream_rates(target,width,panel_hz):
    rates=(30,60,90,120)
    if target in WHPX and width in (1496,2244) and panel_hz==240:
        return (*rates,144,180)
    return rates


def menu_filter(target,panel_hz):
    return target=="whpx" and panel_hz==240


def supports_motion(target, width, panel_hz, fps):
    return target in WHPX and width==1496 and panel_hz==240 and fps==120


def stream_status(row):
    if row.get("window_paused"):
        return "Захват приостановлен. Восстановите окно QEMU в исходном размере."
    line=f"Кодирование {row['encode_fps']:.0f} FPS   ·   {row['video_mbps']:.1f} Мбит/с"
    if "game_fps" in row:
        rate=f"{row['game_fps']:.1f}" if row.get("game_span",0)>=.25 else "—"
        line=f"Игра {rate} FPS   ·   "+line
    elif row.get("interval") and row.get("game_profile"):
        line="Игра —   ·   "+line
    return line


@dataclass
class Settings:
    address: str = "127.0.0.1"
    target: str = "scope"
    codec: str = "hevc"
    width: int = 1496
    fps: int = 120
    rate: int = 18
    audio: bool = True
    usb: bool = False
    online: bool = False
    cores: int = 6
    saved: bool = False
    move_hz: int = 0
    changes: bool = False
    panel_hz: int = 75
    full_internet: bool = False
    performance_cores: bool = False
    virgl_poll: bool = False
    motion: bool = False
    native_frames: bool = False

    def mode(self):
        if not isinstance(self.native_frames,bool) or (self.native_frames and (self.motion or not supports_motion(
                self.target,self.width,self.panel_hz,self.fps))):
            raise ValueError("Отбор кадров требует WHPX, ширины 1496, режима 240 Гц → 120 FPS и выключенной интерполяции.")
        if not isinstance(self.motion,bool) or (self.motion and not supports_motion(
                self.target,self.width,self.panel_hz,self.fps)):
            raise ValueError("Промежуточные кадры требуют WHPX, ширины 1496, экрана 240 Гц и потока 120 FPS.")
        if not isinstance(self.performance_cores,bool) or self.performance_cores and self.target not in WHPX:
            raise ValueError("Выбор производительных ядер доступен только для WHPX.")
        if not isinstance(self.virgl_poll,bool) or self.virgl_poll and (self.target not in WHPX or self.panel_hz!=240):
            raise ValueError("Ускоренный опрос VirGL доступен только для WHPX при 240 Гц.")
        if self.panel_hz==240 and (self.target not in WHPX or self.width not in (1496,2244)):
            raise ValueError("Для 240 Гц выберите WHPX и ширину 1496 или 2244.")
        if (self.panel_hz not in (60,75,120,240) or
                self.panel_hz==60 and (self.target not in WIDE or self.width!=1496) or
                self.panel_hz==120 and (self.target not in WHPX or self.width not in (1496,2244,2992))):
            raise ValueError("Для 120 Гц выберите WHPX и ширину от 1496. Для 60 Гц нужна ширина 1496.")
        if self.target in WHPX and self.width not in WHPX_WIDTHS:
            raise ValueError("Недоступная ширина экрана WHPX.")
        if not isinstance(self.changes,bool) or self.changes and self.target not in ("arm64",*WIDE):
            raise ValueError("Сравнение кадров требует захвата окна ВМ на GPU.")
        if self.move_hz not in MOVE_RATES:
            raise ValueError("Неизвестный предел частоты MOVE.")
        if self.cores not in core_choices(self.target) or self.saved and self.target not in GAMES:
            raise ValueError("Проверьте число ядер и тип профиля ВМ.")
        if (not isinstance(self.online,bool) or not isinstance(self.full_internet,bool)
                or self.full_internet and not self.online):
            raise ValueError("Неверный режим сети ВМ.")
        if self.online and self.target not in GAMES:
            raise ValueError("Проверка сети доступна только в профиле игры с GPU.")
        if not private(self.address) or self.usb and self.address != "127.0.0.1":
            raise ValueError("Укажите частный IPv4 или локальный адрес для USB.")
        if self.target not in ("scope","arm64","armcpu",*WIDE) or self.codec not in ("hevc","h264","av1"):
            raise ValueError("Неизвестный источник или кодек.")
        if self.fps not in stream_rates(self.target,self.width,self.panel_hz) or self.width not in (748,1122,1496,2244,2992) or not 4<=self.rate<=100:
            raise ValueError("Проверьте параметры потока.")
        if self.target=="armcpu":
            return Mode((1280,720),(1280,720),0,30,self.rate,self.codec,self.audio)
        if self.target in ("arm64",*WIDE):
            wide=self.width if self.target in WHPX or self.width in WIDE_WIDTHS else 1496
            size=(wide,wide*84//187) if self.target in WIDE else (1280,720)
            idle_only=menu_filter(self.target,self.panel_hz)
            return Mode(size,size,0,self.fps,self.rate,self.codec,self.audio,scope=self.target in SCENES,
                        changes=self.changes and not idle_only,menu_changes=self.changes and idle_only,
                        motion_ms=8 if self.motion else 0,
                        native_frames=self.native_frames,
                        track_delivery=self.target in WHPX and self.fps==120 and not self.usb)
        return Mode(SOURCE,(self.width,self.width*84//187),1,self.fps,self.rate,self.codec,self.audio,scope=True)


class UsbTunnel:
    def __init__(self):
        from pixel_sample import usb, PORT as primary
        self.device=usb("get-serialno")
        if not self.device or self.device=="unknown":
            raise RuntimeError("Проверьте USB-подключение Pixel.")
        self.name="tcp:"+str(PORT)
        self.ports=[primary]
        self.owner=None

    def refresh(self,remove=False):
        from pixel_sample import usb
        for port in self.ports:
            try:
                # The guest daemon may have acquired a reconnected USB device.
                with socket.create_connection(("127.0.0.1",port),timeout=.15):
                    pass
                if usb("get-serialno",server=port,timeout=2,check=False)!=self.device:
                    continue
                def reverse(*args):
                    return usb("reverse",*args,server=port,device=self.device,timeout=2)
                pairs=[line.split()[-2:] for line in reverse("--list").splitlines()]
                if remove:
                    if port==self.owner and [self.name,self.name] in pairs:
                        reverse("--remove",self.name)
                    return
                if [self.name,self.name] in pairs and self.owner==port:
                    return True
                if any(self.name in pair for pair in pairs):
                    return False
                reverse("--no-rebind",self.name,self.name)
                self.owner=port
                return True
            except (OSError,RuntimeError,subprocess.TimeoutExpired):
                continue
        return False


def recover_game(*,allow_restart=True,valid=lambda:True):
    if guest._target.get() not in guest.GAME_ENDPOINTS:
        return False
    with_window=guest.shell("dumpsys window | grep -m1 'mCurrentFocus='",check=False)
    if not valid():
        return False
    if "Application Not Responding: com.supercell.brawlstars" in with_window:
        if not allow_restart:
            return False
        action="am start -S"
        notice="Игра запускается заново."
    elif "com.supercell.brawlstars/com.supercell.brawlstars.GameApp" in with_window:
        guest.shell("input keyevent KEYCODE_HOME",timeout=10)
        time.sleep(2)
        action="am start"
        notice="Окну игры возвращён фокус."
    else:
        return False
    guest.shell(action+" -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
                "-n com.supercell.brawlstars/.GameApp",timeout=60)
    return notice


async def remote_focus(host,stop,update):
    link,requested=host.focus_request
    def valid():
        return (not stop.is_set() and host.link is link and link.active and not link.window_paused and
                not link.pointers.ids and time.monotonic()-requested<5)
    ok=False
    try:
        if valid():
            ok=bool(await asyncio.to_thread(recover_game,allow_restart=False,valid=valid))
    except Exception as error:
        print("Focus:",type(error).__name__,flush=True)
    finally:
        host.focus_request=None
    if link.active and host.link is link:
        link.send(b"F",bytes([int(ok)]))
        update("Окну игры возвращён фокус." if ok else "Не удалось вернуть фокус. Проверьте окно ВМ.")


async def serve(host, ip, stop, update, duration, gate=None, tunnel=None, restart=None, *, virgl_poll=False):
    await host.start(ip)
    mark("server_listening")
    begin=time.monotonic()
    graphics=None
    try:
        if virgl_poll:
            from stream.virgl import supervise
            graphics=asyncio.create_task(supervise(host))
        last=None
        next_check=0
        connected=False
        while not stop.is_set() and not host.failure:
            if gate and gate.failed.is_set():
                raise RuntimeError("Потеряно соединение с сетевым фильтром ВМ.")
            if duration and time.monotonic()-begin >= duration:
                break
            if (host.logdir/"stop.txt").exists():
                break
            if host.focus_request:
                await remote_focus(host,stop,update)
                last=None
                continue
            if restart and restart.is_set():
                restart.clear()
                update("Проверяю состояние приложения…")
                changed=await asyncio.to_thread(recover_game)
                update(changed or "Окно игры не активно. Сеанс продолжается.")
                await asyncio.sleep(2)
                last=None
                continue
            if host.link is None:
                value=f"Ожидание клиента   {ip}   TCP {PORT}"
                if tunnel and time.monotonic()>=next_check:
                    connected=await asyncio.to_thread(tunnel.refresh)
                    next_check=time.monotonic()+2
                if tunnel and not connected:
                    value="Ожидание повторного подключения того же Pixel по USB…"
            elif host.log:
                r=host.log[-1]
                value=stream_status(dict(r,game_profile=not host.mode.scope))
            else:
                value="Соединение установлено"
            if last!=value:
                update(value)
                last=value
            await asyncio.sleep(.2)
    finally:
        try:
            await host.close()
        finally:
            if graphics:
                await graphics


def run(settings, stop, update=print, duration=0, temporary=False, restart=None, *, started=None):
    if started is None:
        started=time.perf_counter()
    mode=settings.mode()
    if temporary and (settings.address!="127.0.0.1" or settings.usb):
        raise ValueError("Temporary credentials require a local session")
    logdir = LOCAL/"logs"/time.strftime("stream-"+settings.target+"-%Y%m%d-%H%M%S")
    logdir.mkdir(parents=True,exist_ok=False)
    print("Logs:",logdir,flush=True)
    (logdir/"mode.json").write_text(json.dumps(mode.__dict__, indent=2))
    if settings.target!="scope":
        profile=whpx_profile(settings.target,settings.saved)
        (logdir/"machine.json").write_text(json.dumps(dict(cores=settings.cores,online=settings.online,
                                                          whpx_profile=profile,
                                                          full_internet=settings.full_internet,
                                                          saved=settings.saved,move_hz=settings.move_hz,
                                                          panel_hz=settings.panel_hz,performance_cores=settings.performance_cores,
                                                          virgl_poll=settings.virgl_poll),indent=2))
    cfg=credentials(lab=temporary)
    with ExitStack() as stack:
        if settings.target in WHPX:
            stack.enter_context(record(logdir,started))
        gate=stack.enter_context(Gate(logdir,full_internet=settings.full_internet,
                                      defer_validation=settings.target in WHPX)) if settings.online else None
        # On Windows the first ADB daemon can claim the physical USB interface
        # even if it was started with --one-device for a virtual endpoint.
        tunnel=None
        if settings.usb:
            from pixel_sample import connection
            update("Проверяю подключение Pixel 8 Pro")
            stack.enter_context(connection(stop=stop))
            tunnel=UsbTunnel()
        if settings.target=="scope":
            update("Запускаю тестовую сцену Android")
            stack.enter_context(source(logdir,settings.audio))
            cap=Capture()
            stack.callback(cap.close)
            w,h=2244,1008
        else:
            whpx=settings.target in WHPX
            if not whpx and not (LOCAL/"lineage/profile-cpu/vdb.qcow2.overlay").is_file():
                raise RuntimeError("Профиль ARM64 ещё не подготовлен. См. docs/arm64.md.")
            update("Запускаю LineageOS · Арена с WHPX и Teto." if profile=="arena-v1" else
                   "Запускаю LineageOS x86-64 с WHPX и Teto." if whpx else
                   "Запускаю ARM64. Холодная загрузка занимает несколько минут.")
            gpu=settings.target!="armcpu"
            cap=stack.enter_context(machine(logdir,stop=stop,gpu=gpu,window=gpu,
                                            size=mode.source,audio=settings.audio,cores=settings.cores,gate=gate,
                                            saved=settings.saved,panel_hz=settings.panel_hz,whpx=whpx,
                                            performance=settings.performance_cores))
            if gpu:
                renderer=guest.shell("dumpsys SurfaceFlinger | grep -m1 GLES:")
                print(renderer,flush=True)
                if "virgl" not in renderer or "OpenGL ES 3" not in renderer:
                    raise RuntimeError("В гостевой системе нет VirGL с GLES 3.")
                mark("graphics_checked")
            if not stop.is_set():
                if settings.target in SCENES:
                    scope(settings.audio)
                else:
                    if gate:
                        guest.shell("cmd alarm set-time "+str(round(time.time()*1000)))
                        if abs(int(guest.shell("date +%s"))-time.time())>15:
                            raise RuntimeError("Не удалось синхронизировать время Android с ПК.")
                        mark("clock_synced")
                        gate.enable()
                        mark("network_enabled")
                        update("Проверяю сетевое подключение Android.")
                        end=time.monotonic()+55
                        while not stop.is_set() and time.monotonic()<end:
                            state=guest.shell("dumpsys connectivity | grep -m1 'NetworkAgentInfo{network{'",check=False)
                            if "IS_VALIDATED" in state or "&VALIDATED" in state:
                                mark("network_validated")
                                print("Android network validated",flush=True)
                                break
                            stop.wait(.25 if whpx else 2)
                        else:
                            if not stop.is_set():
                                mark("network_timeout")
                        if stop.is_set():
                            return
                    game()
            w,h=mode.source
        if not stop.is_set():
            if tunnel:
                tunnel.ports.append(guest._target.get()[0])
                stack.callback(tunnel.refresh,True)
            pipe=stack.enter_context(open_relay(w,h,logdir))
            mark("input_ready")
            if not stop.is_set():
                host=Server(cap,pipe,mode,cfg,logdir)
                if settings.panel_hz>=120:
                    host.layer_interval=.24*120/settings.panel_hz
                host.motion=MotionWriter(pipe,settings.move_hz)
                host.gate=gate
                host.focus_enabled=settings.target in GAMES
                if temporary:
                    token=logdir/"pair-once.txt"
                    with token.open("x",encoding="ascii") as output:
                        output.write(cfg[2])
                    stack.callback(token.unlink,missing_ok=True)
                if restart:
                    restart.clear()
                asyncio.run(serve(host,settings.address,stop,update,duration,gate,tunnel,restart,
                                  virgl_poll=settings.virgl_poll))
        update("Останавливаю виртуальную машину")
    update("Остановлено")
