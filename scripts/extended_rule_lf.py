#!/usr/bin/env python3
"""Шаг 1: Расширенные rule-LF для non-CVE домена.

Цель: 5-15K детерминированных меток для 93% фид-items без CVE.
Каждое правило — regex-сигнатура, проверяемая вручную; дрейф 0.

Классы сигнатур:
  INF — инциденты (ransomware, breaches, ITW exploitation)
  TB — механика инъекций/парсинга (research blog patterns)
  TR — механика privilege/bypass (research blog patterns)
  UNK — тулины, AI-исследования, политика, конференции, мнения

Приоритет: CVE > INCIDENT(INF) > NEWS(UNK) > RESEARCH_TB > RESEARCH_TR >
  TOOLING(UNK) > AI_RESEARCH(UNK) > OPINION(UNK) > default=LLM-gate
"""
import re
from typing import Optional

# === ИНЦИДЕНТЫ → INF ===
INCIDENT = re.compile(
    r'ransomware (victim|attack|group|gang|claim|leak)|'
    r'\[.+\] - (?:Ransomware )?(?:Victim|Feedback)|'
    r'new post from #|data_breach|data breach (at|of|from)|'
    r'actively exploit|exploited in.{0,20}wild|'
    r'zero.?(day).?(exploit|attack|flaw)|'
    r'breach (exposes|affects|hits|compromis)|'
    r'hack(ed|ers) (target|breach|steal|attack|exploit)|'
    r'apt (group|campaign|target)|'
    r'malware (campaign|attack|discovered|found)|'
    r'phishing (campaign|attack|kit)|'
    r'supply.chain (attack|compromise|incident)|'
    r'credential(s)? (stolen|leak|dump)', re.I)

# === ИССЛЕДОВАТЕЛЬСКИЕ БЛОГИ → TB (механика инъекций) ===
RESEARCH_TB = re.compile(
    r'(sql|command|code|argument|header|template) injection|'
    r'\binjection\b.*\b(sql|command|code|ssti|xss)\b|'
    r'deserializ|unserialize|'
    r'cross.site scripting|\bxss\b|\bssti\b|'
    r'request smuggling|\bsmuggling\b|'
    r'cache (poison|decept)|'
    r'prototype pollution|'
    r'parser differential|parsing differential|'
    r'content.type confusion|format confusion|'
    r'transfer.encoding (confusion|ambiguity)|'
    r'XXE|xml external entity|'
    r'\bRCE\b.*\b(injection|deserial|payload)\b|'
    r'\bssrf\b|server.side request forgery', re.I)

# === ИССЛЕДОВАТЕЛЬСКИЕ БЛОГИ → TR (механика privilege/bypass) ===
RESEARCH_TR = re.compile(
    r'privilege escalation|privesc|'
    r'(sandbox|container|vm|hypervisor|browser) escape|'
    r'authentication bypass|auth(n)? bypass|'
    r'authorization bypass|access control bypass|broken access control|'
    r'path traversal|directory traversal|\btraversal\b|'
    r'\bcsrf\b|cross.site request forgery|'
    r'session (hijack|fixation)|'
    r'open redirect|'
    r'security boundary|trust boundary|'
    r'permission (bypass|escalation)|'
    r'role (escalation|bypass)|'
    r'\broot\b.*\b(shell|access)\b|'
    r'unauthenticated.*access|'
    r'bypass.{0,20}(auth|login|access|control)|'
    r'\bioctl\b.*\b(priv|escalat)|'
    r'\bsuid\b|\bsgid\b|'
    r'kernel.{0,20}(exploit|privesc|root)|'
    r'\b0day\b.*\b(chain|exploit)|'
    r'escape.{0,15}(sandbox|container|vm)', re.I)

# === ТУЛИНЫ / ИНСТРУМЕНТЫ → UNK ===
TOOLING = re.compile(
    r'show hn:|ask hn:|tell hn:|'
    r'\btool\b|\butility\b|\bframework\b|\blibrary\b|'
    r'github\.com/|'
    r'\brelease[sd]?\b|\bversion \d|'
    r'merge pull request|'
    r'\bcommit\b|'
    r'nuclei.?template|'
    r'exploit.?db|'
    r'metasploit (module|framework)|'
    r'docker (image|container)|'
    r'pip install|npm install|'
    r'open.source (tool|project|alternative)', re.I)

# === AI-ИССЛЕДОВАНИЯ → UNK ===
AI_RESEARCH = re.compile(
    r'\barxiv\b|'
    r'\bllm\b|\blanguage model\b|'
    r'\bai agent|\bagentic\b|'
    r'\bgpt\b|\bclaude\b|\bllama\b|\bmistral\b|'
    r'\bmachine learning\b|\bdeep learning\b|'
    r'\btransformer\b|\battention\b|'
    r'\bfine.?tun|\btraining\b.*\bmodel\b|'
    r'\bjailbreak\b|prompt injection.*research|'
    r'\bml\b.*\b(security|attack|defense)\b|'
    r'\bneural network\b|'
    r'\bdataset\b.*\b(bench|eval|publish)', re.I)

# === НОВОСТИ / ПОЛИТИКА / МНЕНИЯ → UNK ===
NEWS_OPINION = re.compile(
    r'arrest|police (dismantle|disrupt|arrest)|'
    r'sentenc|pled guilty|charged with|indicted|'
    r'weekly|newsletter|roundup|digest|'
    r'cisa (adds|has updated|confirms)|'
    r'placeholder|catalog|'
    r'conference|webinar|meetup|speaker|schedule|'
    r'\bama\b|ask me anything|'
    r'opinion|editorial|essay|'
    r'f\.?cc\b|regulation|legislature|congress|senate|'
    r'surveillance|privacy (advocate|concern|debate)', re.I)


def rule_label(text: str, source: str = "") -> Optional[str]:
    """Канонический precedence: incident > research > tooling > ai > news."""
    if RESEARCH_TB.search(text):
        return "TB"
    if RESEARCH_TR.search(text):
        return "TR"
    if INCIDENT.search(text):
        return "INF"
    if TOOLING.search(text):
        return "UNK"
    if AI_RESEARCH.search(text):
        return "UNK"
    if NEWS_OPINION.search(text):
        return "UNK"
    return None  # LLM-gate


def main():
    import sqlite3
    import json
    from collections import Counter
    conn = sqlite3.connect('file:/opt/zophiel/data/zophiel.db?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row

    rows = conn.execute('''SELECT id, title, substr(body,1,400) b
        FROM items WHERE vector IS NOT NULL AND is_duplicate=0
        AND passed_prefilter=1''').fetchall()
    labels = Counter()
    llm_gate = 0
    out = []
    for r in rows:
        text = (r['title'] or '') + ' ' + (r['b'] or '')
        lab = rule_label(text)
        if lab is None:
            llm_gate += 1
        else:
            labels[lab] += 1
            out.append({'id': r['id'], 'label': lab})
    print(f'Всего items: {len(rows)}')
    print(f'Правило-размечено: {sum(labels.values())} {dict(labels)}')
    print(f'LLM-gate (правила молчат): {llm_gate}')
    json.dump(out, open('/tmp/extended_rule_labels.json', 'w'), ensure_ascii=False)
    print('сохранено: /tmp/extended_rule_labels.json')


if __name__ == '__main__':
    main()
