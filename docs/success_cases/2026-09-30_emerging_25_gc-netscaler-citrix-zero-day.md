# Успешный случай: [surge] [+KEV] Формирующаяся тема: netscaler, citrix, zero-day, exploited, rce, sharepoint

- **Дата алерта:** 2026-09-30T21:14:34Z
- **Обоснование:**

```
Кластер c58 (833 items), сигнал surge: 24 items за 2026-09 против ~9.7/мес за предыдущие 3 месяца (x2.5); 5% items моложе 90 дней; средняя новизна 0.211 (p50 корпуса 0.162).
Подтверждение (fusion): CVE в KEV — 20 (CVE-2012-4681, CVE-2019-0604, CVE-2019-19781, CVE-2020-10148, CVE-2020-5902); CVE с EPSS>=0.5 — 12.
Свежие items:
  - Custom malware used in Citrix 0-day attacks targeting govt, banks, professional
  - Citrix NetScaler CVE-2026-88772 Exploit Details Show Pre-Auth Path to Shellcode Execution
  - Government, Finance Orgs Targeted in Weeks-Long NetScaler Zero-Day Attacks
```

- **Подтверждение:** 20 CVE кластера в KEV (CVE-2012-4681, CVE-2019-0604, CVE-2019-19781, CVE-2020-10148, CVE-2020-5902); 12 CVE с EPSS>=0.5 — рост темы совпал с фактической эксплуатацией.

Fusion: графовый рост + телеметрия. Автогенерация Zophiel.