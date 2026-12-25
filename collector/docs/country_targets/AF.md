# Афганистан и приграничные зоны (AF)

Дата проверки: 2026-07-14. Профили: `config/regional_sources/af.json`.

| Вектор | Официальный/публичный источник | Состояние |
| --- | --- | --- |
| Финансовый сектор | [Da Afghanistan Bank — sector reports](https://www.dab.gov.af/index.php/Financial-Sector-Reports), [annual reports](https://dab.gov.af/DAB-Annual-Report) | `source_only` |
| AML/CFT публикации | [FinTRACA](https://www.fintraca.gov.af/) | `source_only` |
| Добыча/кадастр | [Mining Transparency Portal](https://momp.gov.af/mining-transparency-portal), [Cadastre directorate](https://www.momp.gov.af/directorate-general-cadastre) | `source_only` |
| Дари/пушту медиа | Только проверенные публичные RSS/официальные страницы | `quarantined` до редакционного реестра |

Отчёты DAB/FinTRACA — публичные документы и списки организаций, а не доступ к
банковским транзакциям. Кадастровые сведения могут предоставляться по запросу и
за плату; собираются только явно опубликованные ресурсы.

Для приграничной логистики каждое утверждение должно иметь source URL, время,
язык и географическую неопределённость. GEOINT-координаты не выводятся из
непроверенного текста worker-ом. Public Telegram/RSS может быть источником
наблюдения, но приватные каналы, аккаунт-скрейпинг и идентификация авторов не
входят в scope.

Первый adapter — resumable PDF/XLS document collector с MIME/magic проверкой,
архивными лимитами, OCR как отдельной downstream стадией и provenance.

