# Молдова (MD)

Дата проверки: 2026-07-14. Профили: `config/regional_sources/md.json`.

| Вектор | Официальный источник | Состояние |
| --- | --- | --- |
| Открытые наборы | [dataset.gov.md](https://dataset.gov.md/), [CKAN API](https://dataset.gov.md/api/3/action/status_show) | `source_only` |
| Закупки/OCDS | [MTender](https://mtender.gov.md/), [ежемесячный dataset](https://dataset.gov.md/ro/dataset/informatia-privind-achizitiile-publice-mtender) | `source_only` |
| Юридические лица | [Public Services Agency](https://www.asp.gov.md/en/servicii/persoane-juridice) | `source_only`, licensed |
| Суды | [instante.justice.md](https://instante.justice.md/), [описание Минюста](https://justice.gov.md/ro/content/un-portal-unic-pentru-toate-instantele-de-judecata) | `manual` |

CKAN 2.10.4 `status_show` и `package_search` воспроизведены 2026-07-14, но
`package_show` дважды вернул HTTP 502 для двух валидных dataset ID. Поэтому
профиль остаётся `source_only`: resource URL не скачивается универсальным
worker-ом. MTender публикует данные в OCDS-направлении, но до активации нужно закрепить
инкрементальный endpoint/cursor. Ежемесячные XLSX загружаются только dedicated
document worker-ом с checksum, content-type и size limits. ASP может требовать
оплату/авторизацию, поэтому доступ не маскируется под public API.

IDNO/IDNP, румынские/русские имена, суммы и CPV/OCDS значения нормализуются в
слое сущностей. Acquisition сохраняет workbook/JSON и source metadata.
