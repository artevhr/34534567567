# 🚴 Велотрекер — Telegram Bot

GPS-трекер велопоездок прямо в Telegram.

## Возможности

- 📍 Отслеживание живой геолокации в реальном времени
- 📊 Скорость (текущая / средняя / максимальная), дистанция, время
- 🗺 Карта маршрута на выходе (OpenStreetMap + staticmap)
- 📋 История всех поездок с деталями
- 🏆 Общая статистика (км, часы, рекорды)
- 🎛 Управление только кнопками — никаких команд

## Стек

| Библиотека | Зачем |
|---|---|
| `python-telegram-bot` 21 | Telegram Bot API |
| `staticmap` | Рендер маршрута на OSM-тайлах |
| `Pillow` | Зависимость staticmap |
| `sqlite3` | История поездок (встроен в Python) |

## Быстрый старт (локально)

```bash
git clone <repo>
cd velotreker
pip install -r requirements.txt

export BOT_TOKEN="ваш_токен"
python bot.py
```

## Деплой на Railway

1. Залей репозиторий на GitHub
2. Новый проект на Railway → Deploy from GitHub
3. Добавь переменную окружения:
   ```
   BOT_TOKEN = <токен от @BotFather>
   ```
4. Опционально:
   ```
   DB_PATH = /data/rides.db   # если подключишь Volume
   ```
5. Railway сам подхватит `Procfile` / `railway.toml`

### Постоянное хранение БД (рекомендуется)

В Railway: **Add Volume** → смонтируй в `/data` → установи `DB_PATH=/data/rides.db`

Без Volume база сбрасывается при каждом редеплое.

## Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `BOT_TOKEN` | — | Токен бота (обязательно) |
| `DB_PATH` | `rides.db` | Путь к SQLite-базе |

## Схема БД

```sql
CREATE TABLE rides (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    started_at   TEXT,
    ended_at     TEXT,
    distance_km  REAL,
    duration_sec INTEGER,
    max_speed    REAL,
    avg_speed    REAL,
    points       TEXT    -- JSON: [[lat, lon, ts, speed_kmh], ...]
);
```

## Как работает трекинг

1. Пользователь нажимает **Начать поездку**
2. Бот отправляет клавиатуру с кнопкой «Поделиться геолокацией»
3. Пользователь выбирает **Транслировать** (живая геолокация, до 8 часов)
4. Telegram присылает обновления местоположения → бот редактирует сообщение со статистикой
5. Нажатие **Завершить** → бот рисует карту, считает итоги, сохраняет в БД

## Заметки

- Скорость берётся из поля `location.speed` (м/с → км/ч). Если Telegram его не отдаёт — считается через хаверсин между соседними точками
- Карта рендерится через `staticmap` на тайлах OpenStreetMap. Требуется интернет с Railway
- Зелёная точка на карте — старт, красная — финиш
