# Узбекистан (UZ)

Дата проверки: 2026-07-14. Профили: `config/regional_sources/uz.json`.

## Проверенные направления

| Вектор | Официальный источник | Состояние |
| --- | --- | --- |
| Открытые наборы | [data.egov.uz](https://data.egov.uz/eng) | `source_only` |
| Госуслуги/проверки | [my.gov.uz](https://my.gov.uz/en/) | `manual`, authorized session |
| Закупки | [Правительственная страница](https://gov.uz/ru/pages/davlat_xaridlari), [xarid.uzex.uz](https://xarid.uzex.uz/) | `source_only` |
| Корпоративные раскрытия | [openinfo.uz](https://openinfo.uz/en) | `source_only` |

Старый hostname `dxarid.uzex.uz` не закреплён как цель: актуальные
правительственные документы ссылаются на `xarid.uzex.uz`, а центральный портал
консолидирует несколько операторов. Для каждого оператора нужен свой versioned
profile.

`my.gov.uz` содержит identity-bound услуги, поэтому его нельзя использовать как
публичный batch API. Активировать следует сначала отдельный web service набора
на open-data портале после проверки точного endpoint, документации и лицензии.

СТИР/ИНН, PINFL, названия на узбекском/русском и судебные/закупочные статусы
нормализуются downstream. Worker лишь декодирует заявленный формат и сохраняет
artifact/provenance.

