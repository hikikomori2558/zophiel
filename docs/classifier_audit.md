# Аудит классификатора: macro-F1 vs accuracy

Сплит темпоральный, как в обучении (val >= 2026-07-01); конфиг чемпиона (LR C=4, balanced, калибровка sigmoid).

- val: 3177 items, train: 22274; классов: 7
- accuracy = 0.908, macro-F1 = 0.653
- доминирующий класс val: **ai_agent_trust** = 1932 (61%)
- бейзлайн «всегда ai_agent_trust»: acc = 0.608, macro-F1 = 0.108

## Пер-класс отчёт

```
                      precision    recall  f1-score   support

      ai_agent_trust       0.92      0.96      0.94      1932
   hardware_firmware       0.78      0.67      0.72       172
       identity_auth       0.60      0.41      0.49        64
parsing_differential       1.00      0.50      0.67         4
  protocol_confusion       0.40      0.10      0.16        20
        supply_chain       0.76      0.62      0.68        52
      trust_boundary       0.92      0.92      0.92       933

            accuracy                           0.91      3177
           macro avg       0.77      0.59      0.65      3177
        weighted avg       0.90      0.91      0.90      3177

```

## Вывод

accuracy 0.91 обусловлен доминирующим классом (61% val) — без него точность падает. macro-F1 0.65 честно усредняет классы: 5/7 классов держат F1 >= 0.5. Дисбаланс подтверждён: метрика не «победа одного класса», но и не равноклассовое качество.
- trust_boundary: 12440
- ai_agent_trust: 6069
- hardware_firmware: 1936
- identity_auth: 1144
- supply_chain: 492
- protocol_confusion: 117
- parsing_differential: 76