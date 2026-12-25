# Армения (AM)

Дата проверки: 2026-07-14. Профили: `config/regional_sources/am.json`.

## Проверенные направления

| Вектор | Официальный источник | Состояние |
| --- | --- | --- |
| Юридические лица | [e-register.am](https://www.e-register.am/), включён в [каталог e-gov](https://mx2.gov.am/en/) | `source_only` |
| Судебные дела | [DataLex](https://datalex.am/), включён в каталог e-gov | `manual` |
| Недвижимость/геоданные | [Cadastre — получение информации](https://www.cadastre.am/en/provide-information), [WMS/WFS capability](https://www.cadastre.am/en/improvement/improvement3) | `source_only`, `licensed` |
| Госзакупки | [Официальный бюллетень Минфина](https://procurement.am/en/) | `source_only` |

Публичный и стабильный machine endpoint не подтверждён, поэтому активного
worker target пока нет. Для кадастра важны регистрация, оплата и права на
повторное использование; упоминание WMS/WFS не разрешает угадывать URL сервиса.

## Реализация следующего адаптера

Приоритет — официальный экспорт юридических лиц или закупок. Dedicated adapter
должен фиксировать версию формы/экспорта, армянскую кодировку, cursor и raw
artifact. DataLex и кадастр получают отдельные retention/security mappings.
VIN-базы без подтверждённого государственного источника в каталог не добавлены.

Имена на армянском, регистрационные номера, адреса, кадастровые номера и даты
не транслитерируются worker-ом. Это делает downstream projector и сохраняет
исходное написание как evidence.

