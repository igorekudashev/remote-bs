# Android с полной эмуляцией ARM64 на Windows

Цель этой серии — проверить загрузку и запуск версии 70.888 без преобразования ARM-библиотек в x86 внутри Android. Трансляция инструкций остаётся в QEMU для всей системы. На i9-13900K ARM64-гость не может использовать WHPX для прямого исполнения. [Google описывает ограничение по архитектуре](https://developer.android.com/studio/run/emulator-acceleration) и [экспериментальный режим TCG](https://developer.android.com/studio/run/emulator-commandline). Это диагностический путь. Для проекта с целью 120 FPS он потребует отдельной проверки скорости.

## Что удалось загрузить

В [сводке](../results/arm64-boot.json) собраны наблюдения до запуска приложения. Опыт, в котором не загрузился Android, не засчитывается как попытка запуска игры. Проверки проводились без редактирования ядра, ramdisk или кода Android. Проверки подписи и целостности игры не изменялись.

| Конфигурация | Наблюдение |
|---|---|
| Android 14 Google APIs ARM64, SDK Emulator 37.3.10, ranchu | Плата не предоставляет шину PCI для virtio-snd-pci. Проверка другого виртуального звукового устройства HDA дала ту же ошибку |
| Тот же образ и SDK, плата virt, 4 vCPU | Ядро 6.1 запускает init, затем фиксирует kernel panic с выходом 0x0b. Воспроизведено с 4096 и 2560 МиБ, с Cortex-A57 и max. При отдельных стартах с 1 vCPU QEMU завершался раньше ядра |
| Android 12L, чистый AOSP, SDK Emulator, virt, 4 vCPU | Ядро загружается. Системная служба keystore2 многократно завершается с сигналом 11. Проверены Cortex-A57 и max |
| Android 14 Google APIs ARM64, независимый QEMU 11.1.94, virt, 4 vCPU | Монтируется /data, стартуют Zygote и ADB. SurfaceFlinger перезапускается. В журнале Android отказ связи с vsock и goldfish_pipe, затем RenderEngine не получает подходящую конфигурацию EGL |

В последнем опыте QEMU получил kernel-ranchu, исходный ramdisk с bootconfig от SDK, диски vendor, encrypt, userdata, cache, system через virtio-blk-device с временными изменениями, virtio-gpu-pci, две консоли и отключённую сеть. Стандартный QEMU не предоставляет используемый образом Google канал к графической подсистеме эмулятора. Журналы хранятся в `.local/logs/virt-arm64-os-*`. Исходные команды для SDK собраны в [guest.py](../tools/guest.py). Параметр `--image arm34` выбирает Android 14 ARM64, `--image arm32api` — Android **API 32** ARM64.

## Альтернативная плата VirtIO

Для независимой проверки выбран [community-релиз jqssun v2026.11.29](https://github.com/jqssun/android-lineage-qemu/releases/tag/v2026.11.29) для [устройства virtio_arm64only](https://github.com/LineageOS/android_device_virt_virtio_arm64only). Из архива берутся только диски и переменные UEFI. [Команда запуска](../tools/lineage_run.py) основана на [документации сборки](https://github.com/jqssun/android-lineage-qemu#development). Архив проверяется по SHA-256, опубликованной GitHub для этого файла. Сама сборка не является официальным релизом для Pixel. Проверка хеша не заменяет аудит программ внутри образа.

Используется Windows-сборка QEMU из [инструкции подготовки](bliss.md). Для ARM64 дополнительно нужны qemu-system-aarch64.exe и share/edk2-aarch64-code.fd из того же архива. Память 6144 МиБ, 4 vCPU, TCG, virtio-gpu-pci, диски в режиме snapshot. Сетевой режим QEMU restrict=on, IPv6 выключен, единственное перенаправление — с 127.0.0.1:5656 в гостевой ADB. Сервер ADB слушает локальный порт 5053. Физические USB-устройства и каталоги Windows гостю не предоставляются. Управление консолью служит только для начальной настройки до вызова установки и запуска игры.

В двух холодных загрузках системный процесс Zygote перезапускался около 139-й секунды по времени ядра. Во второй загрузке флаг `sys.boot_completed` установился на 288,51 с. Этот флаг сам по себе не означает готовность интерфейса к вводу. В первой загрузке ADB показал состояние `device`, но Android закрывал обычную команду `shell` ещё на экране приветствия. Попытка не включена в число запусков игры.

## Результаты игры и контрольных тестов

В [двух запусках](../results/android-lineage24-arm64-virtio-launcher-pixel.json) установлены пять проверенных APK, совпадающих с установленными на телефоне. Игра открылась, оба процесса оставались живы в конце наблюдения длительностью не менее 90 секунд. Обе попытки показали 40% и запрос разрешения на уведомления. Во второй попытке Android также выдал ANR по тайм-ауту обработки ввода. После выбора ожидания в системном диалоге и отклонения уведомлений появилась штатная ошибка сети на 50%. Скриншот находится в локальном каталоге опыта `.local/logs/android-lineage24-arm64-virtio-launcher-pixel-20261216-220526/loading.png`. Проверки до меню, боя или игрового сервера не было.

| Наблюдение | Число показов | Интервал наблюдения, с | FPS | P50, мс | P99, мс |
|---|---:|---:|---:|---:|---:|
| Игровой слой, запуск 1 | 105 | 67,836 | 1,53 | 453,43 | 6055,01 |
| Игровой слой, запуск 2 | 103 | 69,164 | 1,47 | 507,33 | 3747,31 |
| Выборка после системных диалогов | 42 | 23,391 | 1,75 | 466,42 | 4627,23 |
| Простая сцена GLES | 468 | 70,115 | 6,66 | 148,38 | 176,84 |

[Метки игрового слоя](../results/lineage-frames.csv) сведены [скриптом](../tools/surface_report.py) в [JSON](../results/lineage-frames.json). В первых двух строках объединены перекрывающиеся окна SurfaceFlinger выбранного SurfaceView, без дублей. Третья строка отражает последнее отдельное окно второго запуска. Интервалы в часах гостя. Их нельзя использовать для оценки FPS в бою. На прогон [контрольного приложения](../results/control-lineage24-arm64.json) пришлась параллельная загрузка второй ВМ. Графический стек ANGLE GLES 3.1 использовал SwiftShader Vulkan 1.3. [Тест BRK](../results/armfault-lineage24-arm64.json) зарегистрировал SIGTRAP, код 1. На [других конфигурациях](compatibility.md) сигналы для такой же инструкции отличались. Причина завершения самой игры при использовании нативных мостов остаётся неизвестной.

При запуске 640 × 360 с флагами `--virgl --small --profile --test info` ядро зарегистрировало +virgl, инициализация выбрала Mesa без Venus. В QEMU повторялась ошибка `0x1203` на команде `0x103`. По [номерам VirtIO GPU](https://github.com/torvalds/linux/blob/master/include/uapi/linux/virtio_gpu.h) это неверный идентификатор ресурса при SET_SCANOUT. Позднее снимок QMP завершился с `no surface`. Флаг завершения загрузки появился около 194-й секунды. Подтверждения ускоренного рендеринга из игры этот опыт не дал.

## Аппаратная графика на том же профиле

После настройки ВМ повторно проверены снимки с тем же игровым пакетом и включённым VirGL. Системное изображение удалось получить обычным Android screencap. Для обоих вариантов `virtio-gpu-gl-pci` SurfaceFlinger указал Mesa 26.2.3, ANGLE, RTX 4080 и OpenGL ES **2.0**. Манифест игры требует ES **3.0**. В потоке OpenGL игры зарегистрирован SIGABRT. Причина abort в журнале не раскрыта. Отдельная NativeActivity в обоих случаях не получила оконную конфигурацию ES 3 на eglChooseConfig, а Vulkan перечислил ноль устройств.

| Параметр QEMU | Старт игры | Контрольное приложение |
|---|---|---|
| egl-headless,gl=es | [SIGABRT через 10179 мс](../results/lineage-profile-virgl-720.json) | [EGL, 0 кадров](../results/failed-control-lineage-profile-virgl-720.json) |
| egl-headless,gl=on | [SIGABRT через 10271 мс](../results/lineage-profile-gl-720.json) | [EGL, 0 кадров](../results/failed-control-lineage-profile-gl-720.json) |

Два дополнительных опыта с графикой прерваны до старта игры. При выборе Vulkan для ANGLE процесс QEMU завершился с кодом 0xc0000005 до подключения QMP. Комбинация `hostmem=1G,blob=on,venus=on` из [документации VirtIO GPU](https://www.qemu.org/docs/master/system/devices/virtio/virtio-gpu.html) не прошла инициализацию. Сборка virglrenderer сообщила об отсутствии поддержки render server. [Отдельный порт Venus на Windows](https://github.com/awemorris/virglrenderer) требует соответствующей сборки гипервизора и графической библиотеки. Совместимость с используемым Android не проверена. Даже успешный проброс Vulkan сам по себе не даёт аппаратного исполнения ARM64 на процессоре Intel.

Для перепроверки на уже подготовленном и остановленном профиле доступны команды. Каждая создаёт временные слои записи поверх локального профиля. При `--graphics` дополнительно запускается собственный ARM64 APK. Результаты замера графики в `results` обновляются.

```powershell
python tools/profile_probe.py --virgl --seconds 115 --graphics
python tools/profile_probe.py --variant gl --seconds 95 --graphics
python tools/profile_probe.py --small --seconds 110 --graphics
```

## Ускоренный профиль для Windows

Опыт 17 декабря дал рабочий вариант графики. Чтобы отделить возможности библиотеки Windows от ограничений в госте, [проверка EGL](../tools/host_egl.py) создаёт настоящий pbuffer GLES 3. На этом ПК штатный ANGLE из поставки QEMU возвращает GLES 3.0 и для D3D11, и для OpenGL. Выбор пути внутри QEMU оказался существенным. Через Windows OpenGL и SDL гость видит Mesa VirGL, **OpenGL ES 3.2 и GeForce RTX 4080**. Устройство Vulkan в этом режиме отсутствует. Процессор продолжает выполнять ARM64 через многопоточный TCG.

| Режим | Кадры в статистике игрового слоя | averageFPS Android | Простая сцена GLES, averageFPS | Состояние |
|---|---:|---:|---:|---|
| [SwiftShader 640 × 360](../results/lineage-profile-cpu-360.json) | 101 | 4,283 | 20,360 | Загрузка и запрос на уведомления |
| [VirGL через ANGLE OpenGL 1280 × 720](../results/lineage-profile-angle-gl-720.json) | 368 | 24,300 | 55,311 | Загрузка, уведомления и тайм-аут ввода |
| [VirGL через SDL 1280 × 720](../results/lineage-profile-sdl-720.json) | 108 | 31,943 | 73,001 | Загрузка, уведомления и тайм-аут ввода |
| [SDL, 1496 × 672, 8 vCPU, HEVC](../results/stream/game-wgc-hevc-1496-120.json) | 2227 | 32,788 | — | Самостоятельный переход к ошибке сети на 50% |
| [SDL, 1496 × 672, 4 vCPU, HEVC](../results/stream/game-wgc-4-hevc-1496-120.json) | 2686 | 36,600 | — | Самостоятельный переход к ошибке сети на 50% |
| [SDL, 1496 × 672, 4 vCPU Cortex-A76, HEVC](../results/stream/game-wgc-a76-hevc-1496-120.json) | 1460 | 23,100 | — | Диалог Android о зависании на 40%, под ним позднее видно 50% |

Здесь показано поле averageFPS из [timestats SurfaceFlinger](../results/arm64-timestats.json). Скрипт [layer_stats.py](../tools/layer_stats.py) читает слой SurfaceView игры с суффиксом BLAST и слой собственного NativeActivity в отдельных опытах. Для широкого режима на восьми vCPU границы корзин P50, P90, P95 и P99 равны 19, 31, 42 и 300 мс. По гистограмме нельзя восстановить точные времена отдельных кадров или разрывы более секунды. Время статических диалогов в этот показатель не входит как полный интервал опыта. Это исключает прямое сравнение с FPS за весь сеанс.

При использовании модели Cortex-A76 загрузка гостя заняла 114,9 с, система сообщила о зависании игры. Времена P50 / P90 / P95 / P99 по верхним границам корзин SurfaceFlinger составили 26 / 34 / 58 / 1000 мс. Замена модели не улучшила результат. В поставляемом профиле оставлена модель max с четырьмя виртуальными ядрами. В тесте на Cortex-A76 диалог Android не закрывался, сравнение не отделяет влияние диалога от производительности CPU.

В первых трёх строках брались также отдельные окна --latency. [Для 360p](../results/lineage-360-frames.json) непрерывно зафиксировано 103 показа за 28,94 с, или 3,53 FPS. В [ANGLE](../results/lineage-angle-gl-frames.json) между окнами пропущены данные. Для [SDL](../results/lineage-sdl-frames.json) непрерывные метки охватили 2,72 с. Скрипт контрольной сцены отказался выводить непрерывную частоту при пропусках опроса. Для неё в таблице приведены только показания системного счётчика. Сравнение не изолирует влияние выбора графического драйвера, фоновой нагрузки, разрешения и числа ядер.

В первом опыте на 360p проверка началась до завершения системной анимации загрузки, pidof не вернул ожидаемый процесс, контроль также не получил кадры. Остановку самой игры эти данные не доказывают. Проверка повторена после ожидания рабочего окна, в таблице указан повтор. В подготовленном режиме QEMU использует одноразовые слои над сохранённым диском. Внутри этих слоёв при запуске стриминга отклоняются уведомления игры через диспетчер разрешений Android. Вход в учётные записи, изменение APK или системных проверок не выполняются.

### Частота виртуального дисплея

В [данных DisplayManager](../results/display-arm64-1496.txt) у 1496 × 672 доступен единственный режим с частотой 74,99973 Гц. В этом профиле запрос 120 Гц в приложении Android не даёт 120 разных кадров в секунду. Частота захвата окна в Windows около 165 Гц, клиент при этом может получать поток 120 кадров/с с повторами.

В исходном коде [VirtIO GPU](https://github.com/qemu/qemu/blob/master/hw/display/virtio-gpu-base.c) частота берётся из настроек вывода. [Генератор EDID](https://github.com/qemu/qemu/blob/master/hw/display/edid-generate.c) использует 75000 мГц при отсутствии значения. В справке установленной сборки для `virtio-gpu-gl-pci` есть xres и yres, параметра частоты нет. Интерфейс [GTK](https://github.com/qemu/qemu/blob/master/ui/gtk.c) поддерживает передачу частоты монитора. Оба опыта с GTK и VirGL, с обычным контекстом и с `GDK_GL=legacy`, закончились выходом QEMU 0xC0000005 до загрузки Android. В обоих журналах есть сообщение об отсутствии поддержки DMABUF. Оно не доказывает причину падения. Сервер использует SDL. Выбор GTK доступен только в исследовательском сценарии `stream/check_arm.py --gtk --scope`.

Повторить опыты можно из PowerShell. Команды запускать последовательно на свободном профиле.

```powershell
python tools/host_egl.py
python tools/host_egl.py gl
python tools/profile_probe.py --variant angle-gl --graphics --seconds 105
python tools/profile_probe.py --variant sdl --graphics --seconds 105
python stream/check_arm.py --window --width 1496 --cores 8 --fps 120 --seconds 91
python stream/check_arm.py --window --width 1496 --cores 4 --fps 120 --seconds 91
python stream/check_arm.py --window --width 1496 --cores 4 --fps 120 --seconds 91 --cpu cortex-a76
```

[Результаты передачи и устройство захвата](streaming.md) описывают расход времени отдельно для игры, Windows и декодера.

## Как повторить

На этом ПК образ уже распакован. Для новой установки понадобятся `platform-tools`, `build-tools` и Java для проверки подписей. Получить их можно по [основной инструкции](../README.md). Файлы QEMU можно извлечь отдельно, без Bliss OS. Нужен 7-Zip с поддержкой NSIS. Данный сценарий не запускает установщик Windows. Он рассчитан на свежий каталог без ранее распакованных файлов. Все команды выполнять из корня проекта в PowerShell.

```powershell
$ErrorActionPreference = 'Stop'
$sevenZip = (Get-Command 7z.exe -CommandType Application).Source
New-Item -ItemType Directory -Force .local/bliss,.local/lineage | Out-Null
$package = '.local/bliss/qemu-package.exe'
curl.exe -q -fsSL --proto '=https' --proto-redir '=https' -o $package https://qemu.weilnetz.de/w64/qemu-w64-setup-20261213.exe
if ($LASTEXITCODE -ne 0) { throw 'QEMU download failed' }
$hash = 'ab1bfb3038718415ca20fe1243ed5af6cd5aabd9a20884af003a2398361ce57a238e05377b80a1b0e077886bb26d8dbd162f40b9bd582b0c3b0f2b8cbca73bee'
if ((Get-FileHash -LiteralPath $package -Algorithm SHA512).Hash -ne $hash) { throw 'QEMU hash mismatch' }
& $sevenZip x $package '-o.local\bliss\qemu' -aos -bb0 'qemu-system-aarch64.exe' 'qemu-img.exe' '*.dll' 'share\*.bin' 'share\*.rom' 'share\edk2-aarch64-code.fd' 'share\keymaps\*' 'COPYING*' 'LICENSE*'
if ($LASTEXITCODE -ne 0) { throw 'QEMU extraction failed' }
curl.exe -q -fsSL --proto '=https' --proto-redir '=https' -o .local/lineage/arm64.zip https://github.com/jqssun/android-lineage-qemu/releases/download/v2026.11.29/UTM-VM-lineage-24.0-20261129-jqssun-virtio_arm64only.zip
if ($LASTEXITCODE -ne 0) { throw 'Image download failed' }
python tools/lineage_run.py --test prepare
```

Запуск на подготовленном стенде с одним исходным APKM в корне проекта. Образы дисков доступны только для чтения через временные слои записи. Настройка гостевой системы после её выключения не сохраняется.

```powershell
python -u tools/lineage_run.py --test game --runs 2 --seconds 90 --diagnostics
```

В строке `Logs` печатается каталог текущего опыта. В нём обновляется снимок `boot.png`. После загрузки вручную пройти мастер LineageOS без переноса данных, входа в аккаунт и передачи статистики. Для управления только в ходе настройки вписать в `setup.txt` в этом же каталоге одну команду. Сценарий читает и удаляет этот файл. Для передачи штатных команд используйте [настройки разработчика](https://developer.android.com/studio/debug/dev-options) самой ВМ. Перейдите к номеру сборки в сведениях об устройстве, нажмите семь раз и включите USB debugging в параметрах разработчика. В этой сборке Android доступность транспорта ADB до окончания настройки не гарантирует доступ к shell. [AOSP описывает ограниченный режим во время начальной настройки](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/main/docs/dev/adb_tradeinmode.md). Причину закрытия shell в первом опыте точно не устанавливали. Например, во второй консоли PowerShell, пока запущен один стенд LineageOS, выбрать его каталог и запросить снимок.

```powershell
$run = Get-ChildItem .local/logs/android-lineage* -Directory | Sort-Object Name | Select-Object -Last 1
$inbox = Join-Path $run.FullName 'setup.txt'
Set-Content -LiteralPath $inbox -Value 'screen' -Encoding utf8 -NoNewline
```

| Содержимое файла | Действие при настройке ВМ |
|---|---|
| `x y` | Однократное нажатие в координатах снимка 1280 × 720 с началом в левом верхнем углу |
| `x1 y1 x2 y2` | Перетаскивание, например прокрутка списка настроек |
| `tab`, `ret`, `esc`, `spc`, `up`, `down`, `left`, `right` | Одна клавиша |
| `screen` | Обновление снимка |
| `adb` | После настройки гостя начать подключение ADB. При запросе проверить отпечаток ключа стенда и разрешить разовое подключение в госте |
| `quit` | Прервать опыт на этапе подготовки |

В режиме установки и запуска игры чтение `setup.txt` прекращается. Обычная проверка завершает ВМ автоматически. Дополнительный флаг `--diagnostics` после теста оставляет временную ВМ для измерений на 10 минут или до появления `stop.txt` в каталоге опыта. В этот интервал, после завершения игрового процесса, можно проверить отдельно два контрольных приложения, собранных из исходников проекта. Они не требуют доступа к интернету. Если игра продолжает работать, команду запуска контролей выполнять не нужно.

```powershell
python tools/build_control.py
python tools/build_control.py --fault
python tools/lineage_run.py --test graphics --seconds 45
python tools/lineage_run.py --test signals
New-Item -ItemType File -Path (Join-Path $run.FullName 'stop.txt')
```

## Повторное использование для стриминга

Для нового профиля запускать из корня проекта `python -u stream/lineage.py`. Этот способ использует отдельные QCOW2 в `.local/lineage/profile-cpu`, с абсолютными путями к исходным дискам. Для QEMU на этом компьютере каталог `share/keymaps` взят из `.local/sdk/emulator/lib/pc-bios/keymaps`. Флаг `--profile` у диагностического сценария включает тот же механизм слоёв. Не запускать один профиль в двух ВМ одновременно. Версия UTM содержит системные компоненты с тестовыми ключами. В этом профиле не должно быть паролей и личных данных.

При подготовке следуйте инструкции мастера выше. Разрешение на отладку выдаётся только внутри локальной гостевой системы. ADB в Windows может отправить публичный ключ профиля пользователя, даже если в переменных среды указан дополнительный ключ проекта. Гостю не нужно передавать приватный ключ. При ошибке авторизации сверьте отпечаток с тем, который показывает Android. Для повторного запуска нужен сохранённый доступ к ADB внутри ВМ.

После установки исходных APK сценарий оставляет среду для испытаний. Файл `stop.txt` в текущем каталоге журналов завершает опыт, в противном случае действует тайм-аут. Кнопка запуска профиля в приложении Windows использует ранее подготовленные диски. Режимы стриминга и их ограничения описаны в [инструкции](streaming.md).
