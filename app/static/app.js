const authView = document.querySelector("#auth-view");
const authDialog = document.querySelector("#auth-dialog");
const appShell = document.querySelector("#app-shell");
const authMessage = document.querySelector("#auth-message");
const statusMessage = document.querySelector("#status");
const workspaceSelect = document.querySelector("#workspace");
const drafts = document.querySelector("#drafts");
const platformNames = { instagram: "Instagram", tiktok: "TikTok", whatsapp: "WhatsApp" };

const isFilePreview = window.location.protocol === "file:";
if (isFilePreview) {
  authMessage.textContent = "Open the hosted Social Studio website to sign in and use your workspace.";
  authMessage.classList.add("error");
  document.querySelectorAll("#auth-view button").forEach((button) => { button.disabled = true; });
}

async function api(path, { method = "GET", body, formData, retryAuth = true } = {}) {
  const headers = {};
  if (body !== undefined) headers["content-type"] = "application/json";
  if (method !== "GET") headers["x-socialstudio-request"] = "1";
  const response = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: formData || (body === undefined ? undefined : JSON.stringify(body)),
  });
  if (response.status === 401 && retryAuth && path !== "/api/auth/login") {
    const refreshed = await fetch("/api/auth/refresh", {
      method: "POST",
      credentials: "same-origin",
    });
    if (refreshed.ok) return api(path, { method, body, formData, retryAuth: false });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

function showMessage(element, message, isError = false) {
  element.textContent = message;
  element.classList.toggle("error", isError);
}

function setAuthenticated(email) {
  if (authDialog.open) authDialog.close();
  authView.hidden = true;
  appShell.hidden = false;
  document.querySelector("#user-email").textContent = email || "Signed in";
}

async function loadWorkspaces() {
  const { items } = await api("/api/workspaces");
  workspaceSelect.replaceChildren();
  for (const workspace of items) {
    const option = document.createElement("option");
    option.value = workspace.id;
    option.textContent = workspace.name;
    workspaceSelect.append(option);
  }
  if (!items.length) {
    const created = await api("/api/workspaces", {
      method: "POST",
      body: { name: "My workspace" },
    });
    const option = document.createElement("option");
    option.value = created.id;
    option.textContent = created.name;
    workspaceSelect.append(option);
  }
  await loadBrandVoice();
}

async function loadBrandVoice() {
  if (!workspaceSelect.value) return;
  const voice = await api(`/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/brand-voice`);
  document.querySelector("#voice-tone").value = voice.tone || "";
}

async function loadConnections() {
  const config = await api("/api/config");
  if (config.mode === "mock") {
    document.querySelector("#login-email").value = config.mock_email || "";
    document.querySelectorAll(".connect-button").forEach((button) => {
      button.disabled = false;
      button.title = "Create a local mock account for UI testing";
    });
  } else {
    document.querySelectorAll(".connect-button").forEach((button) => {
      const available = Boolean(config.platform_connections[button.dataset.platform]);
      button.disabled = !available;
      button.title = available ? "Connect your account" : "Configure the platform app credentials first";
    });
  }
  const { items } = await api(
    `/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/accounts`
  );
  for (const button of document.querySelectorAll(".connect-button")) {
    const account = items.find((item) => item.platform === button.dataset.platform);
    const row = button.closest(".connection-row");
    row.querySelector(".connection-status").textContent =
      account?.connection_status === "connected" ? "Connected" : "Not connected";
    if (account?.connection_status === "connected") button.textContent = "Connected";
    else button.textContent = "Connect";
  }
}

function localDateTimeOneHourAhead() {
  const date = new Date(Date.now() + 60 * 60 * 1000);
  date.setMinutes(Math.ceil(date.getMinutes() / 15) * 15, 0, 0);
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}

function addDraft(draft) {
  const card = document.createElement("article");
  card.className = "panel draft-card";
  const head = document.createElement("div");
  head.className = "draft-card-head";
  const title = document.createElement("h3");
  title.textContent = platformNames[draft.content.platform] || draft.content.platform;
  const format = document.createElement("span");
  format.className = "quiet-badge";
  format.textContent = draft.content.format;
  head.append(title, format);

  const caption = document.createElement("p");
  caption.className = "caption";
  caption.textContent = draft.content.caption;
  const script = document.createElement("p");
  script.textContent = draft.content.script || "Text-first content";
  const hashtags = document.createElement("p");
  hashtags.className = "meta";
  hashtags.textContent = (draft.content.hashtags || []).join(" ");
  card.append(head, caption, script, hashtags);

  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Hook, variants & ad copy";
  const hook = document.createElement("p");
  hook.textContent = `Hook · ${draft.content.hook.category}: ${draft.content.hook.text}`;
  details.append(summary, hook);
  for (const variant of draft.content.variants || []) {
    const item = document.createElement("p");
    item.textContent = variant;
    details.append(item);
  }
  for (const ad of draft.content.business_ads || []) {
    const item = document.createElement("p");
    item.textContent = `${ad.headline} — ${ad.primary_text} (${ad.cta})`;
    details.append(item);
  }
  card.append(details);

  const schedule = document.createElement("div");
  schedule.className = "schedule-controls";
  const time = document.createElement("input");
  time.type = "datetime-local";
  time.value = localDateTimeOneHourAhead();
  time.setAttribute("aria-label", `Schedule ${draft.content.platform} post`);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "button primary";
  button.textContent = "Schedule";
  let tiktokInfo;
  let tiktokSettings;
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      if (!time.value || new Date(time.value) <= new Date()) {
        throw new Error("Choose a publishing time in the future.");
      }
      const { items } = await api(
        `/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/accounts`
      );
      const account = items.find(
        (item) => item.platform === draft.content.platform && item.connection_status === "connected"
      );
      if (!account) throw new Error(`Connect a ${platformNames[draft.content.platform]} account first.`);
      let platformOptions = {};
      if (draft.content.platform === "tiktok") {
        if (!tiktokInfo) {
          tiktokInfo = await api(
            `/api/social/accounts/${encodeURIComponent(account.id)}/creator-info?workspace_id=${encodeURIComponent(workspaceSelect.value)}`
          );
          tiktokSettings = document.createElement("div");
          tiktokSettings.className = "tiktok-settings";
          const privacyLabel = document.createElement("label");
          privacyLabel.textContent = "TikTok visibility";
          const privacy = document.createElement("select");
          privacy.className = "tiktok-privacy";
          privacyLabel.append(privacy);
          for (const option of tiktokInfo.privacy_level_options || []) {
            const item = document.createElement("option");
            item.value = option;
            item.textContent = option.replaceAll("_", " ").toLowerCase();
            privacy.append(item);
          }
          const consentLabel = document.createElement("label");
          consentLabel.className = "consent-option";
          const consent = document.createElement("input");
          consent.type = "checkbox";
          consent.className = "tiktok-consent";
          consentLabel.append(
            consent,
            document.createTextNode(" I reviewed these settings and authorize this post.")
          );
          const creator = document.createElement("p");
          creator.className = "hint";
          creator.textContent =
            `Posting to @${tiktokInfo.creator_username || "your account"} · max video ${tiktokInfo.max_video_post_duration_sec || "account"} seconds.`;
          tiktokSettings.append(creator, privacyLabel, consentLabel);
          schedule.before(tiktokSettings);
          button.disabled = false;
          showMessage(statusMessage, "Review TikTok visibility and confirm consent before scheduling.");
          return;
        }
        const consent = tiktokSettings.querySelector(".tiktok-consent").checked;
        if (!consent) throw new Error("TikTok requires your explicit consent before scheduling.");
        platformOptions = {
          consent,
          privacy_level: tiktokSettings.querySelector(".tiktok-privacy").value,
          disable_comment: Boolean(tiktokInfo.comment_disabled),
          disable_duet: Boolean(tiktokInfo.duet_disabled),
          disable_stitch: Boolean(tiktokInfo.stitch_disabled),
        };
      }
      await api("/api/queue", {
        method: "POST",
        body: {
          workspace_id: workspaceSelect.value,
          draft_id: draft.id,
          social_account_id: account.id,
          scheduled_at: new Date(time.value).toISOString(),
          idempotency_key: crypto.randomUUID(),
          platform_options: platformOptions,
        },
      });
      button.textContent = "Scheduled ✓";
      showMessage(statusMessage, "Scheduled. The server worker will publish at the selected time.");
    } catch (error) {
      button.disabled = false;
      showMessage(statusMessage, error.message, true);
    }
  });
  schedule.append(time, button);
  card.append(schedule);
  drafts.prepend(card);
  document.querySelector("#draft-count").textContent =
    `${drafts.querySelectorAll(".draft-card").length} DRAFTS`;
  drafts.querySelector(".empty-state")?.remove();
}

