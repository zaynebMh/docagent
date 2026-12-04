"""Règles déterministes pour le français (utilisées en mode démo et en complément du LLM)."""
import re

# (motif, remplacement, explication)
SPELLING = [
    (r"\b([Ll]es|[Dd]es|[Cc]es|[Mm]es|[Tt]es|[Ss]es|[Pp]lusieurs) (étudiant|participant|utilisateur|client|partenaire|projet|document|membre)\b(?!s)",
     r"\1 \2s", "Accord du nom au pluriel après un déterminant pluriel."),
    (r"\b([Pp])lusieur\b", r"\1lusieurs", "« Plusieurs » prend toujours un s."),
    (r"\b(du mal|de la peine|prêt|apte|commencent|cherchent|aident?) a (\w+er)\b", r"\1 à \2",
     "Préposition « à » (avec accent) devant un infinitif."),
    (r"\b(ont|avons|avez|a été|ont été) (particip|réserv|travaill|trouv|termin|valid|organis|réalis|lanc)er\b", r"\1 \2é",
     "Participe passé (é) après l'auxiliaire, pas l'infinitif (er)."),
    (r"\bmalgrés\b", "malgré", "« Malgré » ne prend pas de s."),
    (r"\bquelque soit\b", "quel que soit", "« Quel que soit » s'écrit en deux mots."),
    (r"\bparmis\b", "parmi", "« Parmi » ne prend pas de s."),
    (r"\bdeveloppement\b", "développement", "Accent manquant."),
    (r"\ben terme de\b", "en termes de", "« En termes de » s'écrit au pluriel."),
    (r"\bpallier à\b", "pallier", "« Pallier » est transitif direct."),
    (r"\bau jour d'aujourd'hui\b", "aujourd'hui", "Pléonasme."),
    (r"\b(\w{2,}) \1\b", r"\1", "Mot répété."),
]

# Expressions familières → formulation professionnelle (ordre important)
FAMILIAR = [
    (r"\bsuper important\b", "essentiel"),
    (r"\bva carrément changer la vie\b", "améliorera concrètement le quotidien"),
    (r"\bva changer la vie\b", "améliorera concrètement le quotidien"),
    (r"\bcarrément\s+", ""),
    (r"\btrop bien\b", "très satisfaisant"),
    (r"\bsuper\b", "très"),
    (r"\bun truc\b", "un élément"),
    (r"\bdes trucs\b", "des éléments"),
    (r"\bça\b", "cela"),
    (r"\bboulot\b", "travail"),
    (r"\bplein de\b", "de nombreux"),
    (r"\bgénial\b", "remarquable"),
]
FAMILIAR_WORDS = re.compile(r"\b(super|carrément|trop bien|truc|trucs|ça|boulot|plein de|génial)\b", re.I)

MISSING_DATE = re.compile(
    r"(prévue?s? (le|pour le)|aura lieu (le)?|date limite (est|:)?|avant le|à partir du|jusqu'au|le)\s*"
    r"(…|\.\.\.|\[[^\]]*\]|XX/XX(/XXXX)?|\?\?|_+)"
    r"|(date à (définir|préciser|déterminer)|\bTBD\b|\bTBC\b)", re.I)

AMBIGUOUS_START = re.compile(r"^(Il|Elle|Ils|Elles|Celui-ci|Celle-ci|Cela) ")
NEGATION = re.compile(r"\b(ne|n'|pas|jamais|aucun|aucune|rien|sans|non)\b", re.I)


def fix_spelling(sentence: str) -> tuple[str, list[str]]:
    out, reasons = sentence, []
    for pat, rep, why in SPELLING:
        new = re.sub(pat, rep, out)
        if new != out:
            reasons.append(why)
            out = new
    return out, reasons


def fix_familiar(sentence: str) -> str:
    out = sentence
    for pat, rep in FAMILIAR:
        out = re.sub(pat, rep, out, flags=re.I)
    return re.sub(r"\s{2,}", " ", out)
