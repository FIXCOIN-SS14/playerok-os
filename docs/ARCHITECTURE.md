# Архитектура Playerok OS

## Общая схема

```
Устройство: Raspberry Pi 3/4/5, Zero 2 W, CM  |  ПК/сервер/ВМ (amd64, arm64, armhf)
└── Raspberry Pi OS Lite (Trixie, arm64)      └── Debian / Ubuntu / Armbian
    ├── /opt/playerok-hub            веб-панель (FastAPI + uvicorn, порт 80)
    │   └── platform_info.py         единственный модуль, знающий про железо
    ├── /root/playerokuniversal      Telegram-бот Playerok Universal (Python 3.12, venv)
    ├── /usr/local/bin/
    │   ├── pluniversal              управление ботом
    │   ├── playerok-firstrun        первичная настройка (образ)
    │   ├── playerok-netcheck        резервная точка доступа
    │   ├── playerok-hotspot         создание точки доступа
    │   ├── playerok-platform        сведения о железе для скриптов и плагинов
    │   └── playerok-routerd         режим роутера по кабелю (v1.2+)
    ├── /etc/playerok-hub/           pass, secret, .firstrun-done, plugin-data
    ├── /etc/playerok-router/        ssid, pass (настройки точки доступа)
    ├── /etc/playerok-os/            device.json (номер устройства)
    ├── /etc/playerok-os-version     версия ОС
    └── /boot/firmware/              FAT32-раздел загрузки (только образ Pi)
        ├── playerok-profile.json    профиль от установщика (удаляется при первом запуске)
        └── PLAYEROK-PASSWORD.txt    пароль при генерации на устройстве
```

## Платформенный слой

`build/hub/platform_info.py` — единственное место, где система знает, на чём
она запущена. Модуль использует только стандартную библиотеку и никогда не
бросает исключений:

| Что определяет | Как |
|---|---|
| семейство (`pi` / `pc` / `vm`) | `/proc/device-tree/model`, DMI/SMBIOS, признаки виртуализации |
| модель и имя | «Raspberry Pi 5 Model B», «Dell Inc. OptiPlex 7090», «Виртуальная машина» |
| архитектура | `platform.machine()` → arm64 / amd64 / armhf |
| сетевые интерфейсы | `/sys/class/net`, `/sys/class/net/*/wireless` (wlan0 и wlp2s0 равнозначны) |
| температура | `thermal_zone*`, `hwmon`, `vcgencmd measure_temp` (только Pi) |
| питание/перегрев | `vcgencmd get_throttled`; на ПК — пусто |
| режим роутера | нужен Wi-Fi **и** отдельный Ethernet |

Модуль импортируют панель (`app.py`), система плагинов (`plugin_system.py`,
проверка `requires`), плагин роутера и Telegram-сторож. Скрипты overlay
вызывают обёртку `playerok-platform` (`--wifi-iface`, `--eth-iface`,
`--router-capable`, `--json`). Благодаря этому нет жёстких `eth0`/`wlan0`.

Имя сетевого интерфейса определяет железо, а не версия ОС: на Raspberry Pi это
`eth0`/`wlan0`, на ПК — `enp3s0`/`wlp2s0` и подобные.

## Разделы носителя

| Образ | Разделы |
|---|---|
| Raspberry Pi | `p1` FAT32 (boot, `/boot/firmware`) + `p2` ext4 (root) |
| ПК (Debian) | `p1` BIOS boot + `p2` EFI (FAT, `/boot/efi`) + `p3` ext4 (root) |

`build.sh` не полагается на номера: boot — раздел с FAT, root — самый большой
ext4. Образ расширяет корневой раздел при сборке (`GROW`, по умолчанию 3 ГБ для
Pi и 2 ГБ для ПК).

На ПК корень при первом запуске дополнительно расширяется на весь носитель:
служба `playerok-growroot` вызывает `growpart` + `resize2fs` один раз
(маркер `/var/lib/playerok-growroot.done`).

Сетью на ПК управляет NetworkManager (как на Pi); `systemd-networkd` и
cloud-init в образе замаскированы, иначе адрес по DHCP не выдаётся.


## Первый запуск

1. systemd запускает `playerok-firstrun` (oneshot) до панели, бота и резервной
   точки доступа. На системах, установленных через `install.sh`, служба уже
   выключена: настройку выполнил установщик.
2. Служба читает профиль с загрузочного раздела (`/boot/firmware` или `/boot`).
3. Задаёт пароль панели (`/etc/playerok-hub/pass`, 600) и пользователя `pi`,
   если он есть.
