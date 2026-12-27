"""Safety checks for agricultural retrieval."""

import re

_PESTICIDE_TERMS = (
    "pesticide",
    "insecticide",
    "fungicide",
    "herbicide",
    "chemical control",
    "chemical treatment",
    "seed treatment",
    "treat the seed",
    "treat seeds with",
    "spray",
    "spraying",
    "carbendazim",
    "malathion",
    "monocrotophos",
    "chlorpyrifos",
    "imidacloprid",
    "acephate",
    "endosulfan",
    "propineb",
    "mancozeb",
    "copper oxychloride",
    "copper oxycholoride",
    "thiram",
    "thiamethoxam",
    "emamectin",
    "fenitrothion",
    "rodenticide",
    "poison",
    "bait",
    "कीटकनाशक",
    "बुरशीनाशक",
    "तणनाशक",
    "फवारणी",
    "रासायनिक नियंत्रण",
)


def contains_pesticide_guidance(text: str) -> bool:
    normalized = text.casefold()
    return any(term in normalized for term in _PESTICIDE_TERMS)


def pesticide_guidance_is_retrievable(
    pesticide_review_required: bool,
    pesticide_validity_reviewed: bool,
    extra: dict[str, object],
) -> bool:
    review_required = pesticide_review_required or extra.get("pesticide_review_required") is True
    validity_reviewed = (
        pesticide_validity_reviewed or extra.get("pesticide_validity_reviewed") is True
    )
    return not review_required or validity_reviewed


def normalize_crop(value: str | None) -> str | None:
    if not value:
        return None
    normalized = re.sub(r"[^a-z]+", " ", value.casefold()).strip()
    tokens = set(normalized.split())
    crops = []
    if tokens & {"soybean", "soybeans", "soyabean", "soyabeans", "soya"}:
        crops.append("soybean")
    if "cotton" in tokens:
        crops.append("cotton")
    return crops[0] if len(crops) == 1 else None
