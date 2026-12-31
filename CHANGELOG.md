# История изменений Playerok OS

## v1.1.0 — работа не только на Raspberry Pi 3

Система больше не привязана к одной плате: один и тот же код работает на
Raspberry Pi 3/4/5, Zero 2 W, Compute Module и на обычном ПК/сервере под
Debian, Ubuntu, Raspberry Pi OS или Armbian.

### Новое

- **`install.sh`** — установка на уже работающий Linux (ПК, мини-ПК, сервер,
  виртуальная машина): панель и бот в те же каталоги, что и в образе, службы
  systemd, окружения Python через `uv`. Есть `--password`, `--bot-token`,
  `--no-bot`, `--port`, `--no-services`, `--dry-run`, `--uninstall`/`--purge`.
  Сеть, DNS, VPN, firewall, hostname и пакеты системы не меняются.
- **Платформенный слой** `platform_info.py` + `playerok-platform`. Панель,
  плагины и сторож больше не знают про `eth0`/`wlan0`/`vcgencmd` напрямую:
  интерфейсы, модель, архитектура, датчик температуры и флаги питания
  определяются сами. В `/api/status` добавлен блок `platform`.
- **Лицензии на ПК**: ID устройства берётся из DMI/SMBIOS (UUID изделия, затем
  серийный номер платы), поэтому переживает переустановку системы. На
  Raspberry Pi алгоритм прежний — серийный номер SoC.
- **Требования плагинов**: поле `requires` в манифесте проверяется по железу
  (`wifi`, `ethernet`, `raspberry_pi`, `vcgencmd`, `network_manager`).
  «Режим роутера» не включится на машине без Wi-Fi и объяснит причину.

### Переносимость

- Имена сетевых интерфейсов определяются автоматически (eth0/wlan0 на Pi,
  enp3s0/wlp2s0 на ПК) — в панели, режиме роутера, точке доступа и `sysctl`.
- Резервная точка доступа и настройка Wi-Fi пропускаются, если адаптера нет.
- Telegram-сторож: температура через thermal_zone/hwmon, `vcgencmd` только на
  Pi, вместо «Raspberry Pi» — имя устройства (ПК, ВМ, модель Pi).
- `playerok-firstrun` определяет загрузочный раздел (`/boot/firmware` или
  `/boot`), не падает без пользователя `pi` и без Wi-Fi.

### Сборка и установщик

- Образ: `playerok-os-pi-arm64-v<версия>.img.xz` — один для всех 64-битных Pi.
- **Образ для ПК**: `playerok-os-pc-amd64-v<версия>.img.xz` на базе Debian 13
  (UEFI и BIOS): NetworkManager вместо systemd-networkd, служба
  `playerok-growroot` расширяет корень на весь носитель.
- `build/build.sh`: параметр `TARGET=pi|pc`, разделы определяются по типу ФС
  (Pi: boot+root, Debian: BIOS boot + EFI + root), qcow2 → raw, cloudflared и
  uv выбираются по архитектуре, qemu используется только при несовпадении
  архитектур хоста и образа.
- **GitHub Actions** (`.github/workflows/build-images.yml`): сборка `pi` на
  родном `ubuntu-24.04-arm`, `pc` на `ubuntu-latest`, публикация релиза с
  обоими образами, `SHA256SUMS` и `BUILD-INFO-*.txt`.
- В образ добавлены `platform_info.py` и `playerok-platform`, сборка проверяет
  их наличие и компиляцию.
- Windows-установщик и его тексты больше не утверждают «только Pi 3»
  (Raspberry Pi 3/4/5; для ПК — образ `pc` или `install.sh`).
- Тесты переносимости: `tools/test_platform.py` (Pi 3, Pi 5, ПК Dell, ВМ KVM,
  стабильность ID и определение `tampered`), `tools/test_hub_api.py` (API панели
  на фальшивом ПК).

## v1.0.1 — консолидированная сборка на базе 1.0

В одну версию собрано всё, без чего система глючила или ломалась, плюс два новых
механизма. Публичные релизы v1.0–v1.3 не перезаписываются.

### Критичные исправления (перенесены из v1.0 сборки 2, v1.1–v1.3)

- Логин-цикл панели при неверных часах на Pi 3: cookie без срока жизни,
  `systemd-timesyncd` включён, установлен `fake-hwclock`.
- Оболочка `pi` — `/bin/bash`; отключены и замаскированы `userconfig` и cloud-init.
- Вход после смены пароля, пустой пароль заблокирован.
- Wi-Fi-вкладка и конфликт точки доступа с автоподключением домашней сети.
- Первичная настройка `playerok-firstrun`, режим роутера, фикс прав `/etc/motd`.
- `cloudflared` и служба `playerok-cloudflared` теперь входят в образ.
- `playerok-tunnel-guard` + таймер каждые 90 секунд: сам перезапускает истёкший
  quick tunnel и обновляет `/etc/playerok-tunnel.url`.

### Новое

- **Новый интерфейс** (Telegram × Apple) из `playerok-hub-ui`: панель + бот в ядре,
  остальное — отдельные плагины с динамическими вкладками.
- **Плагины**: `files`, `code`, `tunnel`, `router`, `watchdog` (по умолчанию выключены),
  установка ZIP, включение/выключение/удаление, API `/api/plugin/<id>/`,
  страницы `/plugin/<id>/`, данные в `/etc/playerok-hub/plugin-data/<id>/`.
- **Лицензии**: офлайн, AES-256-GCM + Ed25519, привязка к ID устройства.
  Панель: установка `.license`; CLI `playerok-plugin license`; выпуск —
  `Playerok Plugin Studio` (Electron) и `tools/issue_license.py`.
- **Плагины**: вкладка «Плагины» — установка ZIP, включение/выключение/удаление;
  пример `example-hello`; ядро без плагинов = панель + бот.
- **Личный номер устройства**: `playerok-device-id`, номер вида
  `№ 48219375 · PLK-AB12-CD34`, выводится из серийного номера платы,
  сохраняется в `/etc/playerok-os/device.json`, показывается в панели и в
  `PLAYEROK-PASSWORD.txt`.

### Сборка

- `VERSION` = `1.0.1`, образ `playerok-os-pi3-arm64-v1.0.1.img.xz`.
- В образ не попадают личные данные, номер устройства и состояние плагинов.
