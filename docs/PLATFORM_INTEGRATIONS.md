# Platform integration and scheduled-publishing constraints

This note reflects the official documentation checked on 2026-12-21. Platform permissions and endpoints change; re-check the linked references before app review and every API upgrade.

## Can users be offline when posts publish?

Yes, a user does not need to keep a browser tab open while an already approved queue item is due. The production worker is a separate, continuously running server process that claims due Postgres rows and calls the authorized platform API. That only works when the account connection remains valid, the required posting scopes are granted, the app has the platform's required approval, media is reachable and valid, the user previously reviewed the post's platform settings and explicitly scheduled/authorized it, and the worker is healthy. Expired/revoked access requires refresh or reauthorization. A job is never permission to bypass platform limits or user consent.

## Instagram professional accounts

The implementation uses Instagram Login's professional-account authorization route with `instagram_business_basic` and `instagram_business_content_publish`. Tokens are exchanged server-side, long-lived access is requested, and credentials are AES-GCM encrypted before database persistence. The worker creates a Reels container, polls until media processing finishes, and then calls media publish.

- Current live publisher scope is **Reels only**. Text-only posts, arbitrary videos without processed media, Stories, Carousels, and image posts are rejected/not implemented; the app must not show them as publishable.
- Publishing a Reel requires a supported professional account, granted scope, supported/accessible media URL, successful container processing, and any account/Page prerequisites Meta applies.
- The Instagram publishing documentation currently states a limit of 50 published posts in a moving 24-hour window for a professional account. Rate-limit responses must be delayed, not retried in a tight loop.
- Metrics are limited to what the connected account's permissions and current API expose; unavailable metrics remain zero/unknown rather than fabricated.
- Meta app roles, review/advanced access, redirect URI registration, business account eligibility, webhook configuration, and compliance checks are operational prerequisites. A client secret or callback URL alone does not grant publishing access.

Official references:

- [Instagram API with Instagram Login](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/)
- [Instagram Content Publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing/)
- [Instagram media publish reference](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/media_publish/)
- [Instagram long-lived token refresh](https://developers.facebook.com/documentation/instagram-platform/reference/refresh_access_token/)

## TikTok Content Posting API

The implementation requests Login Kit scopes `user.info.basic`, `video.publish`, and `video.upload`, uses state plus a per-authorization PKCE verifier, exchanges codes server-side, and persists the rotating refresh token encrypted. Direct Post requires a fresh Creator Info query immediately before publishing. The schedule UI requests Creator Info first and displays the account, allowed privacy options, interaction settings, and creator video-duration limit. The user must choose visibility and affirm consent before a queue record can be created. The worker rechecks Creator Info, validates the selected privacy option, initializes a direct video post, uploads chunks, and polls the publish status.

- The user must authorize `video.publish`; app product configuration must enable Direct Post. Upload-to-inbox (`video.upload`) is a different user-finishes-the-post flow and is not the same as direct automatic publishing.
- Until TikTok audits/approves the app for Direct Post, direct posts are private-only, regardless of the visibility the user selected.
- TikTok imposes per-user daily posting limits and application active-user limits; the API can return rate-limit/capacity errors even when OAuth succeeds.
- Videos must meet current media requirements. The worker uploads in 10 MB chunks; photo posting, CML discovery, and the upload-to-inbox flow are not implemented.
- Refresh tokens rotate. Persist the replacement token atomically; the previously supplied token is no longer valid.
- A provider request can be accepted while the final post remains processing. The queue worker keeps its lease alive while polling. If the provider reports an ambiguous terminal result, operators must reconcile the publish ID instead of blindly resending the content.

Official references:

- [Content Posting API overview](https://developers.tiktok.com/docs/en/content-posting-api-overview)
- [Direct Post guide](https://developers.tiktok.com/docs/en/content-posting-api-get-started)
- [Query Creator Info](https://developers.tiktok.com/doc/content-posting-api-reference-query-creator-info)
- [Get a user access token](https://developers.tiktok.com/docs/en/oauth-get-a-user-access-token)
- [Login Kit overview](https://developers.tiktok.com/docs/en/login-kit-overview)

## WhatsApp Business

The system does **not** implement WhatsApp Status publishing. The Cloud API is for supported business messaging, including approved templates and policy-compliant conversations; it is not a general Status publisher. Any future messaging adapter must enforce opt-in, approved templates and applicable messaging windows, verify webhook signatures, and distinguish accepted, delivered, and read states.

## Trend signals and generated content

There is no production trend provider configured by default. `TrendRefreshWorker` accepts explicit provider adapters; use official APIs, licensed data providers, or other permitted sources only. Do not scrape logged-in feeds, bypass rate limits, or claim a signal is trending unless a permitted source supports it. The generator is currently a deterministic mock provider; production content generation requires a configured model provider, data retention controls, schema validation, repair, and user review before scheduling.

## Delivery guarantees and human control

The queue has idempotency keys, row-lock claiming, attempt limits, retry backoff, dead-lettering, and renewable visibility leases. These provide durable work scheduling, not mathematical exactly-once external side effects: a process can lose its connection after a platform accepts a post but before the database records success. Production operations need provider-ID reconciliation for ambiguous attempts. Do not automatically retry an ambiguous publish unless the platform adapter can confirm the earlier operation did not succeed.

Content remains a draft until a user schedules it. The UI does not bypass platform-specific privacy controls, and the server rejects TikTok queue entries without explicit per-post consent and an allowed privacy level.
