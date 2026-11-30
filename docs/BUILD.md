# Сборка образа

## Требования

- Windows 10/11 + WSL2 + Ubuntu.
- ~10 ГБ свободного места, интернет.
- Запуск от root в WSL.

## Команда

```bash
wsl -u root -e bash "/mnt/c/path/to/playerok-os/build/build.sh"
```

Сборка занимает примерно 30–60 минут. Результат:

```
output/playerok-os-pi3-arm64-v<версия>.img.xz
output/BUILD-INFO.txt
```

## Параметры

| Переменная | По умолчанию | Описание |
|---|---|---|
| `OS_VERSION` | из `VERSION` | версия образа и имя файла |
| `PLAYEROK_PASSWORD` | — | пароль панели/SSH (иначе создаётся при первом запуске) |
| `BOT_BACKUP` | — | приватная сборка: каталог с `bot_settings/` и `bot_data/` |
| `IMG_URL` | Raspberry Pi OS Lite Trixie | базовый образ |
| `GROW` | `3G` | расширение root-раздела |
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
- В образе есть `/etc/playerok-os-version`.
- `systemctl is-enabled playerok-firstrun` — enabled.
- `systemctl is-enabled playerok-router` — только для v1.2+.

## Установщик

См. `installer/README.md`. Установщик собирается отдельно под каждую версию и
скачивает образ из релиза с тем же тегом.