function selectAuthMode(mode) {
  const isLogin = mode === "login";
  document.querySelector("#login-tab").classList.toggle("active", isLogin);
  document.querySelector("#signup-tab").classList.toggle("active", !isLogin);
  document.querySelector("#login-tab").setAttribute("aria-selected", String(isLogin));
  document.querySelector("#signup-tab").setAttribute("aria-selected", String(!isLogin));
  document.querySelector("#login-form").hidden = !isLogin;
  document.querySelector("#signup-form").hidden = isLogin;
  showMessage(authMessage, "");
}

function openAuth(mode) {
  selectAuthMode(mode);
  if (!authDialog.open) authDialog.showModal();
  document.querySelector(mode === "login" ? "#login-email" : "#signup-name").focus();
}

document.querySelector("#open-signin").addEventListener("click", () => openAuth("login"));
document.querySelector("#open-signup").addEventListener("click", () => openAuth("signup"));
document.querySelector("#close-auth").addEventListener("click", () => authDialog.close());
document.querySelector("#login-tab").addEventListener("click", () => selectAuthMode("login"));
document.querySelector("#signup-tab").addEventListener("click", () => selectAuthMode("signup"));
authDialog.addEventListener("click", (event) => {
  if (event.target === authDialog) authDialog.close();
});

