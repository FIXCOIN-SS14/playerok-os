# Архитектура Playerok OS

## Общая схема

```
Raspberry Pi 3
└── Raspberry Pi OS Lite (Debian 13 Trixie, arm64)
    ├── /opt/playerok-hub          веб-панель (FastAPI + uvicorn, порт 80)
    ├── /root/playerokuniversal    Telegram-бот Playerok Universal (Python 3.12, venv)
    ├── /usr/local/bin/
    │   ├── pluniversal            управление ботом
    │   ├── playerok-firstrun      первичная настройка
    │   ├── playerok-netcheck      резервная точка доступа
    │   ├── playerok-hotspot       создание точки доступа
    │   └── playerok-routerd       режим роутера по кабелю (v1.2+)
    ├── /etc/playerok-hub/         pass, secret, .firstrun-done
    ├── /etc/playerok-router/      ssid, pass (настройки точки доступа)
    ├── /etc/playerok-os-version   версия ОС
    └── /boot/firmware/            FAT32-раздел загрузки
        ├── playerok-profile.json  профиль от установщика (удаляется при первом запуске)
        └── PLAYEROK-PASSWORD.txt  пароль при генерации на устройстве
```

## Разделы носителя

| Раздел | ФС | Назначение |
|---|---|---|
| boot | FAT32 | загрузчик, ядро, профиль первичной настройки |
| root | ext4 | система, бот, панель, данные |

Образ расширяет корневой раздел при первом включении (`GROW`, по умолчанию 3 ГБ).

## Первый запуск

1. systemd запускает `playerok-firstrun` (oneshot) до панели, бота и резервной
   точки доступа.
2. Служба читает `/boot/firmware/playerok-profile.json`, если он есть.
3. Задаёт пароль панели (`/etc/playerok-hub/pass`, 600) и пользователя `pi`.
4. Подключает Wi-Fi через NetworkManager (если указан).
5. Записывает токен Telegram и параметры прокси в конфиг бота.
6. Удаляет профиль, создаёт `/etc/playerok-hub/.firstrun-done`.
7. Без профиля генерирует случайный пароль и пишет `PLAYEROK-PASSWORD.txt`.
8. Далее запускаются `playerok-hub`, `playerok-netcheck` и `playerokuniversal`.

Если Wi-Fi нет и кабель не подключён, `playerok-netcheck` примерно через
1,5 минуты поднимает точку доступа `PlayerokOS` для настройки.

## Сетевые режимы

### Обычный режим

- `wlan0` — клиент домашней Wi-Fi-сети.
- Панель доступна по адресу в этой сети (`playerok-os.local` или IP).
- Бот работает.

### Резервная точка доступа

- Нет Wi-Fi и нет кабеля с интернетом.
- `playerok-hotspot` создаёт через NetworkManager подключение `PlayerokOS`
  (`ipv4.method shared`), панель — `http://10.42.0.1`.

### Режим роутера (v1.2+)

- `eth0` получает адрес по DHCP и маршрут по умолчанию.
- `playerok-routerd` с задержкой 10 секунд:
  - останавливает `playerok-watchdog` и `playerokuniversal`;
  - выключает автоподключение и клиентское Wi-Fi-подключение;
  - создаёт точку доступа `PlayerokOS`;
  - пишет `/run/playerok-router/mode` = `router`.
- Панель на `/` отдаёт `static/router.html`.
- NAT и DHCP — NetworkManager (`ipv4.method shared`), `ip_forward=1`.
- При потере кабеля (15 секунд) точка доступа выключается, Wi-Fi-клиент
  восстанавливается, бот и сторож запускаются обратно.

## Веб-панель

`/opt/playerok-hub/app.py` — FastAPI-приложение. Основные группы API:

- `/api/login`, `/api/password` — сессия и пароль;
- `/api/status` — система и сеть;
- `/api/bot/*` — управление ботом, конфиг, логи;
- `/api/wifi/*` — сканирование, подключение, точка доступа;
- `/api/fs/*` — файловый менеджер;
- `/api/code/*` — редактор панели;
- `/api/router`, `/api/router/wifi` — страница роутера (v1.2+);
- `/ws/term` — WebSocket root-терминала.

Сессия — подписанная HMAC-cookie `pl_session`, секрет в `/etc/playerok-hub/secret`.
Пароль хранится в `/etc/playerok-hub/pass` (600).

## Бот

`/root/playerokuniversal` — исходники Playerok Universal, запуск через
`run.sh` и systemd-сервис `playerokuniversal`. Конфиг — `bot_settings/config.json`.
Если токен не задан, `run.sh` завершается с кодом 0, и бот не перезапускается.
Панель и профиль первичной настройки могут записать токен до первого старта.

## Сборка образа

`build/build.sh` (WSL2 + Ubuntu, root):

1. проверка инструментов и qemu-user для arm64;
2. скачивание/кэширование базового Raspberry Pi OS Lite;
3. распаковка, расширение раздела, монтирование;
4. установка пакетов через chroot/qemu;
5. копирование бота, панели, окружений Python;
6. overlay: скрипты, systemd-сервисы, sysctl;
7. первичная настройка и системная конфигурация;
8. проверка образа, чистка, сжатие xz.

Результат: `output/playerok-os-pi3-arm64-v<версия>.img.xz` и `BUILD-INFO.txt`.
