"""Windows entry point. Desktop and headless modes use the same session owner."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import queue
import socket
import sys
import threading
import time
import traceback

if not getattr(sys,"frozen",False):
    base = Path(__file__).resolve().parents[1]
    sys.path[:0]=[str(base/"tools"),str(base/".local/streamdeps"),str(base)]
from sdk import ROOT, LOCAL
from stream.pair import credentials, private
from stream.runtime import core_choices, supports_motion, whpx_profile
from stream.runtime import Settings, WIDE_WIDTHS, WIDE, GAMES, SCENES, WHPX, WHPX_WIDTHS, MOVE_RATES, run, stream_rates, menu_filter

SETTINGS=LOCAL/"stream/settings.json"
LABELS={"scope":"Тест касаний и звука", "armscope":"Тест касаний · RTX · ARM64",
        "whpx":"Brawl Stars · WHPX · RTX", "whpxscope":"Тест касаний · WHPX · RTX",
        "arm64":"Brawl Stars · RTX · 1280 × 720",
        "armwide":"Brawl Stars · RTX · Pixel", "armcpu":"Brawl Stars · CPU · 1280 × 720"}
NETWORKS={"off":"Без сети","game":"Сеть игры","internet":"Весь интернет"}


def wide_target(label):
    return label in {LABELS[k] for k in WIDE}


def restore():
    try:
        s=Settings(**json.loads(SETTINGS.read_text()))
        s.online=s.full_internet=False
        s.mode()
        return s
    except (ValueError,TypeError,OSError):
        return Settings()


def save_settings(s):
    data=asdict(s)
    data["online"]=False
    data.pop("full_internet")
    SETTINGS.write_text(json.dumps(data,indent=2))


def default_network(target):
    return "internet" if target in GAMES else "off"


def select_network(s,choice):
    if choice not in NETWORKS:
        raise ValueError("Выберите режим сети Android.")
    s.online=choice!="off"
    s.full_internet=choice=="internet"
    s.mode()


def addresses():
    values=["127.0.0.1"]
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if private(ip) and ip not in values:
                values.append(ip)
    except OSError:
        pass
    return values


def gui(check=False):
    import tkinter as tk
    from tkinter import ttk
    root=tk.Tk()
    if check:
        root.withdraw()
    root.title("Pixel Stream")
    root.resizable(False,False)
    bg="#101b2c"
    fg="#ecf4ff"
    accent="#65e3cf"
    root.configure(background=bg,padx=24,pady=10)
    root.option_add("*Font","{Segoe UI} 10")
    root.option_add("*TCombobox*Listbox.font","{Segoe UI} 10")
    saved=restore()
    values={}
    def label(r,t,sz=10,color=fg):
        tk.Label(root,text=t,font=("Segoe UI",sz),fg=color,bg=bg,anchor="w").grid(row=r,column=0,sticky="w",pady=4)
    def option(r,k,title,options,chosen):
        label(r,title)
        v=values[k]=tk.StringVar(value=str(chosen))
        field=ttk.Combobox(root,textvariable=v,values=options,width=32,state="readonly")
        field.grid(row=r,column=1,sticky="ew",pady=4)
        return field
    label(0,"Pixel Stream",18,accent)
    profile=tk.Label(root,bg=bg,fg=accent,anchor="e",font=("Segoe UI",10))
    profile.grid(row=0,column=1,sticky="e")
    target=option(1,"target","Источник Android",list(LABELS.values()),LABELS[saved.target])
    ips=addresses()
    ip=option(2,"address","IPv4 этого ПК",ips,saved.address if saved.address in ips else ips[0])
    codec=option(3,"codec","Кодек",("hevc","h264","av1"),saved.codec)
    width=option(4,"width","Ширина, пикс.",(748,1122,1496,2244,2992),saved.width)
    fps=option(5,"fps","Кадры в секунду",(30,60,90,120),saved.fps)
    rate=option(6,"rate","Цель, Мбит/с",(6,10,12,14,18,24,32,48,64,80),saved.rate)
    controls=tk.Frame(root,bg=bg)
    controls.grid(row=7,columnspan=2,sticky="ew")
    flags=tk.Frame(controls,bg=bg)
    flags.pack(fill="x")
    audio=tk.BooleanVar(value=saved.audio)
    usb=tk.BooleanVar(value=saved.usb)
    def flag(t,v):
        b=tk.Checkbutton(flags,text=t,variable=v,bg=bg,fg=fg,activeforeground=accent,
                         selectcolor=bg,activebackground=bg,command=lambda:refresh())
        b.pack(side="left",padx=(0,12))
        return b
    sound=flag("Звук",audio)
    tunnel=flag("USB через ADB · Pixel 8 Pro",usb)
    persist=tk.BooleanVar(value=saved.saved)
    keep=flag("Сохранять ВМ",persist)
    network=tk.StringVar(value=default_network(saved.target))
    game_network="internet"
    was_game=saved.target in GAMES
    modes=tk.Frame(controls,bg=bg)
    modes.pack(fill="x",pady=(3,0))
    tk.Label(modes,text="Сеть ВМ",fg=fg,bg=bg).pack(side="left",padx=(3,12))
    access={}
    for key,title in NETWORKS.items():
        choice=tk.Radiobutton(modes,text=title,value=key,variable=network,bg=bg,fg=fg,selectcolor=bg,
                              activeforeground=accent,activebackground=bg,command=lambda:refresh())
        choice.pack(side="left",padx=(0,8))
        access[key]=choice
    cores=option(14,"cores","Ядра ВМ",core_choices(saved.target),saved.cores)
    moves=option(15,"move_hz","Движение пальцев, Гц",
                 ("Без лимита",*MOVE_RATES[1:]),saved.move_hz or "Без лимита")
    changes=tk.BooleanVar(value=saved.changes)
    skip=tk.Checkbutton(root,text="Пропускать одинаковые кадры на GPU",variable=changes,
                        bg=bg,fg=fg,activeforeground=accent,selectcolor=bg,activebackground=bg,anchor="w")
    skip.grid(row=16,columnspan=2,sticky="ew",pady=(5,0))
    panel=option(17,"panel_hz","Экран ВМ, Гц",(240,120,75,60),saved.panel_hz)
    performance=tk.BooleanVar(value=saved.performance_cores)
    pcores=tk.Checkbutton(root,text="Производительные ядра ПК для WHPX",variable=performance,
                          bg=bg,fg=fg,activeforeground=accent,selectcolor=bg,activebackground=bg,anchor="w")
    pcores.grid(row=18,columnspan=2,sticky="ew",pady=(4,0))
    virgl_poll=tk.BooleanVar(value=saved.virgl_poll)
    graphics=tk.Checkbutton(root,text="Ускоренный опрос VirGL · 240 Гц · нужна диагностика",variable=virgl_poll,
                            bg=bg,fg=fg,activeforeground=accent,selectcolor=bg,activebackground=bg,anchor="w")
    graphics.grid(row=19,columnspan=2,sticky="ew")
    frame_choices=("Последний кадр","Отбор кадров без генерации","Промежуточные кадры на GPU")
    saved_frames=frame_choices[2 if saved.motion else 1 if saved.native_frames else 0]
    selection=option(20,"frames","Кадры · 240 → 120 Гц",frame_choices,saved_frames)
    hint=tk.StringVar()
    status=tk.StringVar(value="Остановлено")
    notice=tk.Label(root,bg=bg,fg="#aec3d5",textvariable=hint,justify="left",wraplength=430,
                    anchor="w",height=3)
    notice.grid(row=8,columnspan=2,sticky="ew")
    secret=tk.StringVar(value=credentials()[2])
    entry=tk.Entry(root,textvariable=secret,font=("Consolas",10),width=45,show="*",state="readonly")
    entry.grid(row=9,columnspan=2,sticky="ew",pady=(4,6))
    def reveal():
        masked=bool(entry.cget("show"))
        entry.configure(show="" if masked else "*")
        see.configure(text="Скрыть код" if masked else "Показать код")
        if masked:
            entry.select_range(0,"end")
            entry.focus_set()
    def renew():
        secret.set(credentials(renew=True)[2])
        status.set("Предыдущий код отозван. Введите новый код на Pixel.")
    see=ttk.Button(root,text="Показать код",command=reveal)
    see.grid(row=10,column=0,sticky="ew")
    change=ttk.Button(root,text="Сменить код",command=renew)
    change.grid(row=10,column=1,sticky="ew")
    tk.Label(root,textvariable=status,fg=accent,bg=bg,wraplength=430,anchor="w",
             justify="left",height=3).grid(row=11,columnspan=2,sticky="ew")
    done=threading.Event()
    restart=threading.Event()
    updates=queue.Queue()
    thread=None
    closing=False
    preferred={"width":str(saved.width),"fps":str(saved.fps),"panel_hz":str(saved.panel_hz),"cores":str(saved.cores)}
    def select_value(key):
        preferred[key]=values[key].get()
        refresh()
    for key,field in (("width",width),("fps",fps),("panel_hz",panel),("cores",cores)):
        field.bind("<<ComboboxSelected>>",lambda _,key=key:select_value(key))
    def refresh(*_):
        nonlocal game_network, was_game
        active=thread is not None
        arm=target.get()!=LABELS["scope"]
        cpu=target.get()==LABELS["armcpu"]
        wide=wide_target(target.get())
        whpx=target.get() in {LABELS[k] for k in WHPX}
        widths=WHPX_WIDTHS if whpx else WIDE_WIDTHS
        width.configure(values=widths if wide else (748,1122,1496,2244,2992))
        selected=preferred["width"] if int(preferred["width"]) in widths else "1496"
        width.set((selected if wide else "1280") if arm else preferred["width"])
        available=wide and width.get()=="1496" or whpx and width.get() in ("2244","2992")
        rates=(75,60)
        if whpx:
            rates={"2244":(240,120,75),"1496":(240,120,75,60)}.get(width.get(),(120,75))
        panel.configure(values=rates)
        requested=preferred["panel_hz"]
        fallback="120" if available and whpx and requested=="240" else "75"
        panel.set(requested if available and int(requested) in rates else fallback)
        panel.configure(state="readonly" if available and not active else "disabled")
        key=next(k for k,v in LABELS.items() if v==target.get())
        counts=core_choices(key)
        cores.configure(values=counts)
        cores.set(preferred["cores"] if int(preferred["cores"]) in counts else "6")
        selected_profile=whpx_profile(key,persist.get() and key in GAMES)
        profile.configure(text={"arena-v1":"LineageOS · Арена","fast-v1":"LineageOS · Быстрый",
                                "profile-play":"LineageOS · Исходный","temporary":"LineageOS · Временный"
                                }.get(selected_profile,""))
        stream_options=stream_rates(key,int(width.get()),int(panel.get()))
        fps.configure(values=stream_options)
        fitted=preferred["fps"] if int(preferred["fps"]) in stream_options else "120"
        fps.set("30" if cpu else fitted)
        if usb.get():
            values["address"].set("127.0.0.1")
        for field in [target,ip,codec,width,fps,rate]:
            state=active or (arm and not wide and field==width) or (cpu and field==fps) or (field==ip and usb.get())
            field.configure(state="disabled" if state else "readonly")
        supported=key in GAMES
        if supported!=was_game:
            if was_game:
                game_network=network.get()
            network.set(game_network if supported else "off")
            was_game=supported
        offline=supported and network.get()=="off"
        full=network.get()=="internet"
        notice.configure(fg="#ffce80" if offline or full else "#aec3d5")
        if not active:
            button.configure(text=("Запустить без сети · только загрузка" if offline else
                                   "Запустить с полным интернетом" if full else
                                   "Запустить с сетью игры" if supported else "Запустить"))
        for choice in access.values():
            choice.configure(state="normal" if supported and not active else "disabled")
        keep.configure(state="normal" if supported and not active else "disabled")
        cores.configure(state="readonly" if arm and not active else "disabled")
        pcores.configure(state="normal" if whpx and not active else "disabled")
        graphics.configure(state="normal" if whpx and panel.get()=="240" and not active else "disabled")
        allowed=supports_motion(key,int(width.get()),int(panel.get()),int(fps.get()))
        selection.configure(state="readonly" if allowed and not active else "disabled")
        idle_only=menu_filter(key,int(panel.get()))
        skip.configure(state="normal" if arm and not cpu and not active else "disabled",
                       text="Пропускать повторы только в меню · нужна диагностика" if idle_only
                       else "Пропускать одинаковые кадры на GPU")
        retry.configure(state="normal" if supported and active and not done.is_set() else "disabled")
        moves.configure(state="readonly" if arm and not active else "disabled")
        for field in [sound,tunnel,change,pair]:
            field.configure(state="disabled" if active else "normal")
        if cpu:
            hint.set("Офлайн. Резервный режим до 30 кадров/с. На загрузке игры около 2 кадров/с.")
        elif target.get() in {LABELS[k] for k in SCENES}:
            hint.set("Касания и звук в том же профиле ВМ, что и у игры. Сохраните исходный размер окна QEMU.")
        elif full:
            hint.set("Любые сайты и порты для всей ВМ, включая фоновые службы. Локальная сеть закрыта. "
                     "Supercell запрещает эмуляторы. Не вводите личные данные.")
        elif network.get()=="game":
            hint.set(("Данные ВМ сохраняются на ПК. " if persist.get() else "Данные ВМ временные. ")+
                     "Supercell запрещает эмуляторы. Риск санкций. Не вводите личные данные.")
        elif offline:
            hint.set("Сеть игры выключена. Загрузка может остановиться на 50 %. " +
                     ("Остановите сеанс, включите «Сеть игры» и запустите снова." if active else
                      "Для входа в меню включите «Сеть игры»."))
        else:
            hint.set("Для Wi-Fi выберите адрес ПК в домашней сети. Для USB на телефоне укажите 127.0.0.1.")
    target.bind("<<ComboboxSelected>>",refresh)
    def start(pairing=False):
        nonlocal thread
        started = time.perf_counter()
        if thread:
            done.set()
            button.configure(state="disabled")
            status.set("Останавливаю сеанс…")
            return
        try:
            s=Settings(values["address"].get(),next(k for k,v in LABELS.items() if v==target.get()),
                       codec.get(),int(width.get() if wide_target(target.get()) else preferred["width"]),
                       int(fps.get()),int(rate.get()),audio.get(),usb.get(),
                       cores=int(cores.get()),saved=persist.get() and target.get() in {LABELS[k] for k in GAMES})
            s.move_hz=int(moves.get()) if s.target!="scope" and moves.get().isdecimal() else 0
            s.changes=changes.get() and s.target in (*GAMES,*SCENES)
            s.panel_hz=int(panel.get())
            s.performance_cores=performance.get() and s.target in WHPX
            s.virgl_poll=virgl_poll.get() and s.target in WHPX and s.panel_hz==240
            if supports_motion(s.target,s.width,s.panel_hz,s.fps):
                s.motion=selection.get()==frame_choices[2]
                s.native_frames=selection.get()==frame_choices[1]
            select_network(s,"off" if pairing else network.get())
            if not pairing:
                save_settings(s)
        except Exception as e:
            status.set(str(e))
            return
        def worker():
            try:
                if pairing:
                    from pixel_sample import connection
                    from stream.pixel import provision,verify,wifi_pair
                    updates.put("Подключите разблокированный Pixel по USB и разрешите отладку.")
                    with connection(stop=done):
                        verify()
                        address="127.0.0.1" if s.usb else wifi_pair()[0]
                        if not done.is_set():
                            provision(address,credentials()[2],save=True)
                            s.address=address
                            save_settings(s)
                            updates.put(("paired",address))
                else:
                    run(s,done,updates.put,restart=restart,started=started)
            except Exception as err:
                traceback.print_exc()
                updates.put("Остановлено" if done.is_set() else "Ошибка. "+str(err)[:149])
        done.clear()
        restart.clear()
        thread=threading.Thread(target=worker)
        refresh()
        status.set("Подготовка…")
        button.configure(text="Остановить")
        thread.start()
    button=tk.Button(root,text="Запустить",font=("Segoe UI",12,"bold"),bg=accent,fg=bg,
                     highlightthickness=0,bd=0,pady=7,command=start)
    button.grid(row=12,columnspan=2,sticky="ew")
    pair=ttk.Button(root,text="Передать настройки на Pixel по USB",command=lambda:start(True))
    pair.grid(row=13,columnspan=2,sticky="ew",pady=(8,0))
    retry=ttk.Button(root,text="Вернуть фокус · при зависании перезапустить игру",command=restart.set)
    retry.grid(row=21,columnspan=2,sticky="ew",pady=(5,0))
    def poll():
        nonlocal thread
        while not updates.empty():
            item=updates.get()
            if isinstance(item,tuple):
                if item[1] not in ips:
                    ips.append(item[1])
                    ip.configure(values=ips)
                values["address"].set(item[1])
                status.set("Pixel сопряжён. Можно запускать сеанс.")
            else:
                status.set(item)
        if thread is not None and not thread.is_alive():
            thread.join()
            thread=None
            refresh()
            button.configure(state="normal")
        if closing and not thread:
            root.destroy()
            return
        root.after(160,poll)
    def close():
        nonlocal closing
        closing=True
        done.set()
        status.set("Завершаю работу…")
        button.configure(state="disabled")
    refresh()
    root.protocol("WM_DELETE_WINDOW",close)
    if check:
        root.update_idletasks()
        assert root.grid_slaves(row=18)==[pcores] and root.grid_slaves(row=21)==[retry]
        assert selection in root.grid_slaves(row=20) and selection.get()==saved_frames
        assert root.grid_slaves(row=19)==[graphics] and virgl_poll.get()==saved.virgl_poll
        assert performance.get()==saved.performance_cores
        assert network.get()==default_network(saved.target)
        for key in LABELS:
            target.set(LABELS[key])
            refresh()
            check_width=int(width.get()) if key in WIDE else saved.width
            check_fps=saved.fps if saved.fps in stream_rates(key,check_width,int(panel.get())) else 120
            mode=Settings(target=key,width=check_width,fps=check_fps,panel_hz=int(panel.get())).mode()
            if (int(width.get()),int(fps.get()))!=(mode.output[0],mode.fps):
                raise RuntimeError("UI does not reflect session settings")
        target.set(LABELS["whpx"])
        preferred.update(width="1496",panel_hz="120")
        refresh()
        assert network.get()=="internet" and "полным интернетом" in button.cget("text")
        access["off"].invoke()
        assert network.get()=="off" and "без сети" in button.cget("text") and "50 %" in hint.get()
        access["game"].invoke()
        assert network.get()=="game" and button.cget("text")=="Запустить с сетью игры"
        access["internet"].invoke()
        assert network.get()=="internet" and "полным интернетом" in button.cget("text")
        target.set(LABELS["whpxscope"])
        refresh()
        assert network.get()=="off" and button.cget("text")=="Запустить"
        assert all(str(field.cget("state"))=="disabled" for field in access.values())
        target.set(LABELS["whpx"])
        refresh()
        assert network.get()=="internet" and "полным интернетом" in button.cget("text")
        access["off"].invoke()
        target.set(LABELS["whpxscope"])
        refresh()
        target.set(LABELS["whpx"])
        refresh()
        assert network.get()=="off" and "без сети" in button.cget("text")
        assert panel.get()=="120" and str(panel.cget("state"))=="readonly"
        assert str(graphics.cget("state"))=="disabled"
        preferred.update(width="2244",panel_hz="240",fps="144")
        refresh()
        assert str(pcores.cget("state"))=="normal"
        assert str(graphics.cget("state"))=="normal"
        assert panel.get()=="240" and fps.get()==preferred["fps"]
        preferred.update(fps="180")
        refresh()
        assert panel.get()=="240" and fps.get()=="180"
        assert "только в меню" in skip.cget("text")
        preferred.update(width="1496",cores="5")
        refresh()
        assert cores.get()=="5"
        assert width.get()=="1496" and panel.get()=="240" and fps.get()=="180"
        assert str(selection.cget("state"))=="disabled"
        preferred.update(fps="120")
        refresh()
        assert str(selection.cget("state"))=="readonly"
        preferred.update(width="2992")
        refresh()
        assert width.get()=="2992" and panel.get()=="120" and fps.get()=="120"
        assert "только в меню" not in skip.cget("text")
        target.set(LABELS["armwide"])
        refresh()
        assert cores.get()=="6"
        assert str(pcores.cget("state"))=="disabled"
        assert panel.get()=="75"
        preferred.update(width="1496",panel_hz="60")
        refresh()
        assert panel.get()=="60" and str(panel.cget("state"))=="readonly"
        preferred["width"]="1122"
        refresh()
        assert panel.get()=="75" and str(panel.cget("state"))=="disabled"
        reveal()
        reveal()
        print("UI initialized",root.winfo_reqwidth(),root.winfo_reqheight(),flush=True)
        root.after(100,close)
    root.after(100,poll)
    root.mainloop()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--headless",action="store_true")
    frames=parser.add_mutually_exclusive_group()
    frames.add_argument("--motion",action="store_true")
    frames.add_argument("--native-frames",action="store_true")
    parser.add_argument("--check-ui",action="store_true")
    parser.add_argument("--target",choices=list(LABELS),default="scope")
    parser.add_argument("--address",default="127.0.0.1")
    parser.add_argument("--codec",default="hevc")
    parser.add_argument("--width",type=int,default=1496)
    parser.add_argument("--fps",type=int,default=120)
    parser.add_argument("--rate",type=int,default=18)
    parser.add_argument("--seconds",type=int,default=0)
    parser.add_argument("--mute",action="store_true")
    parser.add_argument("--usb",action="store_true")
    network=parser.add_mutually_exclusive_group()
    network.add_argument("--online",action="store_true",help="Allow a filtered game network test without a personal account")
    network.add_argument("--internet",action="store_true",help="Allow public IPv4 Internet on all ports for the entire game VM")
    parser.add_argument("--cores",type=int,choices=core_choices("whpx"),default=6)
    parser.add_argument("--performance-cores",action="store_true",help="Prefer performance cores for WHPX on hybrid CPUs")
    parser.add_argument("--virgl-poll",action="store_true",help="Poll VirGL during high refresh WHPX play with diagnostics")
    parser.add_argument("--move-hz",type=int,choices=MOVE_RATES,default=0,help="Limit only MOVE samples sent to Android (0 = all)")
    parser.add_argument("--changes",action="store_true",help="Omit repeated frames on GPU. At 240 Hz in-game, only in idle menus with diagnostics.")
    parser.add_argument("--panel-hz",type=int,choices=(60,75,120,240),default=75,help="Guest screen timing, separate from stream FPS")
    parser.add_argument("--saved",action="store_true",help="Keep a separate writable game profile")
    parser.add_argument("--temporary",action="store_true",help="Local CLI session with a disposable pairing key")
    args=parser.parse_args()
    if args.internet and not args.headless:
        parser.error("--internet requires --headless. In the GUI select the network mode before starting.")
    if args.temporary and (not args.headless or args.usb or args.address!="127.0.0.1"):
        parser.error("--temporary requires --headless on loopback without USB")
    if args.headless:
        stop=threading.Event()
        import signal
        signal.signal(signal.SIGINT,lambda *_:stop.set())
        settings=Settings(args.address,args.target,args.codec,args.width,args.fps,args.rate,not args.mute,args.usb,
                          cores=args.cores,saved=args.saved,move_hz=args.move_hz,changes=args.changes,panel_hz=args.panel_hz,
                          performance_cores=args.performance_cores,virgl_poll=args.virgl_poll,motion=args.motion,
                          native_frames=args.native_frames)
        select_network(settings,"internet" if args.internet else "game" if args.online else "off")
        run(settings,stop,duration=args.seconds,temporary=args.temporary)
    else:
        gui(args.check_ui)


if __name__=="__main__":
    if getattr(sys,"frozen",False):
        (LOCAL/"logs").mkdir(exist_ok=True,parents=True)
        sys.stderr=sys.stdout=(LOCAL/"logs/desktop.log").open("a",encoding="utf-8",buffering=1)
    try:
        main()
    except Exception:
        if not getattr(sys,"frozen",False) or "--headless" not in sys.argv:
            raise
        traceback.print_exc()
        sys.exit(1)
