from typing import Protocol

from pydantic import ValidationError

from app.schemas import DraftContent, HookStructure


class GenerationProvider(Protocol):
    async def generate(
        self,
        source_text: str,
        platform: str,
        goal: str,
        repair: str | None = None,
        context: dict | None = None,
    ) -> DraftContent | str | dict: ...


class GenerationError(Exception):
    pass


class MockGenerator:
    async def generate(
        self,
        source_text: str,
        platform: str,
        goal: str,
        repair: str | None = None,
        context: dict | None = None,
    ) -> DraftContent:
        idea = " ".join(source_text.split()).strip()
        if not idea:
            raise ValueError("A non-empty source brief is required to generate a draft")
        snippet = idea[:150].rstrip(" .!?")
        content = {
            "instagram": {
                "format": "reel",
                "caption": f"{snippet}. Save this for later. What would you add?",
                "script": f"Hook: {snippet}?\\nBody: Share one useful takeaway.\\nCTA: Save and share this.",
                "hashtags": ["#creator", "#ideas"],
                "cover_text": snippet[:55],
                "variants": [f"{snippet} — a quick guide.", f"Here is the story behind {snippet.lower()}."],
            },
            "tiktok": {
                "format": "short_video",
                "caption": f"{snippet} — try this and tell me what changed.",
                "script": f"Hook: {snippet}.\\nBody: Show the key steps.\\nCTA: Follow for more.",
                "hashtags": ["#learnontiktok", "#creator"],
            },
            "whatsapp": {
                "format": "status",
                "caption": f"Quick thought: {snippet}. What do you think?",
                "script": "",
                "hashtags": [],
            },
        }
        selected = content[platform]
        context = context or {}
        trend_hashtags = [
            item["identifier"]
            for item in context.get("trends", [])
            if item.get("kind") == "hashtag" and item.get("identifier")
        ][:3]
        hashtags = list(dict.fromkeys([*selected["hashtags"], *trend_hashtags]))[:30]
        top_patterns = context.get("top_patterns", [])
        preferred_hook = next(
            (
                item.get("hook_category")
                for item in top_patterns
                if item.get("hook_category")
                in {"question", "claim", "story", "demonstration", "problem_solution"}
            ),
            "claim",
        )
        ads = [
            {
                "headline": snippet[:80],
                "primary_text": f"{snippet}. Discover a practical next step today.",
                "cta": "Learn more" if "conversion" in goal.lower() else "Get started",
                "value_proposition": "Clear, actionable guidance in less time.",
            }
        ]
        return DraftContent(
            platform=platform,
            **{**selected, "hashtags": hashtags},
            hook=HookStructure(category=preferred_hook, text=snippet[:240]),
            cuts=[],
            business_ads=ads,
        )


async def generate_validated(
    provider: GenerationProvider,
    source_text: str,
    platform: str,
    goal: str,
    context: dict | None = None,
) -> DraftContent:
    repair = None
    for _ in range(2):
        response = await provider.generate(
            source_text, platform, goal, repair=repair, context=context
        )
        try:
            if isinstance(response, DraftContent):
                return response
            if isinstance(response, str):
                return DraftContent.model_validate_json(response)
            return DraftContent.model_validate(response)
        except (ValidationError, ValueError, TypeError) as exc:
            repair = str(exc)[:1000]
    raise GenerationError("Draft provider returned invalid structured content after one repair")
