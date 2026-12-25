# Успешный случай: [surge] [+KEV] Формирующаяся тема: code, execution, remote, server, payara, arbitrary

- **Дата алерта:** 2026-09-30T21:14:34Z
- **Обоснование:**

```
Кластер c40 (1256 items), сигнал surge: 12 items за 2026-09 против ~3.7/мес за предыдущие 3 месяца (x3.3); 2% items моложе 90 дней; средняя новизна 0.166 (p50 корпуса 0.162).
Подтверждение (fusion): CVE в KEV — 22 (CVE-2014-6271, CVE-2015-1427, CVE-2017-5638, CVE-2017-8291, CVE-2017-9805); CVE с EPSS>=0.5 — 46.
Свежие items:
  - Luarocks.org remote code execution exploit
  - Kestra Unauthenticated Remote Code Execution CVE-2026-49869
  - Merge pull request #17333 from Aryu-RU/add-cve-2026-40281
```

- **Подтверждение:** 22 CVE кластера в KEV (CVE-2014-6271, CVE-2015-1427, CVE-2017-5638, CVE-2017-8291, CVE-2017-9805); 46 CVE с EPSS>=0.5 — рост темы совпал с фактической эксплуатацией.

Fusion: графовый рост + телеметрия. Автогенерация Zophiel.