4. Подключает Wi-Fi через NetworkManager (если указан и адаптер есть).
5. Записывает токен Telegram и параметры прокси в конфиг бота.
6. Удаляет профиль, создаёт `/etc/playerok-hub/.firstrun-done`.
7. Без профиля генерирует случайный пароль и пишет `PLAYEROK-PASSWORD.txt`.
8. Далее запускаются `playerok-hub`, `playerok-netcheck` и `playerokuniversal`.

Если Wi-Fi есть, а сети и кабеля нет, `playerok-netcheck` примерно через
1,5 минуты поднимает точку доступа `PlayerokOS` для настройки.

## Сетевые режимы

### Обычный режим

- Wi-Fi-адаптер (если есть) — клиент домашней Wi-Fi-сети.
- Панель доступна по адресу в этой сети (`playerok-os.local` или IP).
- Бот работает.

### Резервная точка доступа

- Есть Wi-Fi-адаптер, но нет ни Wi-Fi, ни кабеля с интернетом.
- `playerok-netcheck` (после проверки `playerok-platform --wifi-iface`)
  вызывает `playerok-hotspot`: через NetworkManager создаётся подключение
  `PlayerokOS` (`ipv4.method shared`), панель — `http://10.42.0.1`.
- На машинах без Wi-Fi шаг пропускается.

### Режим роутера (v1.2+)

- Проводной интерфейс получает адрес по DHCP и маршрут по умолчанию.
- `playerok-routerd` с задержкой 10 секунд:
  - останавливает `playerok-watchdog` и `playerokuniversal`;
  - выключает автоподключение и клиентское Wi-Fi-подключение;
  - создаёт точку доступа `PlayerokOS`;
  - пишет `/run/playerok-router/mode` = `router`.
- Панель на `/` отдаёт `static/router.html`.
- NAT и DHCP — NetworkManager (`ipv4.method shared`), `ip_forward=1`.
- При потере кабеля (15 секунд) точка доступа выключается, Wi-Fi-клиент
  восстанавливается, бот и сторож запускаются обратно.
- Служба запускается только если `playerok-platform --router-capable` = 1;
  панель дополнительно проверяет требования манифеста (`requires`).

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

`build/build.sh` (root; WSL2 + Ubuntu, обычный Linux или GitHub Actions):

1. выбор платформы: `TARGET=pi` (Raspberry Pi OS Lite arm64) или `TARGET=pc`
   (Debian 13 genericcloud amd64);
2. проверка инструментов; qemu-user — только если хост не совпадает с образом;
3. скачивание/кэширование базового образа, проверка sha256 (Pi);
4. распаковка (xz или qcow2 → raw), расширение раздела, монтирование;
5. установка пакетов через chroot (на ПК — NetworkManager вместо networkd);
6. копирование бота, панели (`platform_info.py` в том числе) и окружений Python;
7. overlay: скрипты, systemd-сервисы, sysctl; для ПК — `overlay-pc/`
   (`playerok-growroot`);
8. первичная настройка и системная конфигурация;
9. проверка образа, чистка, сжатие xz.

Результат: `output/playerok-os-<target>-<arch>-v<версия>.img.xz` и
`BUILD-INFO.txt`. Один образ `pi` подходит для всех 64-битных Raspberry Pi.

В GitHub Actions (`.github/workflows/build-images.yml`) `pi` собирается на
родном `ubuntu-24.04-arm`, `pc` — на `ubuntu-latest`; релиз `v<версия>`
получает оба образа, `SHA256SUMS` и `BUILD-INFO-*.txt`.


## Установка на существующую систему

`install.sh` собирает ту же раскладку (`/opt/playerok-hub`,
`/root/playerokuniversal`, `/usr/local/bin`, systemd), но без образа и chroot:

1. определяет дистрибутив и архитектуру, проверяет зависимости;
2. копирует панель, плагины, overlay и исходники бота;
3. создаёт venv через `uv` (Python 3.12) и ставит зависимости;
4. пишет конфиг (`secret`, `pass`, `license_pepper`, версию) и номер устройства;
5. включает `playerok-hub` и `playerokuniversal`, резервную точку доступа —
   только при наличии Wi-Fi и NetworkManager;
6. `--uninstall`/`--purge` убирают службы и файлы, не трогая пакеты системы.

Такой же путь используется на ПК, серверах и в виртуальных машинах. Тесты
переносимости (модели Pi 3/5, ПК Dell, ВМ KVM) — `tools/test_platform.py`.
