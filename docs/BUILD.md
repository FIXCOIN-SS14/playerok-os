# Сборка образа

Один и тот же `build/build.sh` собирает два образа:

| `TARGET` | Образ | Платформы | База |
|---|---|---|---|
| `pi` (по умолчанию) | `playerok-os-pi-arm64-v<версия>.img.xz` | Raspberry Pi 3, 3B+, 4, 5, 400, 500, Zero 2 W, CM 3/4/5 | Raspberry Pi OS Lite Trixie arm64 |
| `pc` | `playerok-os-pc-amd64-v<версия>.img.xz` | обычный ПК, мини-ПК, сервер, ВМ (UEFI и BIOS) | Debian 13 genericcloud amd64 |

Скрипт сам выбирает архитектуру, разделы (по типу ФС: FAT = boot, ext4 = root),
способ распаковки (xz или qcow2 → raw) и не запускает qemu, если хост совпадает
с образом. Для ПК дополнительно ставится NetworkManager вместо systemd-networkd
и служба `playerok-growroot` (расширение корня на весь носитель).

## Требования

- Linux с root (WSL2 + Ubuntu, обычный Debian/Ubuntu или arm64-хост для Pi).
- ~10 ГБ свободного места, интернет.
- Для `pc` — хост x86_64; для `pi` — хост arm64 (нативно) или amd64 (через qemu).

## Команда

```bash
wsl -u root -e bash "/mnt/c/path/to/playerok-os/build/build.sh"
TARGET=pc wsl -u root -e bash "/mnt/c/path/to/playerok-os/build/build.sh"
```

Сборка занимает примерно 20–60 минут. Результат:

```
output/playerok-os-pi-arm64-v<версия>.img.xz
output/playerok-os-pc-amd64-v<версия>.img.xz
output/BUILD-INFO.txt
```

## Сборка в GitHub Actions

`.github/workflows/build-images.yml` собирает оба образа и публикует релиз:

- `pi` — на `ubuntu-24.04-arm` (родная arm64, без эмуляции);
- `pc` — на `ubuntu-latest` (x86_64);
- релиз `v<версия>` получает оба `.img.xz`, `SHA256SUMS` и `BUILD-INFO-*.txt`.

Запуск: вкладка **Actions → build-images → Run workflow** (версия, публиковать
релиз) или пуш тега:

```bash
git tag v1.1.0 && git push origin v1.1.0
```

## Параметры

| Переменная | По умолчанию | Описание |
|---|---|---|
| `TARGET` | `pi` | `pi` или `pc` |
| `OS_VERSION` | из `VERSION` | версия образа и имя файла |
| `PLAYEROK_PASSWORD` | — | пароль панели/SSH (иначе создаётся при первом запуске) |
| `BOT_BACKUP` | — | приватная сборка: каталог с `bot_settings/` и `bot_data/` |
| `IMG_URL` | образ базы для `TARGET` | заменить базовый образ |
| `GROW` | `3G` (pi) / `2G` (pc) | расширение root-раздела |
| `WIFI_COUNTRY` | `RU` | регион Wi-Fi |
| `TZ_NAME` | `Europe/Moscow` | часовой пояс |
| `COMPRESS` | `1` | сжатие xz |

Публичная сборка не содержит личных данных. Не задавайте `BOT_BACKUP` и
`PLAYEROK_PASSWORD` для образов, которые публикуются.

## Особенности сборки v1.0/v1.1

В тегах v1.0 и v1.1 лежат соответствующие версии панели и overlay без режима
роутера. `build.sh` один и тот же: сервис `playerok-router` включается только
если его файлы есть в overlay. Поэтому образ нужной версии собирается из
соответствующего тега:

```bash
git checkout v1.0
wsl -u root -e bash "/mnt/c/.../playerok-os/build/build.sh"
```

## Проверка

- `BUILD-INFO.txt` содержит версию и SHA-256.
- В образе есть `/etc/playerok-os-version`, `/opt/playerok-hub/platform_info.py`
  и `/usr/local/bin/playerok-platform`.
- `playerok-platform --json` на устройстве показывает модель, архитектуру,
  интерфейсы и температуру.
- `systemctl is-enabled playerok-firstrun` — enabled.
- `systemctl is-enabled playerok-router` — только для v1.2+ и при наличии
  Wi-Fi + Ethernet (`playerok-platform --router-capable`).
- `python3 tools/test_platform.py` — тесты переносимости (Pi 3/5, ПК, ВМ).
- `python3 tools/test_hub_api.py` — API панели на фальшивом ПК (fastapi + httpx).

## Установщик

См. `installer/README.md`. Установщик собирается отдельно под каждую версию и
скачивает образ из релиза с тем же тегом.
