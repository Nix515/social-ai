import hashlib
import secrets
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from app.platforms.base import ProviderError


@dataclass(frozen=True)
class OAuthIdentity:
    platform: str
    external_account_id: str
    display_name: str
    access_token: str
    refresh_token: str | None
    expires_in: int
    scopes: list[str]


class OAuthAdapter:
    def __init__(
        self,
        platform: str,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
    ):
        self.platform = platform
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)

    def authorization_url(self, state: str, verifier: str) -> str:
        if not self.configured:
            raise ProviderError(f"{self.platform} OAuth is not configured", retryable=False)
        if self.platform == "instagram":
            params = {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": "instagram_business_basic,instagram_business_content_publish",
                "state": state,
            }
            return f"https://www.instagram.com/oauth/authorize?{urlencode(params)}"
        challenge = hashlib.sha256(verifier.encode("ascii")).hexdigest()
        params = {
            "client_key": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": "user.info.basic,video.publish,video.upload",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"https://www.tiktok.com/v2/auth/authorize/?{urlencode(params)}"

    async def exchange(self, code: str, verifier: str) -> OAuthIdentity:
        if not self.configured:
            raise ProviderError(f"{self.platform} OAuth is not configured", retryable=False)
        if self.platform == "instagram":
            return await self._exchange_instagram(code)
        return await self._exchange_tiktok(code, verifier)

    async def _exchange_instagram(self, code: str) -> OAuthIdentity:
        async with httpx.AsyncClient(timeout=20) as client:
            short_response = await client.post(
                "https://api.instagram.com/oauth/access_token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.redirect_uri,
                    "code": code,
                },
            )
            short_response.raise_for_status()
            short = short_response.json()
            short_token = short.get("access_token")
            external_id = str(short.get("user_id") or "")
            if not short_token or not external_id:
                raise ProviderError("Instagram token response omitted account credentials")
            long_response = await client.get(
                "https://graph.instagram.com/access_token",
                params={
                    "grant_type": "ig_exchange_token",
                    "client_secret": self.client_secret,
                    "access_token": short_token,
                },
            )
            long_response.raise_for_status()
            long_lived = long_response.json()
            access_token = long_lived.get("access_token")
            if not access_token:
                raise ProviderError("Instagram long-lived token exchange failed")
            user_response = await client.get(
                "https://graph.instagram.com/v27.0/me",
                params={"fields": "user_id,username"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
            user_response.raise_for_status()
            user = user_response.json()
        return OAuthIdentity(
            platform="instagram",
            external_account_id=str(user.get("user_id") or external_id),
            display_name=user.get("username") or external_id,
            access_token=access_token,
            refresh_token=None,
            expires_in=int(long_lived.get("expires_in", 60 * 24 * 3600)),
            scopes=["instagram_business_basic", "instagram_business_content_publish"],
        )

    async def _exchange_tiktok(self, code: str, verifier: str) -> OAuthIdentity:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                "https://open.tiktokapis.com/v2/oauth/token/",
                data={
                    "client_key": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.redirect_uri,
                    "code_verifier": verifier,
                },
            )
            response.raise_for_status()
            token = response.json()
            if not token.get("access_token") or not token.get("open_id"):
                raise ProviderError("TikTok token exchange returned incomplete credentials")
        scopes = token.get("scope", "")
        return OAuthIdentity(
            platform="tiktok",
            external_account_id=token["open_id"],
            display_name=token["open_id"],
            access_token=token["access_token"],
            refresh_token=token.get("refresh_token"),
            expires_in=int(token.get("expires_in", 7200)),
            scopes=scopes.split(",") if isinstance(scopes, str) else scopes,
        )

    async def refresh(self, refresh_token: str) -> OAuthIdentity:
        if self.platform == "instagram":
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(
                    "https://graph.instagram.com/refresh_access_token",
                    params={
                        "grant_type": "ig_refresh_token",
                        "access_token": refresh_token,
                    },
                )
                response.raise_for_status()
                data = response.json()
            return OAuthIdentity(
                platform="instagram",
                external_account_id="",
                display_name="",
                access_token=data["access_token"],
                refresh_token=None,
                expires_in=int(data.get("expires_in", 60 * 24 * 3600)),
                scopes=[],
            )

        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                "https://open.tiktokapis.com/v2/oauth/token/",
                data={
                    "client_key": self.client_id,
                    "client_secret": self.client_secret,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                },
            )
            response.raise_for_status()
            data = response.json()
        if not data.get("access_token") or not data.get("refresh_token"):
            raise ProviderError("TikTok token refresh did not rotate both tokens")
        return OAuthIdentity(
            platform="tiktok",
            external_account_id=data.get("open_id", ""),
            display_name="",
            access_token=data["access_token"],
            refresh_token=data["refresh_token"],
            expires_in=int(data.get("expires_in", 7200)),
            scopes=data.get("scope", "").split(","),
        )


def new_oauth_state() -> tuple[str, str]:
    return secrets.token_urlsafe(32), secrets.token_urlsafe(48)
