# robloxSC — AI Chat + прокси-сервер

- `docs/index.html` — приложение (GitHub Pages).
- `server.py` — прокси на Python (Render). Нужен, когда сайт с ИИ не пускает запросы из браузера (ошибка «Load failed» / CORS).
- `render.yaml` — настройки Render.

## 1. Приложение на GitHub Pages
Settings → Pages → Source: Deploy from a branch → Branch `main`, папка `/docs` → Save.
Адрес: `https://<ваш-логин>.github.io/robloxSC/`

## 2. Прокси на Render
1. render.com → New → Blueprint → выбрать репозиторий `robloxSC` (Render прочитает `render.yaml`).
2. После создания открыть сервис → Environment: запомнить `PROXY_TOKEN` (создаётся сам) и при необходимости изменить `ALLOWED_HOSTS` (список сайтов через запятую; сейчас `tooken.club,anymodel.org`).
3. Адрес сервиса будет вида `https://robloxsc-proxy.onrender.com`. Проверка: открыть его в браузере — должно быть «AI Chat proxy: работает».

## 3. Подключить в приложении
Настройки → Модель → «Прокси» → вписать:

    https://robloxsc-proxy.onrender.com/p?t=ВАШ_PROXY_TOKEN&u={url}

Адрес API: `https://tooken.club/v1` (адрес API, а не кабинета). Затем «Проверить подключение».

Бесплатный Render засыпает через 15 минут простоя: первый запрос после паузы идёт ~30–60 секунд.

## 4. MCP-сервер GitHub (`/mcp`)
Тот же сервис отвечает как MCP-сервер (Streamable HTTP) с инструментами: список репозиториев, файлы, чтение, коммит, запуски Actions, лог сборки, ручной запуск workflow.

1. Render → сервис → Environment → добавить `GITHUB_TOKEN` (токен GitHub, права repo и workflow). `PROXY_TOKEN` уже есть.
2. В клиенте MCP (например 9brains → Integration hinzufügen → Manueller MCP-Server):
   - URL: `https://robloxsc.onrender.com/mcp?t=ВАШ_PROXY_TOKEN`
   - либо URL без `?t=` и заголовок `Authorization: Bearer ВАШ_PROXY_TOKEN`
   - транспорт: Streamable HTTP

## 5. 3D Agent (`docs/3d.html`) — сервис `robloxsc-3d` (Blender + ИИ-3D)
Отдельный Docker-сервис: тот же `server.py` + Blender 4.2 (`Dockerfile`), адреса `/3d/...` (`gen3d.py`, `blender_job.py`).

1. render.com → New → Blueprint → репозиторий `robloxSC` (или Blueprints → Sync) — Render создаст `robloxsc-3d` из `render.yaml`.
   Без Blueprint: New → Web Service → репозиторий → Language: **Docker** → Instance: Free → в Environment добавить `PROXY_TOKEN` (тот же, что у прокси).
2. Первая сборка 5–10 минут (скачивается Blender). Проверка: `https://robloxsc-3d.onrender.com/3d/health` → `"blender": "4.2.3"`.
3. ИИ-генерация (необязательно): Environment → `MESHY_API_KEY` (meshy.ai → API Keys) и/или `TRIPO_API_KEY`.
   Без ключей работает движок «Blender + ИИ»: ИИ из чата пишет скрипт, Blender собирает модель.
4. В 3D Agent → ⚙ → адрес `https://robloxsc-3d.onrender.com` → Проверить → Сохранить.

## 6. ai-pro-1 — свой ИИ в 3D Agent
В 3D Agent в списке моделей первым стоит **ai-pro-1 · мой ИИ**. Он разговаривает и проектирует модели из деталей
в своём формате AP1 (`docs/ai-pro-1/FORMAT.md`), сам их проверяет и отправляет в Blender (`ap1_geom.py`, op `ap1`) за ZIP.
- **Свой мозг (по умолчанию, 🧠)** — работает прямо в браузере, без чужого ИИ и без токенов: понимает просьбу, находит похожий
  эталон в библиотеке (31 модель) или среди 👍-моделей, правит его по словам («ствол золотой», «без прицела», «в 2 раза больше»,
  «low-poly», «ещё вариант») и собирает. Предмет, которого он не знает, он честно называет «не знаю» и предлагает ближайший.
- «Учитель» (⚙ → «Мозг ai-pro-1») — необязательно: любая модель из слотов чата, подключается только для новых предметов
  (тратит её токены) и сама становится запасным мозгом, если у основного кончились токены.
- Учится на библиотеке `docs/ai-pro-1/library.json`, на моделях с 👍 и на замечаниях 👎 (память хранится на устройстве).
- ⚙ → «Датасет (JSONL)» — выгрузка примеров для дообучения своей модели и будущего API.
- **Цельная модель.** Детали не остаются набором кубов и цилиндров: в превью они сливаются в один меш, а Blender объединяет их
  Boolean-union'ом в один объект без внутренних поверхностей и проверяет габариты/объём. Если слияние не удалось
  (Blender упал, форма «поплыла», дольше 4 минут) — отдаёт склейку деталей и пишет об этом в заметке задачи.
  После обновления кода на Render нажмите Manual Deploy у сервиса 3D.
- **Детализация и LOD.** В ⚙ → ai-pro-1 выбирается детализация (мин / стандарт / высокая / макс) и нужны ли LOD в ZIP. В просьбе:
  «high-poly», «low-poly», «до 5000 треугольников». На карточке модели кнопки «Мин … Макс, LOD1–3» показывают уровни во вьюпорте.
  В ZIP — `model_LOD0…3.glb/.fbx`. Подробности — `docs/ai-pro-1/FORMAT.md`.
