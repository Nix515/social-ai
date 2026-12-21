import json
from typing import Protocol

import httpx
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


class OpenAIGenerator:
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        timeout_seconds: float = 60,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    async def generate(
        self,
        source_text: str,
        platform: str,
        goal: str,
        repair: str | None = None,
        context: dict | None = None,
    ) -> str:
        request_body = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Create useful, platform-native social content. Return only a JSON "
                        "object matching this schema; do not invent trend data or promise "
                        "unsupported publishing capabilities:\n"
                        f"{json.dumps(DraftContent.model_json_schema(), ensure_ascii=True)}"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Platform: {platform}\nGoal: {goal}\n"
                        f"Brand, trend, and learning context: {context or {}}\n"
                        f"Source idea: {source_text}\n"
                        + (f"Repair the previous response using these validation issues: {repair}" if repair else "")
                    ),
                },
            ],
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, transport=self.transport
            ) as client:
                response = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=request_body,
                )
        except httpx.HTTPError as exc:
            raise GenerationError("AI generation provider is unavailable") from exc
        if response.status_code in {401, 403}:
            raise GenerationError("AI provider credentials are invalid or lack permission")
        if response.status_code == 429:
            raise GenerationError("AI provider rate limit reached; retry in a moment")
        if response.is_error:
            raise GenerationError(f"AI provider returned HTTP {response.status_code}")
        try:
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise GenerationError("AI provider returned an invalid response") from exc
        if not isinstance(content, str) or not content:
            raise GenerationError("AI provider returned an empty draft")
        return content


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
