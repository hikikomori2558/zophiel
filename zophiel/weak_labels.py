"""Слабая разметка по таксономии Приложения А (ТЗ 3.6.3).

Прокси-разметка до появления LLM-меток (этап 3): regex-группы по классам атак.
Для обучения берутся только однозначные items (ровно одно совпадение класса) —
неоднозначные остаются для LLM. Когда появятся метки GLM (llm_analysis >= 500 строк),
train_classifier.py переключится на них как на эталон (ТЗ 10.1c — дистилляция).
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

CLASS_PATTERNS: Dict[str, List[str]] = {
    "identity_auth": [
        r"\boauth\b", r"\bsaml\b", r"\bjwt\b", r"\bmfa\b", r"\b2fa\b", r"multi[- ]factor",
        r"authentication bypass", r"auth bypass", r"session hijack", r"token (forgery|theft|stealing)",
        r"password spray", r"credential (stuffing|leak|theft|harvest|reuse)", r"identity provider",
        r"\bsso\b", r"account takeover", r"privilege escalation.*iam|iam.*privilege",
        r"brute[- ]force", r"password reset flaw", r"magic link", r"\boidc\b|openid",
    ],
    "supply_chain": [
        r"supply[- ]chain (attack|compromise|incident)", r"dependency confusion", r"typosquatting",
        r"package (malware|registry|manager).*attack|malicious packag", r"\bnpm\b.*malicious|malicious.*\bnpm\b",
        r"\bpypi\b.*(malicious|backdoor)|backdoor.*\bpypi\b", r"build pipeline", r"\bci/cd\b",
        r"code[- ]signing", r"signed (update|driver)", r"developer (machine|environment).*(comprom|attack)",
        r"repo.?jack", r"manifest confusion", r"dependency hijack",
        r"malicious (extension|plugin|module|theme|action)",
        r"compiler (backdoor|compromise)", r"build (compromise|artifact)",
    ],
    "parsing_differential": [
        r"request smuggling", r"deseriali[sz]ation", r"parser differential", r"parsing differential",
        r"cache (poisoning|deception)", r"content[- ]type confusion", r"http/2.*(smuggl|differential)",
        r"interpretation (difference|divergence)", r"prototype pollution",
        r"transfer[- ]encoding (confusion|ambiguity)", r"content[- ]length confusion",
        r"smtp smuggling", r"request tunneling", r"(http|tls) request splitting",
        r"header (confusion|smuggling)", r"gzip bomb differential",
    ],
    "protocol_confusion": [
        r"protocol (downgrade|confusion)", r"cross[- ]protocol", r"\balpaca\b",
        r"tls (renegotiation|downgrade)", r"\bssrf\b", r"dns (rebinding|spoofing)",
        r"\bvlan\b.*(hop|escape)", r"protocol (implementation|parser).*(bug|flaw)",
        r"starttls injection", r"websocket (hijack|confusion)", r"\boidc\b|openid connect",
        r"forgotten-?n?i? (check)?", r"origin (confusion|validation)",
    ],
    "ai_agent_trust": [
        r"prompt injection", r"\bllm\b", r"\bai agent", r"agentic", r"tool[- ]?(use|call|calling)",
        r"jailbreak", r"\bgpt\b", r"\bclaude\b", r"\bllama\b", r"\bmistral\b",
        r"model (extraction|inversion|theft)", r"adversarial (example|attack|prompt|input)",
        r"membership inference", r"(data|training)[- ]?(poisoning|poison)", r"watermark.*model|model.*watermark",
        r"inference attack", r"model (steal|leak)", r"\bagent\b.*(comprom|security|attack|trust)",
    ],
    "hardware_firmware": [
        r"firmware", r"\biot\b|internet of things", r"\bcctv\b", r"\bdvr\b", r"ip[- ]camera",
        r"\brouter\b.*(vulnerab|exploit|backdoor|hack)|hack.*\brouter\b", r"tr-069|cwmp",
        r"\btelnet\b", r"default (password|credential|login)", r"\bjtag\b", r"side[- ]channel",
        r"rowhammer", r"spectre", r"meltdown", r"fault injection", r"voltage glitch", r"\bglitch(ing)?\b.*attack",
        r"embedded device", r"\bios\b.*(device|medical)|medical device", r"\bot\b.*(security|attack)",
    ],
    "trust_boundary": [
        r"trust boundary", r"privilege escalation", r"sandbox escape", r"container escape",
        r"\brce\b|remote code execution", r"zero[- ]?day|\b0day\b", r"\bexploit\b", r"\bcve-\d{4}",
        r"lateral movement", r"\bmicrosegmentation\b|micro-segmentation",
    ],
    # "other" не размечается слабыми паттернами: по определению это то, что не匹配 выше
}

_COMPILED = {
    cls: [re.compile(p, re.IGNORECASE) for p in pats]
    for cls, pats in CLASS_PATTERNS.items()
}


def weak_label(text: str) -> Optional[str]:
    """Класс, если совпал ровно один; None — если ноль или несколько (неоднозначно)."""
    hits = [cls for cls, rxs in _COMPILED.items()
            if any(rx.search(text) for rx in rxs)]
    if len(hits) == 1:
        return hits[0]
    return None


def label_counts(texts: List[str]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for t in texts:
        lb = weak_label(t)
        if lb:
            counts[lb] = counts.get(lb, 0) + 1
    return counts
