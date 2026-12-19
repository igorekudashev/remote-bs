# Проверка запуска Brawl Stars 70.888

16 декабря 2026 г. · Windows 10 Pro, i9-13900K, RTX 4080 · [Параметры ПК](../results/host.json)

## Что установлено

В первой серии выполнена 21 команда запуска игры. Ни разу не появилось интерактивное меню. В это число входят [первые 11 попыток](../README.md#первая-серия-на-android-emulator) и 10 из таблицы ниже. Повторные старты процесса, инициированные системой после сбоя, входят в ту же попытку. Замерять FPS игры и строить стриминг с таким источником преждевременно. В [следующей серии](pixel.md) проведена проверка с физическим Pixel и точно тем же набором файлов на ПК. Отдельно проверена [полная эмуляция ARM64](arm64.md).

Версия 70.888 аварийно завершается и на стандартном Android Emulator, и на QEMU с другой ОС и другим механизмом выполнения ARM. Проверены только указанные комбинации в изоляции от интернета. Работа на других эмуляторах, причина отказа и влияние отсутствия сети остаются открытыми вопросами. Вход в аккаунт и изменения кода, подписей или проверок игры не проводились.

| Среда | Что проверяли | До первого сбоя, мс | Событие |
|---|---|---:|---|
| [Android 14 Google APIs](../results/android-34-host-vk-launcher.json) | MAIN/LAUNCHER вместо указания только компонента | 1392 / 1167 | `tlb.O` |
| [Android 14 Google Play](../results/android-play34-host-vk-launcher.json) | Сборка user, NDK translation 0.2.3 | 1117 / 1156 | `tlb.O` |
| [Android 17 Google Play](../results/android-play37-host-vk-launcher.json) | Сборка user, Berberis 16.0.0 по журналу | 1179 / 1185 | `tlb.O` |
| [Bliss OS 15, ARM64](../results/android-bliss15-virtio-launcher.json) | Android 12L, Houdini 12.0.0a_z.38818.m | 437 / 347 | `SIGSEGV`, SEGV_MAPERR |
| [Bliss OS 15, ARMv7](../results/android-bliss15-virtio-launcher-armeabi-v7a.json) | Та же ОС, Houdini 12.0.0a_y.38818.m | 1095 / 1050 | `tlb.O` |

Время отсчитывается от первого `am_proc_start` в журнале Android до первого `FATAL EXCEPTION` либо `Fatal signal` того же PID. Класс исключения взят из `am_crash`. На Bliss ARM64 Android успел создать 14 и 13 процессов за два окна наблюдения. При каждом новом `am_proc_start` в JSON отсчёт начинается с нуля. Для сравнения использован первый процесс каждой попытки. В отчёте ARM64 события восстановлены из исходных журналов после добавления разбора нативных сигналов. Состояние `process_absent` отражает последнюю выборку PID и само по себе не исключает дальнейший автоматический перезапуск. Виртуальная машина после опыта выключена.

Для [ARM64](../results/package.json) и [ARMv7](../results/package-armeabi-v7a.json) использованы разные подписанные части одного исходного APKM. Пять других APK совпадают побайтно. В каждой архитектуре проверены заголовки 15 ELF. Package Manager подтвердил выбранный ABI и versionCode 70888. Вариант ARMv7 использован только для сравнения на Bliss OS. Основной путь проекта остаётся 64-битным.

## Гипотезы и контрольные опыты

**Способ запуска и образ Android.** Явная передача действия MAIN и категории LAUNCHER не устранила сбой. Оба образа Google Play во время работы показали `user/release-keys`. [Google описывает подпись этих образов](https://developer.android.com/studio/run/managing-avds). Статические фрагменты [build.prop](../results/stock-image-abi.json) и [данных API 37](../results/api37-abi.json) полезны для выбора ABI, но их значения тегов отличались от `getprop` запущенной системы. В архиве API 37 с суффиксом r08 внутренний source.properties указывает Pkg.Revision=7. Архив закреплён по размеру и хешу в [sdk.py](../tools/sdk.py).

**ARM64 и сигналы.** В 17 запусках на Android Emulator зарегистрировано `Undefined instruction 0xd4200020` перед Java-исключением. Медиана времени до исключения 1171 мс, диапазон 1111–1392 мс. В журнале с PID игры не было строки `Fatal signal` в этих 17 запусках. Для независимой проверки создано [одноразовое приложение](../tools/control/fault.c) без разрешения INTERNET. Оно выполняет одну операцию за запуск, не устанавливает обработчиков и не взаимодействует с игрой. В [коде ядра Android для AArch64](https://android.googlesource.com/kernel/common/+/88745071d321b99ae785efdca49c1e4d972fb6df/arch/arm64/kernel/debug-monitors.c#326) штатная обработка пользовательского BRK без сработавшего перехватчика ведёт к SIGTRAP. На физическом Pixel этот контроль не проводился.

| Среда | Явный вызов `raise(SIGTRAP)` | Инструкция `BRK #1` |
|---|---|---|
| [Google APIs 14](../results/armfault-34.json) | SIGTRAP | SIGILL |
| [Google APIs 16](../results/armfault-36.json) | SIGTRAP | SIGILL |
| [Google Play 14](../results/armfault-play34.json) | SIGTRAP | SIGILL |
| [Google Play 17](../results/armfault-play37.json) | SIGTRAP | SIGILL |
| [Bliss OS 15](../results/armfault-bliss15.json) | SIGTRAP | SIGSEGV |

На Houdini сообщение libc для ARM64-теста BRK и первого аварийного процесса игры содержит одинаковые SIGSEGV, SEGV_MAPERR и адрес 0xdead0000. Это наблюдение о двух журналах. По нему нельзя установить, какую инструкцию исполняла игра в момент сбоя. Кроме того, ARMv7-клиент получает такое же Java-исключение, как ARM64-клиент на Android Emulator. Версия о единственной причине в обработке одной инструкции AArch64 недостаточна. Доказательств срабатывания конкретной защиты нет.

## Разделение графики и совместимости

На [Android 14 Google Play](../results/control-play34.json) собственный ARM64-тест увидел RTX 4080, GLES 3.1 и Vulkan 1.3. Частота по меткам SurfaceFlinger составила 119,61 кадра/с при 2244 × 1008 за 15,543 с. P99 интервала составил 11,63 мс, самый длинный интервал 34,30 мс. [Исходные метки](../results/control-play34.csv) позволяют повторить расчёт. Эта сцена существенно проще игры.

На Bliss сравнивались две конфигурации одной ОС при помощи того же [приложения](../tools/control/probe.c).

- [Обычная virtio-vga](../results/control-bliss15.json) использовала llvmpipe на CPU и GLES 3.2 при 1280 × 800. Тест действительно рисовал кадры. Заявленные 74,99 Гц виртуального дисплея расходятся с частотой [меток слоя](../results/control-bliss15.csv) 86,34/с и агрегатом timestats 90,17/с. По этим значениям нельзя установить физическую частоту показа.
- [VirGL через EGL и ANGLE](../results/failed-control-bliss15-virgl.json) показал RTX 4080 в строке SurfaceFlinger и GLES 2.0. В ARM64-приложении проверка подходящей конфигурации EGL для оконной поверхности ES 3 не прошла. Приложение завершило тест до первого кадра. Обе конфигурации вернули −3 из vkCreateInstance. В одной предварительной проверке с параметрами VirGL из меню ISO QEMU также завершился с кодом 0xC0000005 при остановке. В журнале встречались ошибки VirGL 0x1203. Эти выводы ограничены проверенной сборкой.

Игра на Bliss проверялась только с обычной virtio-vga. Сравнение двух вариантов APK на одной ОС отделено от сравнения ускорителей. Изменение ОС, транслятора и графического стека одновременно не позволяет приписать разницу одному компоненту.

## Как повторить на этом ПК

Из корня проекта в PowerShell выполнять команды по одной. SDK, оба образа Google Play, тестовые APK и QEMU уже подготовлены. Для новой установки SDK после принятия [условий](https://developer.android.com/studio/terms) к [базовому набору](../README.md) добавить образы через `python tools/sdk.py --accept-sdk-license --image play34` и аналогично для `play37`. Сборка контрольных APK требует NDK.

```powershell
python tools/build_control.py
python tools/build_control.py --fault
python tools/compat.py --image 34 --launcher --runs 2
python tools/compat.py --image play34 --launcher --runs 2
python tools/compat.py --image play37 --launcher --runs 2
python tools/control_run.py --image play34 --seconds 15
python tools/fault_run.py --image play34
python tools/bliss_run.py --test info
python tools/bliss_run.py --test graphics --seconds 15
python tools/bliss_run.py --test graphics --virgl --seconds 15
python tools/bliss_run.py --test fault
python tools/bliss_run.py --test game --runs 2
python tools/bliss_run.py --test game --abi armeabi-v7a --runs 2 --seconds 12
python -m unittest discover -s tools -v
```

У `fault_run.py` также проверены ключи 34, 36 и play37. Этот тест специально вызывает завершение своего процесса в госте. Для игры код выхода 2 означает зафиксированный сбой или исчезновение процесса. При отказе графического теста до вывода кадров возвращается 1 и сохраняется отдельный отчёт с префиксом `failed-control`. Подробные журналы находятся в `.local/logs`. Игровые отчёты новых серий попадают в `results/latest`. Сырые журналы, ключи ADB, APK, SDK и образы ВМ остаются локальными.

## Изоляция Bliss OS

[Сценарий](../tools/bliss_run.py) сверяет SHA-256 ISO, ядра, initrd и EXE. Он использует WHPX, q35, 4 vCPU, 12 ГиБ ОЗУ, виртуальный DVD и временный раздел данных в памяти. Дисков хоста и общих папок нет. В отличие от авиарежима AVD здесь Android видит Ethernet, поэтому `Active default network: 100` ожидаемо. Изоляцию обеспечивает [сетевой режим QEMU](https://www.qemu.org/docs/master/system/invocation.html) с `restrict=on,ipv6=off`. Единственное явное перенаправление ведёт с 127.0.0.1:5609 на гостевой порт ADB. Для локального сервера ADB отведён порт 5051. Монитор QMP работает через стандартные потоки процесса. После каждого запуска ВМ уничтожается вместе с гостевыми данными. Физические телефоны не используются.

Для воспроизведения на другом компьютере см. [подготовку Live-образа](bliss.md). Используется [архивный выпуск](https://blissos.org/download.html), в котором [Intel Houdini является закрытым компонентом](https://docs.blissos.org/knowledgebase/frequently-asked-questions/hardware-compatibility/). Обозначение FOSS у ISO не делает все библиотеки открытыми. Сборка пригодилась для изолированного сравнения. Включение её в распространяемый продукт не предусмотрено. См. [условия Bliss OS](https://blissos.org/licensing.html) и [ограничения Supercell](https://supercell.com/en/terms-of-service/).

## Решение

Продолжение полноценной разработки зависит от воспроизводимого разрешённого запуска игры. [Сопоставление с реальным Pixel](pixel.md) проведено после этой серии. На нём игра сохранила процесс при отсутствии сети. Для возобновления разработки потребуется среда, в которой оригинальный клиент стабильно достигает меню на ПК и отображает игровой слой. Параметры стриминга пока остаются [расчётными](architecture.md).
