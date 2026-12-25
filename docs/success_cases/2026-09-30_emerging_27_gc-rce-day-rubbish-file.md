# Успешный случай: [surge] [+KEV] Формирующаяся тема: rce, day-rubbish, file, security, authenticated, command

- **Дата алерта:** 2026-09-30T21:14:34Z
- **Обоснование:**

```
Кластер c5 (4697 items), сигнал surge: 75 items за 2026-09 против ~40.3/мес за предыдущие 3 месяца (x1.9); 3% items моложе 90 дней; средняя новизна 0.202 (p50 корпуса 0.162).
Подтверждение (fusion): CVE в KEV — 124 (CVE-2009-1862, CVE-2010-0249, CVE-2010-3765, CVE-2012-0507, CVE-2013-2094); CVE с EPSS>=0.5 — 172.
Свежие items:
  - CPython [CVE-2026-12345] Race condition in tempfile.TemporaryDirectory cleanup allows deleting files
  - chore: generate CVEs metadata 🤖
  - Why "Extension Blocked" Doesn't Mean Safe: Rethinking File Upload Security Testing
```

- **Подтверждение:** 124 CVE кластера в KEV (CVE-2009-1862, CVE-2010-0249, CVE-2010-3765, CVE-2012-0507, CVE-2013-2094); 172 CVE с EPSS>=0.5 — рост темы совпал с фактической эксплуатацией.

Fusion: графовый рост + телеметрия. Автогенерация Zophiel.