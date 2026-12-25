# Успешный случай: [surge] [+KEV] Формирующаяся тема: xss, apache, stored, wicket, sling, markdown

- **Дата алерта:** 2026-09-30T21:14:34Z
- **Обоснование:**

```
Кластер c32 (1435 items), сигнал surge: 14 items за 2026-09 против ~6.3/мес за предыдущие 3 месяца (x2.2); 2% items моложе 90 дней; средняя новизна 0.157 (p50 корпуса 0.162).
Подтверждение (fusion): CVE в KEV — 5 (CVE-2020-11023, CVE-2023-23752, CVE-2023-37580, CVE-2023-5631, CVE-2025-68461); CVE с EPSS>=0.5 — 15.
Свежие items:
  - CVE-2026-91206: Apache Roller: Reflected XSS in the optional LDAP comment authenticator
  - usvg SVGZ decompression bomb in `Tree::from_data`
  - CVE-2026-85532: Apache WSS4J: Insufficient Validation of Derived-Key Parameters
```

- **Подтверждение:** 5 CVE кластера в KEV (CVE-2020-11023, CVE-2023-23752, CVE-2023-37580, CVE-2023-5631, CVE-2025-68461); 15 CVE с EPSS>=0.5 — рост темы совпал с фактической эксплуатацией.

Fusion: графовый рост + телеметрия. Автогенерация Zophiel.