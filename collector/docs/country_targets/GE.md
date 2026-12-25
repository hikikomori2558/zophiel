# Грузия (GE)

Дата проверки: 2026-07-14. Профили: `config/regional_sources/ge.json`.

| Вектор | Официальный источник | Состояние |
| --- | --- | --- |
| Компании/недвижимость | [National Agency of Public Registry](https://www.napr.gov.ge/en) | `source_only` |
| Судебные решения | [Common Courts](https://www.ecd.court.ge/Decision) | `manual` |
| Закупки/OCDS | [State Procurement Agency](https://www.procurement.gov.ge/en), [open data portal](https://opendata.spa.ge/) | `source_only` |
| Декларации должностных лиц | [declaration.gov.ge](https://declaration.gov.ge/) | `source_only`, повторная owner/API-проверка |

NAPR подтверждает публичность зарегистрированных сведений и документов, но
для массового сбора нужен официальный API/export и условия использования.
OCDS-направление прагматично реализовать через Kingfisher после проверки
живого endpoint, а не писать собственный нормализатор OCDS в worker.

Грузинский оригинал, personal number/company ID, кадастровый номер и даты не
транслитерируются на этапе acquisition. Projector downstream выбирает схемы и
хранит оригинал рядом с нормализованным значением.

