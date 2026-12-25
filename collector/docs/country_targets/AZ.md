# Азербайджан (AZ)

Дата проверки: 2026-07-14. Профили: `config/regional_sources/az.json`.

| Вектор | Официальный источник | Состояние |
| --- | --- | --- |
| Коммерческие юридические лица | [Государственная налоговая служба](https://taxes.gov.az/en/page/kommersiya-qurumlarinin-dovlet-reyestri-melumatlarinin-verilmesi), [e-service](https://new.e-taxes.gov.az/etaxes/services/legal-entity-info) | `source_only` |
| Судебные решения | [Unified Judicial Portal](https://courts.gov.az/) | `manual` |
| Закупки | [etender.gov.az](https://etender.gov.az/) | `source_only` |
| Таможня | [Официальная статистика внешней торговли](https://customs.gov.az/en/faydali/gomruk-statistikasi/xarici-ticaretin-veziyyeti-haqqinda/) | `source_only` |

Подтверждённый таможенный источник содержит агрегированные отчёты, а не
shipment-level manifests. В архитектуре это `Aggregate/Document`, поэтому
нельзя делать вывод о конкретной поставке без отдельного первичного источника.

Следующий dedicated adapter — выгрузка/официальный API налогового реестра либо
закупок. Интерактивные внутренние запросы порталов не reverse-engineerятся.
VÖEN, имена, адреса и связи руководителей сохраняются source-native и
нормализуются в entity layer.

