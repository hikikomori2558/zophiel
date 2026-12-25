# Украина (UA)

Дата проверки: 2026-07-14. Исполняемый профиль: `config/regional_sources/ua.json`.

## Решение

Активированы три опубликованных машинных контракта: открытый API деклараций
НАЗК, метаданные CKAN `data.gov.ua` и инкрементальный feed Prozorro. E-Data,
судебные дампы и реестр должников остаются разными source families и не
смешиваются одним универсальным HTML-парсером.

| Вектор | Источник | Состояние | Причина/реализация |
| --- | --- | --- | --- |
| Декларации/публичные должностные лица | [Открытый API НАЗК](https://public.nazk.gov.ua/public_api) | `active` | JSON `/v2/documents/list`, документированные фильтры и пагинация 1..100. |
| Каталог открытых наборов | [data.gov.ua API](https://data.gov.ua/faq/13) | `active` | Только `package_show`; скачивание каждого resource требует отдельного профиля. |
| Госзакупки | [Prozorro OpenProcurement](https://prozorro.gov.ua/openprocurement), [feed](https://prozorro-api-docs.readthedocs.io/en/latest/basic-actions/feed.html) | `active` | Cursor `next_page.offset`; произвольный `next_page.uri` не исполняется. |
| Казначейские проводки | [E-Data Spending](https://spending.gov.ua/new/) | `source_only` | Точный текущий API-контракт не удалось воспроизводимо подтвердить. |
| Судебные решения | [Открытые наборы ДСА](https://dsa.court.gov.ua/dsa/inshe/oddata/7636/) | `source_only` | Большие ZIP/RTF/PDF требуют resumable bulk worker, checksum и decompression limits. |
| Должники Минюста | [Єдиний реєстр боржників](https://erb.minjust.gov.ua/) | `manual` | Интерактивный поиск и персональные данные. |

## Активные задания

`ua_nazk_declarations` разрешает только описанные НАЗК параметры: текстовый
запрос 3..255, ID декларанта, типы, год, страницу и 8-значный ЄДРПОУ места
работы. `full_search` не может быть передан без allowlist-значения `0/1`.

`ua_prozorro_tender_feed` начинает без cursor или получает только проверенный
`offset` формата feed. Worker сохраняет ответ `{data,next_page,prev_page}` как
source-native JSON. Планировщик создаёт следующую задачу из `next_page.offset`,
но не нормализует заказчиков и не переходит по присланному URL.

`ua_data_gov_dataset_metadata` получает метаданные одного dataset ID. URL
ресурса из метаданных считается данными, а не автоматически доверенным target.

## Чувствительность и downstream

Декларации публичны, но содержат персональные сведения, поэтому observation
имеет `restricted` и retention 30 дней. Projector обязан отдельно сопоставлять
`PublicOfficial`, `Person`, `Organization` и `Document`, сохраняя document ID,
source URL и дату. ЄДРПОУ, КАТОТТГ, даты и ФИО нормализуются только там.

## Что не делаем

Не разбираем внутренние AJAX endpoints, не обходим ограничения реестра
должников, не загружаем многогигабайтные судебные архивы через generic worker и
не считаем сторонние зеркала/Telegram-дампы первичными реестрами.

