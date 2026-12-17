# Security Audit Report — SkillHub API

## 1. Де зберігаються секрети?
- Робочі секрети (`SECRET_KEY`, `JWT_SECRET`, `GOOGLE_CLIENT_SECRET`) зберігаються локально у файлі `.env` поза контролем Git.
- Файл `.gitignore` виключає `.env`, `.env.*` (окрім шаблону `.env.example`), `**/secrets.json`, `**/appsettings.Local.json`, `*.pfx`, `*.p12`, `*.key`.
- Перевірка `git grep -I -l -i -E 'password|secret|api.?key|token'` підтвердила відсутність робочих паролів, токенів і запасних ключів у коді репозиторію (`SkillHub/config.py` читає порожній рядок за замовчуванням).

## 2. Що станеться без ключа?
- Під час запуску `SkillHub/settings.py` викликає `AppOptions.validate()` (Fail-Fast).
- За відсутнього `SECRET_KEY`, порожнього або коротшого за 32 UTF-8 байти `JWT_SECRET`, або при `GOOGLE_ENABLED=True` без `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` сервер зупиняється з `ImproperlyConfigured` без підстановки запасного ключа.

## 3. Чи є секрети в журналах?
- Паролі, JWT, refresh-токени та секрети ніде не логуються.
- У зовнішньому клієнті `learning/exchange_rate.py` при мережевих збоях та невалідному JSON журналюється лише коротке текстове повідомлення без сирого об'єкта винятку та повного URL.
- Глобальний обробник `learning/exceptions.py` приховує внутрішні деталі `500` і помилок розбору JSON (`ParseError`).

## 4. Чи захищені важливі операції?
- `GET /auth/me` без токена повертає `401 Unauthorized` із заголовком `WWW-Authenticate: Bearer`.
- `POST /api/courses/` без ролі `Organizer`/`Admin` повертає `403 Forbidden`; редагування чужого курсу іншим організатором повертає `403 Forbidden` до зміни БД.
- Публічна реєстрація (`POST /auth/register`) завжди призначає `Attendee` та ігнорує зайві поля (`roles`, `authorities`, `createdAt`).
- Звичайні запити обмежені `1 MiB` (`413 Payload Too Large`), завантаження обкладинки — `11 MiB` (`400`), розмір файлу — до `10 MiB`.

## 5. Чи перевірені залежності?
- Встановлені пакети у `.venv`: `Django 6.1.1`, `djangorestframework 3.18.1`, `djangorestframework_simplejwt 5.5.1`, `PyJWT 2.15.1`, `drf-spectacular 0.30.0`, `django-filter 26.1`, `bcrypt 5.0.0`, `python-dotenv 1.2.3`.
- Усі основні залежності актуальних версій; відомі конфлікти залежностей відсутні (`pip check` — без зауважень). Відкритих критичних проблем не виявлено; перед розгортанням у production слід повторювати аудит пакетів після кожного оновлення.
