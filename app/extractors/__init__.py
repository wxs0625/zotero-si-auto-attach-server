from __future__ import annotations

from app.extractors.acs import extract_acs
from app.extractors.base import CandidateUrl, ExtractionResult, dedup_urls, pick_si_candidates
from app.extractors.elsevier import extract_elsevier
from app.extractors.generic import extract_generic
from app.extractors.nature_springer import extract_nature_springer
from app.extractors.rsc import extract_rsc
from app.extractors.science import extract_science
from app.extractors.wiley import extract_wiley


def run_extractors(
    publisher: str,
    *,
    url: str,
    doi: str = "",
    html: str = "",
    allow_word: bool = True,
    exclude_non_si: bool = True,
) -> ExtractionResult:
    kwargs = {
        "url": url,
        "doi": doi,
        "html": html,
        "allow_word": allow_word,
        "exclude_non_si": exclude_non_si,
    }
    if publisher in ("elsevier", "cell"):
        primary = extract_elsevier(**kwargs)
    elif publisher == "wiley":
        primary = extract_wiley(**kwargs)
    elif publisher == "acs":
        primary = extract_acs(**kwargs)
    elif publisher == "rsc":
        primary = extract_rsc(**kwargs)
    elif publisher in ("nature", "springer"):
        primary = extract_nature_springer(**kwargs)
    elif publisher == "science":
        primary = extract_science(**kwargs)
    else:
        return extract_generic(**kwargs)

    # Supplement with generic extractor for any missed meta/OA/generic links
    generic = extract_generic(**kwargs)
    return ExtractionResult(
        full_text_urls=dedup_urls(primary.full_text_urls + generic.full_text_urls),
        si_candidates=pick_si_candidates(
            primary.si_candidates + generic.si_candidates,
            allow_word=allow_word,
            exclude_non_si=exclude_non_si,
        ),
    )


__all__ = [
    "CandidateUrl",
    "ExtractionResult",
    "run_extractors",
]