document.querySelector("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    const session = await api("/api/auth/login", {
      method: "POST",
      retryAuth: false,
      body: {
        email: document.querySelector("#login-email").value,
        password: document.querySelector("#login-password").value,
      },
    });
    if (!session.authenticated) throw new Error("Confirm your email before signing in.");
    setAuthenticated(session.user?.email);
    await loadWorkspaces();
  } catch (error) {
    showMessage(authMessage, error.message, true);
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#signup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    const result = await api("/api/auth/signup", {
      method: "POST",
      retryAuth: false,
      body: {
        display_name: document.querySelector("#signup-name").value,
        email: document.querySelector("#signup-email").value,
        password: document.querySelector("#signup-password").value,
      },
    });
    if (result.authenticated) {
      const session = await api("/api/auth/me");
      setAuthenticated(session.user?.email);
      await loadWorkspaces();
    } else {
      showMessage(authMessage, result.message || "Check your email to confirm your account.");
    }
  } catch (error) {
    showMessage(authMessage, error.message, true);
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#logout").addEventListener("click", async () => {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  appShell.hidden = true;
  authView.hidden = false;
});

document.querySelector("#new-workspace").addEventListener("click", async () => {
  const name = window.prompt("Name your workspace");
  if (!name?.trim()) return;
  try {
    const workspace = await api("/api/workspaces", {
      method: "POST",
      body: { name: name.trim() },
    });
    const option = document.createElement("option");
    option.value = workspace.id;
    option.textContent = workspace.name;
    workspaceSelect.append(option);
    workspaceSelect.value = workspace.id;
    await loadBrandVoice();
    await loadConnections();
  } catch (error) {
    showMessage(statusMessage, error.message, true);
  }
});

workspaceSelect.addEventListener("change", () => loadBrandVoice().catch((error) => {
  showMessage(statusMessage, error.message, true);
}));
workspaceSelect.addEventListener("change", () => loadConnections().catch((error) => {
  showMessage(statusMessage, error.message, true);
}));

document.querySelectorAll(".connect-button").forEach((button) => {
  button.addEventListener("click", async () => {
    try {
      if (button.disabled) return;
      const config = await api("/api/config");
      if (config.mode === "mock") {
        await api("/api/accounts/mock", {
          method: "POST",
          body: {
            workspace_id: workspaceSelect.value,
            platform: button.dataset.platform,
            external_account_id: `demo-${button.dataset.platform}`,
          },
        });
        await loadConnections();
        showMessage(statusMessage, "Mock account connected. This does not publish to a real profile.");
      } else {
        window.location.assign(
          `/api/social/${button.dataset.platform}/connect?workspace_id=${encodeURIComponent(workspaceSelect.value)}`
        );
      }
    } catch (error) {
      showMessage(statusMessage, error.message, true);
    }
  });
});

document.querySelector("#save-voice").addEventListener("click", async () => {
  try {
    await api(`/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/brand-voice`, {
      method: "PUT",
      body: { voice_name: "My brand voice", tone: document.querySelector("#voice-tone").value },
    });
    showMessage(statusMessage, "Brand voice saved for this workspace.");
  } catch (error) {
    showMessage(statusMessage, error.message, true);
  }
});

document.querySelector("#generate-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const selectedPlatforms = [...document.querySelectorAll('input[name="platform"]:checked')]
    .map((input) => input.value);
  if (!selectedPlatforms.length) {
    showMessage(statusMessage, "Choose at least one channel.", true);
    return;
  }
  const button = event.currentTarget.querySelector('button[type="submit"]');
  button.disabled = true;
  showMessage(statusMessage, "Shaping your drafts…");
  try {
    const file = document.querySelector("#media-file").files[0];
    let asset;
    if (file) {
      const formData = new FormData();
      formData.set("workspace_id", workspaceSelect.value);
      formData.set("title", document.querySelector("#idea-title").value.trim() || file.name);
      formData.set("source_text", document.querySelector("#idea").value);
      formData.set("file", file);
      asset = await api("/api/assets/upload", { method: "POST", formData });
    } else {
      asset = await api("/api/assets", {
        method: "POST",
        body: {
          workspace_id: workspaceSelect.value,
          title: document.querySelector("#idea-title").value.trim()
            || document.querySelector("#idea").value.trim().slice(0, 180)
            || "Untitled idea",
          text: document.querySelector("#idea").value,
        },
      });
    }
    const result = await api("/api/drafts/generate", {
      method: "POST",
      body: {
        workspace_id: workspaceSelect.value,
        source_asset_id: asset.id,
        platforms: selectedPlatforms,
        goal: document.querySelector("#goal").value,
      },
    });
    result.forEach(addDraft);
    showMessage(statusMessage, `${result.length} draft${result.length === 1 ? "" : "s"} ready for your review.`);
  } catch (error) {
    showMessage(statusMessage, error.message, true);
  } finally {
    button.disabled = false;
  }
});

async function initialize() {
  if (isFilePreview) return;
  try {
    const session = await api("/api/auth/me");
    setAuthenticated(session.user?.email);
    await loadWorkspaces();
  } catch {
    authView.hidden = false;
    appShell.hidden = true;
  }
}

initialize();
