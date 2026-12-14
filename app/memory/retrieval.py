"""Memory retrieval helpers for injecting context into DADUS prompts."""
from typing import List, Optional, Dict, Any
import re
from app.memory.memory import memory_store


class MemoryRetriever:
    """Retrieves and formats memories to guide agent decisions without unbounded prompt bloat."""

    @staticmethod
    def _eligible_memories() -> List[Dict[str, Any]]:
        return [
            m for m in memory_store.list_all()
            if m.get("category") not in ("system_config", "sensitive")
            and not str(m.get("key", "")).startswith("__")
        ]

    @staticmethod
    def _clean_single_line(text: Any, limit: int = 240) -> str:
        clean = re.sub(r"[\r\n]+", " ", str(text or "")).strip()
        if len(clean) > limit:
            return clean[:limit - 3] + "..."
        return clean

    @classmethod
    def get_context_summary(cls, query: Optional[str] = None, max_items: int = 12) -> str:
        """Format bounded, query-relevant stored memories for LLM system prompts."""
        memories = cls._eligible_memories()
        if not memories:
            return "No persistent memories saved yet."

        cap = max(1, int(max_items or 12))
        q_tokens = {w for w in re.findall(r"[a-z0-9_]{2,}", (query or "").lower())}

        def _score(idx: int, item: Dict[str, Any]) -> tuple:
            key = str(item.get("key", "")).lower()
            val = str(item.get("value", "")).lower()
            cat = str(item.get("category", "")).lower()
            hay = f"{key} {val}"
            hits = sum(1 for tok in q_tokens if tok in hay) if q_tokens else 0
            is_core_pref = 1 if (cat == "preference" or key.startswith(("preferred_", "favorite_"))) else 0
            # Higher relevance hits first, then core preferences, preserving newest order on ties
            return (hits, is_core_pref, -idx)

        ranked = [
            item for _, item in sorted(enumerate(memories), key=lambda pair: _score(pair[0], pair[1]), reverse=True)
        ]
        selected = ranked[:cap]

        lines: List[str] = []
        for m in selected:
            k_clean = cls._clean_single_line(m.get("key"), limit=80)
            v_clean = cls._clean_single_line(m.get("value"), limit=240)
            c_clean = cls._clean_single_line(m.get("category"), limit=32)
            lines.append(f"- {k_clean}: {v_clean} ({c_clean})")
        if len(memories) > len(selected):
            lines.append(f"- ... ({len(memories) - len(selected)} additional memories omitted; use memory tools if needed)")
        return "\n".join(lines)

    @classmethod
    def search_relevant_memories(cls, query: str, limit: int = 8) -> List[str]:
        """Keyword retrieval across stored keys and values."""
        query_words = {w for w in re.findall(r"[a-z0-9_]{2,}", (query or "").lower())}
        if not query_words:
            return []
        memories = cls._eligible_memories()
        scored: List[tuple] = []

        for idx, m in enumerate(memories):
            content = f"{m.get('key', '')} {m.get('value', '')}".lower()
            hits = sum(1 for w in query_words if w in content)
            if hits > 0:
                scored.append((hits, -idx, f"{cls._clean_single_line(m.get('key'), 80)}: {cls._clean_single_line(m.get('value'), 240)}"))

        scored.sort(reverse=True)
        return [entry for _, _, entry in scored[:max(1, limit)]]
