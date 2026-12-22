# StepStat Local

Локальное веб-приложение для просмотра статистики курсов Stepik: фильтрация, сортировка, поиск, статистика покупок.

## Возможности

- Список всех курсов с подпиской (5 000+)
- Фильтры: платные/бесплатные, купленные, в архиве, в избранном, по языку
- Сортировка по дате создания, обновления, прогрессу, сумме покупки и др.
- Поиск по названию, описанию и автору
- Статистика покупок: потрачено, экономия, промокоды
- Прогресс прохождения каждого курса
- Синхронизация данных со Stepik одной кнопкой
- In-memory кэш: фильтрация 5 000 курсов без перечтения файла

## Быстрый старт

### 1. Получить OAuth2-ключи Stepik

Зарегистрировать приложение на [stepik.org/oauth2/applications](https://stepik.org/oauth2/applications/), тип — **Authorization Code**.  
`Redirect URI`: `http://localhost:8000/callback`

### 2. Создать `.env`

```bash
cp .env.example .env
```

Заполнить `CLIENT_ID` и `CLIENT_SECRET` из зарегистрированного приложения.

### 3. Установить зависимости

```bash
python -m venv .venv
.venv\Scripts\activate      # Windows
pip install -r requirements.txt
```

### 4. Запустить сервер

```bash
python app.py
```

Или через uvicorn напрямую:

```bash
uvicorn app:app --host 0.0.0.0 --port 8002
```

Открыть в браузере: [http://localhost:8002](http://localhost:8002)

### 5. Синхронизировать курсы

Нажать кнопку **Синхронизировать** в интерфейсе.  
При первом запуске откроется браузер для авторизации через Stepik OAuth2.  
Данные сохраняются в `my_courses.json` (~65 МБ для 5 000+ курсов).

## Структура проекта

```
app.py              — FastAPI-приложение (маршруты, фильтрация, кэш)
stepik_debug.py     — синхронизация данных со Stepik API (OAuth2, batch-загрузка)
templates/
  index.html        — интерфейс (Tailwind CSS)
requirements.txt    — зависимости Python
.env.example        — шаблон переменных окружения
my_courses.json     — локальная база курсов (генерируется при синхронизации)
```

## Данные, создаваемые при синхронизации

| Файл | Содержимое |
|---|---|
| `my_courses.json` | все курсы с прогрессом и данными о покупке |
| `my_subscriptions.json` | подписки (кэш, TTL не ограничен) |
| `my_payments.json` | платежи (всегда обновляется) |
| `stepik_token.json` | OAuth2-токен |
| `missing_courses.json` | ID курсов, не вернувшихся от API |

## Переменные окружения

| Переменная | Описание |
|---|---|
| `CLIENT_ID` | OAuth2 Client ID приложения Stepik |
| `CLIENT_SECRET` | OAuth2 Client Secret приложения Stepik |

## Управление сервером (PowerShell)

После изменения кода сервер нужно перезапустить вручную.

### Запустить сервер в фоне

```powershell
Start-Process -FilePath ".venv\Scripts\python.exe" -ArgumentList "-m uvicorn app:app --host 0.0.0.0 --port 8002" -RedirectStandardOutput "server.out" -RedirectStandardError "server.err" -NoNewWindow
```

Логи пишутся в `server.out` (запросы) и `server.err` (ошибки/старт).

### Перезапустить сервер

**Шаг 1.** Узнать PID процесса, занимающего порт 8002:

```powershell
Get-NetTCPConnection -LocalPort 8002 | Select-Object -ExpandProperty OwningProcess
```

**Шаг 2.** Остановить процесс (подставить PID из шага 1):

```powershell
Stop-Process -Id <PID> -Force
```

**Шаг 3.** Запустить снова (команда из раздела выше).

### Проверить, что сервер поднялся

```powershell
Get-Content server.err -Tail 5
```

Должно быть: `Application startup complete.`

## Известные особенности браузера

### Фильтры не применяются после «Сбросить всё»

**Симптом:** нажимаешь «Сбросить всё», затем один фильтр — результаты не меняются.  
**Причина:** браузер восстанавливает страницу из bfcache (back/forward cache) вместо нового запроса.

**Решение:** нажать `Ctrl+F5` (или `Ctrl+Shift+R`) один раз — это очищает bfcache и загружает свежую страницу. После этого проблема не возникает.

> Начиная с версии приложения, где кнопка «Сбросить всё» генерирует уникальный URL (`?_r=timestamp`), это поведение устранено — `Ctrl+F5` больше не требуется.

## Требования

- Python 3.14+
- Windows (пути и запись файлов оптимизированы под Windows)
