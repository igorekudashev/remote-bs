# Подготовка отдельного стенда Bliss OS

На этом ПК все файлы уже находятся в `.local/bliss`. Для проверки достаточно выполнить `python tools/bliss_run.py --test info` из корня проекта. Сценарий ожидает локальный SDK с platform-tools, Windows Hypervisor Platform и достаточно свободной памяти под ВМ на 12 ГиБ. Сценарии AVD и Bliss можно запускать по очереди.

Для нового стенда использованы следующие источники.

| Компонент | Источник и проверка |
|---|---|
| Bliss-v15.9.2-x86_64-OFFICIAL-foss-20241011.iso | [Каталог выпуска](https://sourceforge.net/projects/blissos-x86/files/Official/BlissOS15/FOSS/Generic/), размер 2 019 557 376 байт. Контрольная сумма SHA-256 закреплена в [bliss_run.py](../tools/bliss_run.py) |
| qemu-w64-setup-20261213.exe | [Загрузки QEMU](https://www.qemu.org/download/) и [каталог Windows-сборок Stefan Weil](https://qemu.weilnetz.de/w64/). Размер 199 235 296 байт. Проверка SHA-512 до распаковки. Версия извлечённого EXE 11.1.94, v11.2.0-rc4-12141-g2c859dc401 |
| Распаковка | Штатный tar.exe и уже имеющийся 7-Zip с чтением NSIS. На тестовой машине использован 7z.exe 22.01 из каталога NVIDIA App. Установка NVIDIA App не требуется |

Перед загрузкой ознакомьтесь с [лицензированием Bliss OS](https://blissos.org/licensing.html). Это архивный образ с проприетарным ARM-мостом, без гарантий обновлений. Не используйте его для личных аккаунтов и сетевых служб. Стенд не распространяет ISO, компоненты Google или игру.

## Новая копия проекта

Команды ниже предназначены для нового каталога, где ещё нет `.local/bliss`. Требуется доступный в PATH `7z.exe`. Если он уже установлен в другом месте, задайте полный путь к нему в переменной `$sevenZip`. Пакет Windows используется как архив. Его установщик запускать не нужно.

```powershell
$ErrorActionPreference = 'Stop'
$sevenZip = (Get-Command 7z.exe -CommandType Application).Source
$base = Join-Path (Get-Location) '.local\bliss'
if (Test-Path -LiteralPath $base) { throw 'Directory already exists' }
New-Item -ItemType Directory -Path $base | Out-Null
$iso = Join-Path $base 'bliss15.iso'
$package = Join-Path $base 'qemu-package.exe'
$qemu = Join-Path $base 'qemu'

curl.exe -q -fsSL --proto '=https' --proto-redir '=https' --retry 3 -o $iso 'https://downloads.sourceforge.net/project/blissos-x86/Official/BlissOS15/FOSS/Generic/Bliss-v15.9.2-x86_64-OFFICIAL-foss-20241011.iso'
if ($LASTEXITCODE -ne 0) { throw 'ISO download failed' }
if ((Get-FileHash -LiteralPath $iso -Algorithm SHA256).Hash -ne '686d53f5f270ac2924430a88f9fb94085936a45fcff849044fade792fa39739b') { throw 'ISO hash mismatch' }

curl.exe -q -fsSL --proto '=https' --proto-redir '=https' --retry 3 -o $package 'https://qemu.weilnetz.de/w64/qemu-w64-setup-20261213.exe'
if ($LASTEXITCODE -ne 0) { throw 'QEMU download failed' }
if ((Get-FileHash -LiteralPath $package -Algorithm SHA512).Hash -ne 'ab1bfb3038718415ca20fe1243ed5af6cd5aabd9a20884af003a2398361ce57a238e05377b80a1b0e077886bb26d8dbd162f40b9bd582b0c3b0f2b8cbca73bee') { throw 'QEMU hash mismatch' }

& $sevenZip x $package "-o$qemu" -aos -bb0 'qemu-system-x86_64.exe' '*.dll' 'share\*.bin' 'share\*.rom' 'COPYING*' 'LICENSE*'
if ($LASTEXITCODE -ne 0) { throw 'QEMU extraction failed' }
tar.exe -xf $iso -C $base kernel initrd.img
if ($LASTEXITCODE -ne 0) { throw 'Live boot file extraction failed' }
python tools/bliss_run.py --test info
```

[Режим Live](https://docs.blissos.org/installation/install-in-a-virtual-machine/) использует оригинальные файлы ядра и initrd. В параметрах загрузки взята запись livem из isolinux/isolinux.cfg на DVD с выводом диагностики на виртуальную последовательную консоль. Не нужно монтировать диск в Windows, менять загрузчик, настраивать мост в локальную сеть или добавлять устройства USB.

Проверенные варианты и их ограничения приведены в [журнале совместимости](compatibility.md). В Windows 10 QEMU выдавал предупреждения WHPX о performance monitoring и записи регистра 00002095. Они сохраняются в qemu.txt. ВМ загружалась и завершалась по QMP. Причина предупреждений отдельно не исследовалась.
