"""Curated, deterministic editorial feedback; no AI calls or runtime writes."""
import re
from dataclasses import dataclass

VERSION = "ecm-1"
MAX_BYTES = 300  # conservative UTF-8 byte budget, not a tokenizer estimate

@dataclass(frozen=True)
class Example:
    id: str
    post: int
    trigger: str
    guidance: str

EXAMPLES = (
    Example("ECM-04", 16204, r"\bapparently\b", "apparently: a quanto pare, non chiaramente."),
    Example("ECM-06a", 14356, r"\boff the steps\b", "off the steps: dai gradoni, non sui gradoni."),
    Example("ECM-06b", 14343, r"\bthrough the ropes\b", "through the ropes: tra le corde, non oltre."),
    Example("ECM-07", 15749, r"\beventually lose access\b", "eventually lose access: perderanno l'accesso, non gradualmente."),
    Example("ECM-03", 14312, r"\bup the food chain\b", "up the food chain (progetto): fare passi avanti, non catena di montaggio."),
    Example("ECM-01", 14632, r"\bwrestling bookings\b", "wrestling bookings: ingaggi, non prenotazioni."),
)

def correction_context_with_ids(blocks):
    """Match only source text; inject fixed examples, never source content."""
    source = "\n".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict))
    lines = ["Esempi ECM contestuali (non sostituzioni universali):"]
    selected = []
    for example in EXAMPLES:
        if re.search(example.trigger, source, re.I):
            candidate = "\n".join(lines + [example.guidance])
            if len(candidate.encode("utf-8")) <= MAX_BYTES:
                lines.append(example.guidance)
                selected.append(example.id)
    return ("\n".join(lines) if len(lines) > 1 else ""), tuple(selected)


def correction_context(blocks):
    """Compatibility API: same six examples and 300-byte selection."""
    return correction_context_with_ids(blocks)[0]
