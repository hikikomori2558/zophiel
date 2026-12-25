# Успешный случай: [surge] [+KEV] Формирующаяся тема: xss, vulnerabilities, multiple, vulnerability, scripting, cross-site

- **Дата алерта:** 2026-09-30T13:36:02Z
- **Обоснование:**

```
Кластер c6 (4722 items), сигнал surge: 52 items за 2026-09 против ~21.3/мес за предыдущие 3 месяца (x2.4); 2% items моложе 90 дней; средняя новизна 0.205 (p50 корпуса 0.236).
Подтверждение (fusion): CVE в KEV — 9 (CVE-2023-23752, CVE-2023-2868, CVE-2023-37580, CVE-2023-5631, CVE-2024-47575); CVE с EPSS>=0.5 — 22.
Свежие items:
  - CVE-2026-87830: Apache WSS4J: Streaming WS-SecurityPolicy validation may skip element-protection che
  - CVE-2026-89238: Apache WSS4J: WSS4J EncryptedHeader child confusion causing wrong protected-header s
  - CVE-2026-92899: Apache WSS4J: UsernameToken replay protection bypassed by re-encoding the Nonce
```

- **Подтверждение:** 9 CVE кластера в KEV (CVE-2023-23752, CVE-2023-2868, CVE-2023-37580, CVE-2023-5631, CVE-2024-47575); 22 CVE с EPSS>=0.5 — рост темы совпал с фактической эксплуатацией.

Fusion: графовый рост + телеметрия. Автогенерация Zophiel.