# Казахстан (KZ)

Дата проверки: 2026-07-14. Исполняемый профиль: `config/regional_sources/kz.json`.

## Решение

Первым активным источником выбран официальный набор регистрационных данных
юридических лиц на портале открытых данных. Госзакупки, KGD API и Smart Bridge
оставлены `source_only`: они полезнее через официально выданные интеграционные
доступы и отдельные адаптеры, чем через автоматизацию веб-форм.

| Вектор | Источник | Состояние | Причина/реализация |
| --- | --- | --- | --- |
| БИН и юридические лица | [Набор `gbd_ul`](https://data.egov.kz/datasets/view?index=gbd_ul), [API v4](https://data.egov.kz/pages/samples), [meta/fields](https://data.egov.kz/meta/gbd_ul/v1) | `active` | GET JSON, точный dataset/version и подтвержденное поле `bin`, API key из env, только безопасно сформированный запрос по 12-значному БИН. |
| Госзакупки | [OWS v3](https://goszakup.gov.kz/ru/developer/ows_v3) | `source_only` | Официальные Bearer/GraphQL/POST-контракты требуют dedicated adapter и выданного токена. |
| Налоговые статусы | [Каталог API KGD](https://portal.kgd.gov.kz/ru/pages/api-services) | `source_only` | Каждый сервис активируется отдельно после фиксации схемы, лимитов и прав. |
| Межведомственные сведения | [Smart Bridge](https://sb.egov.kz/) | `source_only` | Только согласованная интеграция; портал не является публичной базой для batch-сбора. |
| Судебные сведения | [Судебный кабинет / Torelik](https://office.sud.kz/) | `manual` | Интерактивный доступ и персональные данные; нужен официальный интерфейс и purpose binding. |
| Кадастр | Официальные услуги eGov/правообладателя реестра | `manual` | Не утверждён публичный массовый API и право повторного использования. |

## Цели и курсоры

- `kz_legal_entities_open_data`: вход — БИН `^\d{12}$`; wire-параметр
  `source` строится каталогом, произвольный Elasticsearch DSL от задачи запрещён.
- В ответе сохраняются оригинальные казахские/русские значения и возможные
  дубли. Worker не исправляет актуальность и не объединяет записи.
- ИИН относится к персональным данным: массовый перебор и нецелевой person search
  не включены.

Пример:

```json
{
  "target_url": "https://data.egov.kz/api/v4/gbd_ul/v1",
  "parser_type": "regional_source",
  "tenant_id": "tenant-kz",
  "payload": {
    "source_id": "kz_legal_entities_open_data",
    "query": {"bin": "123456789012"}
  }
}
```

Секрет `KZ_OPEN_DATA_API_KEY` задаётся окружением worker-а и никогда не
попадает в задачу, observation, artifact или лог.

## Передача в слой сущностей

Projector должен выбрать схему `Company/Organization` только по явному mapping
`kz.data-egov.gbd-ul/v1`, извлечь стабильный source record ID и уже downstream
валидировать БИН. ФИО руководителя остаётся отдельным утверждением с provenance,
а не доказательством владения.

## Что отклонено из прежнего документа

Не подтверждены и не используются придуманные ArcGIS/REST endpoints, скрытые
AJAX-методы Torelik, обход CAPTCHA, массовый перебор ИИН и сторонние утечки.
