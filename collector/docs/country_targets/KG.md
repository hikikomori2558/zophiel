# Кыргызстан (KG)

Дата проверки: 2026-07-14. Профили: `config/regional_sources/kg.json`.

## Проверенные направления

| Вектор | Источник | Состояние |
| --- | --- | --- |
| Юридические лица | [register.minjust.gov.kg](https://register.minjust.gov.kg/) | `source_only` |
| Открытые данные | [data.gov.kg](https://data.gov.kg/), [CKAN API](https://data.gov.kg/api/3/action/status_show) | `active` только `package_show` metadata |
| Закупки | [Единая платформа](https://zakupki.gov.kg/), [старый публичный портал](https://zakupki.gov.kg/popp/view/order/list.xhtml) | `source_only` |
| Судебные акты | [Digital Justice](https://portal.sot.kg/ru/grsa) | `manual` |
| Osoo.kg | [коммерческий агрегатор](https://www.osoo.kg/) | `quarantined`, licensed review |

В 2026 году закупки мигрируют между старым, новым и отдельным порталом
госпредприятий. Нельзя объединять их HTML как один источник: версия портала и
source record ID входят в provenance. Судебный портал отмечен beta и отделяет
акты до 2022 года.

CKAN 2.11 API и точный public `package_show` воспроизведены 2026-07-14. Активный
профиль получает только manifest одного явно указанного dataset ID; скачивание
ресурсов требует отдельного dataset-specific профиля с checksum и лимитами.
Следующий приоритет — официальный export закупок. Osoo.kg не
подменяет Минюст и требует лицензионной/коррекционной политики.

ИНН, регистрационные номера, ФИО и декларации нормализуются только downstream.
