const authView = document.querySelector("#auth-view");
const authDialog = document.querySelector("#auth-dialog");
const appShell = document.querySelector("#app-shell");
const authMessage = document.querySelector("#auth-message");
const authStorageNote = document.querySelector("#auth-storage-note");
const mockAuthNote = document.querySelector("#mock-auth-note");
const statusMessage = document.querySelector("#status");
const workspaceSelect = document.querySelector("#workspace");
const drafts = document.querySelector("#drafts");
const queueItems = document.querySelector("#queue-items");
const feedbackItems = document.querySelector("#feedback-items");
const platformNames = { instagram: "Instagram", tiktok: "TikTok", whatsapp: "WhatsApp" };
let currentAccounts = [];
let currentDrafts = [];
let currentQueue = [];
let currentVoice = {};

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
  await loadConnections();
  await loadDrafts();
  await loadQueue();
  await loadFeedback();
  await updateOnboarding();
}

async function loadBrandVoice() {
  if (!workspaceSelect.value) return;
  const voice = await api(`/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/brand-voice`);
  currentVoice = voice;
  document.querySelector("#voice-name").value = voice.voice_name || "Default";
  document.querySelector("#voice-tone").value = voice.tone || "";
  const selector = document.querySelector("#brand-presets");
  selector.replaceChildren(new Option("Choose a saved voice", ""));
  for (const preset of voice.settings?.presets || []) {
    selector.append(new Option(preset.name, preset.name));
  }
}

async function loadConnections() {
  const config = await api("/api/config");
  const generateButton = document.querySelector('#generate-form button[type="submit"]');
  generateButton.disabled = !config.ai_generation;
  generateButton.title = config.ai_generation
    ? ""
    : "Configure OPENAI_API_KEY on the server to enable draft generation";
  if (config.mode === "mock") {
    document.querySelectorAll(".connect-button").forEach((button) => {
      button.disabled = true;
      button.title = "Mock mode cannot connect real social accounts";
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
  currentAccounts = items;
  for (const button of document.querySelectorAll(".connect-button")) {
    const platformAccounts = items.filter((item) => item.platform === button.dataset.platform);
    const row = button.closest(".connection-row");
    const accountList = row.querySelector(".connection-accounts");
    accountList.replaceChildren();
    if (!platformAccounts.length) {
      const empty = document.createElement("span");
      empty.className = "connection-status";
      empty.textContent = "No account connected";
      accountList.append(empty);
    } else {
      for (const account of platformAccounts) {
        const accountRow = document.createElement("div");
        accountRow.className = "connection-account";
        const name = document.createElement("span");
        name.textContent = account.display_name || account.external_account_id;
        const state = document.createElement("span");
        state.className = "connection-account-state";
        state.textContent = account.connection_status === "connected"
          ? "Ready to publish"
          : "Reconnect required";
        accountRow.append(name, state);
        accountList.append(accountRow);
      }
    }
    button.textContent = platformAccounts.length ? "Add account" : "Connect";
  }
  return items;
}

async function loadDrafts() {
  const { items } = await api(
    `/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/drafts`
  );
  currentDrafts = items;
  drafts.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    const icon = document.createElement("span");
    icon.className = "empty-icon";
    icon.textContent = "✳";
    const title = document.createElement("h3");
    title.textContent = "Your next idea starts here";
    const copy = document.createElement("p");
    copy.textContent = "Drafts will appear here, ready for your review.";
    empty.append(icon, title, copy);
    drafts.append(empty);
  } else {
    for (const draft of [...items].reverse()) addDraft(draft);
  }
  document.querySelector("#draft-count").textContent = `${items.length} DRAFT${items.length === 1 ? "" : "S"}`;
  return items;
}

async function loadQueue() {
  const { items } = await api(
    `/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/queue`
  );
  currentQueue = items;
  queueItems.replaceChildren();
  document.querySelector("#queue-count").textContent = `${items.length} POST${items.length === 1 ? "" : "S"}`;
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "Your scheduled posts will appear here.";
    queueItems.append(empty);
    return items;
  }
  const days = new Map();
  for (const job of items) {
    const jobDate = new Date(job.scheduled_at);
    const dayLabel = jobDate.toLocaleDateString(undefined, {
      weekday: "long",
      month: "short",
      day: "numeric",
      year: "numeric",
    });
    let day = days.get(dayLabel);
    if (!day) {
      day = document.createElement("section");
      day.className = "queue-day";
      const dayHeading = document.createElement("h3");
      dayHeading.textContent = dayLabel;
      day.append(dayHeading);
      days.set(dayLabel, day);
      queueItems.append(day);
    }
    const row = document.createElement("article");
    row.className = `queue-item queue-${job.status}`;
    const heading = document.createElement("div");
    heading.className = "queue-item-heading";
    const platform = document.createElement("strong");
    platform.textContent = platformNames[job.platform] || job.platform || "Post";
    const state = document.createElement("span");
    state.className = "queue-status";
    state.textContent = job.status.replaceAll("_", " ");
    heading.append(platform, state);
    const details = document.createElement("p");
    const when = new Date(job.scheduled_at).toLocaleString();
    details.textContent = `${when} · ${job.account_name}`;
    row.append(heading, details);
    if (job.caption) {
      const caption = document.createElement("p");
      caption.textContent = job.caption;
      row.append(caption);
    }
    if (job.last_error) {
      const error = document.createElement("p");
      error.className = "queue-error";
      error.textContent = job.last_error;
      row.append(error);
    }
    if (job.status === "failed" || job.status === "dead_letter") {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "button secondary";
      retry.textContent = "Retry now";
      retry.addEventListener("click", async () => {
        retry.disabled = true;
        try {
          await api(
            `/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/queue/${encodeURIComponent(job.id)}/retry`,
            { method: "POST", body: {} }
          );
          await loadQueue();
          await updateOnboarding();
          showMessage(statusMessage, "Post returned to the queue and will retry shortly.");
        } catch (error) {
          retry.disabled = false;
          showMessage(statusMessage, error.message, true);
        }
      });
      row.append(retry);
    }
    day.append(row);
  }
  for (const card of drafts.querySelectorAll(".draft-card")) {
    const pending = items.some((job) =>
      job.draft_id === card.dataset.draftId
      && ["queued", "retry", "processing"].includes(job.status)
    );
    if (pending) {
      const selection = card.querySelector(".draft-selection input");
      const schedule = card.querySelector(".schedule-controls button");
      selection.disabled = true;
      schedule.disabled = true;
      schedule.textContent = "Already scheduled";
    }
  }
  return items;
}

async function loadFeedback() {
  const workspaceId = encodeURIComponent(workspaceSelect.value);
  const { items } = await api(`/api/workspaces/${workspaceId}/feedback/top?limit=5`);
  feedbackItems.replaceChildren();
  document.querySelector("#feedback-export").href =
    `/api/workspaces/${workspaceId}/feedback/export?limit=1000`;
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "Performance insights will appear after your posts collect metrics.";
    feedbackItems.append(empty);
    return items;
  }
  for (const item of items) {
    const row = document.createElement("article");
    row.className = "feedback-item";
    const heading = document.createElement("strong");
    heading.textContent = `${platformNames[item.platform] || item.platform} · ${item.format}`;
    const score = document.createElement("span");
    score.textContent = `Score ${Number(item.performance_score).toFixed(1)}`;
    const hook = item.features?.hook_category;
    const tags = item.features?.hashtags || [];
    const metrics = item.metrics || item.post_metrics || item;
    const windowName = item.collection_window || metrics.collection_window || "Latest";
    const summary = document.createElement("p");
    summary.textContent =
      `${windowName} results · reach ${metrics.reach || 0} · saves ${metrics.saves || 0} · shares ${metrics.shares || 0}`
      + (hook ? ` · ${hook} hook` : "")
      + (tags.length ? ` · ${tags.slice(0, 3).join(" ")}` : "");
    row.append(heading, score, summary);
    feedbackItems.append(row);
  }
  const top = items[0];
  const topHook = top.features?.hook_category;
  const recommendation = document.createElement("p");
  recommendation.className = "feedback-recommendation";
  recommendation.textContent = topHook
    ? `Try another ${topHook.replaceAll("_", " ")} hook: it appears on your highest-scoring ${top.format} post. Compare its next result before making it a rule.`
    : `Your highest-scoring recent post reached ${top.post_metrics?.reach || top.metrics?.reach || top.reach || 0}. Keep testing one change at a time.`;
  feedbackItems.prepend(recommendation);
  return items;
}

async function updateOnboarding() {
  const states = {
    voice: Boolean(currentVoice.tone?.trim()),
    account: currentAccounts.some((account) => account.connection_status === "connected"),
    draft: currentDrafts.length > 0,
    schedule: currentQueue.some((job) => ["queued", "processing", "published"].includes(job.status)),
  };
  let complete = 0;
  for (const [step, ready] of Object.entries(states)) {
    const item = document.querySelector(`[data-onboarding-step="${step}"]`);
    item.classList.toggle("complete", ready);
    if (ready) complete += 1;
  }
  document.querySelector("#onboarding-progress").textContent = `${complete} OF 4 READY`;
  document.querySelector("#studio-readiness").textContent =
    complete === 4 ? "Your studio is ready" : `${4 - complete} setup steps left`;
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
  card.dataset.draftId = draft.id;
  card.dataset.platform = draft.content.platform;
  const head = document.createElement("div");
  head.className = "draft-card-head";
  const selection = document.createElement("label");
  selection.className = "draft-selection";
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.setAttribute("aria-label", `Select ${platformNames[draft.content.platform]} draft`);
  selection.append(checkbox, document.createTextNode("Select"));
  const title = document.createElement("h3");
  title.textContent = platformNames[draft.content.platform] || draft.content.platform;
  const format = document.createElement("span");
  format.className = "quiet-badge";
  format.textContent = draft.content.format;
  head.append(selection, title, format);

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
  const destinationControl = document.createElement("div");
  destinationControl.className = "destination-control";
  const destinationLabel = document.createElement("label");
  destinationLabel.textContent = `Publish this ${platformNames[draft.content.platform]} post to`;
  const destination = document.createElement("select");
  destination.setAttribute("aria-label", `Select ${platformNames[draft.content.platform]} account`);
  destination.required = true;
  destination.disabled = true;
  const loadingOption = document.createElement("option");
  loadingOption.value = "";
  loadingOption.textContent = "Loading connected accounts…";
  destination.append(loadingOption);
  const destinationHint = document.createElement("p");
  destinationHint.className = "destination-hint";
  destinationControl.append(destinationLabel, destination, destinationHint);
  let tiktokInfo;
  let tiktokInfoAccountId;
  let tiktokSettings;
  function updateDestinationOptions(accounts) {
    const previousSelection = destination.value;
    const connected = accounts.filter(
      (item) => item.platform === draft.content.platform && item.connection_status === "connected"
    );
    destination.replaceChildren();
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = connected.length
      ? "Choose a connected account"
      : "No connected account — connect one below";
    destination.append(placeholder);
    for (const account of connected) {
      const option = document.createElement("option");
      option.value = account.id;
      option.textContent = account.display_name || account.external_account_id;
      destination.append(option);
    }
    destination.disabled = connected.length === 0;
    if (connected.some((account) => account.id === previousSelection)) {
      destination.value = previousSelection;
    } else if (connected.length === 1) {
      destination.value = connected[0].id;
    }
    destinationHint.textContent = connected.length > 1
      ? "Choose the exact account that should receive this post."
      : connected.length === 1
        ? "This connected account will receive the scheduled post."
        : "Connect the matching social account in the Connected accounts section.";
  }
  async function reloadDestinationOptions() {
    const { items } = await api(
      `/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/accounts`
    );
    updateDestinationOptions(items);
    return items;
  }
  destination.addEventListener("change", () => {
    tiktokInfo = undefined;
    tiktokInfoAccountId = undefined;
    if (tiktokSettings) {
      tiktokSettings.remove();
      tiktokSettings = undefined;
    }
  });
  reloadDestinationOptions().catch((error) => {
    destination.replaceChildren();
    const failed = document.createElement("option");
    failed.value = "";
    failed.textContent = "Could not load accounts";
    destination.append(failed);
    destinationHint.textContent = error.message;
  });

  document.querySelector("#refresh-queue").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await loadQueue();
      await updateOnboarding();
      showMessage(statusMessage, "Publishing queue refreshed.");
    } catch (error) {
      showMessage(statusMessage, error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  const time = document.createElement("input");
  time.type = "datetime-local";
  time.value = localDateTimeOneHourAhead();
  time.setAttribute("aria-label", `Schedule ${draft.content.platform} post`);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "button primary";
  button.textContent = "Schedule";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      if (draft.content.platform === "whatsapp") {
        throw new Error("WhatsApp Status publishing is not supported; this draft can be copied for manual sharing.");
      }
      if (!time.value || new Date(time.value) <= new Date()) {
        throw new Error("Choose a publishing time in the future.");
      }
      const items = await reloadDestinationOptions();
      const account = items.find(
        (item) => item.id === destination.value
          && item.platform === draft.content.platform
          && item.connection_status === "connected"
      );
      if (!account) {
        throw new Error(`Choose a connected ${platformNames[draft.content.platform]} account before scheduling.`);
      }
      let platformOptions = {};
      if (draft.content.platform === "tiktok") {
        if (!tiktokInfo || tiktokInfoAccountId !== account.id) {
          tiktokInfo = await api(
            `/api/social/accounts/${encodeURIComponent(account.id)}/creator-info?workspace_id=${encodeURIComponent(workspaceSelect.value)}`
          );
          tiktokInfoAccountId = account.id;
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
          if (!privacy.options.length) {
            throw new Error("TikTok did not provide any allowed visibility settings for this account.");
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
      await loadQueue();
      await updateOnboarding();
      showMessage(statusMessage, "Scheduled. The server worker will publish at the selected time.");
    } catch (error) {
      button.disabled = false;
      showMessage(statusMessage, error.message, true);
    }
  });
  schedule.append(destinationControl, time, button);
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
      if (result.account_persistence === "process-memory") {
        showMessage(statusMessage, result.message);
      }
    } else {
      showMessage(authMessage, result.message || "Check your email to confirm your account.");
    }
  } catch (error) {
    showMessage(authMessage, error.message, true);
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#schedule-selected").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const selected = [...drafts.querySelectorAll(".draft-card")]
    .filter((card) => card.querySelector(".draft-selection input").checked);
  if (!selected.length) {
    showMessage(statusMessage, "Select one or more drafts first.", true);
    return;
  }
  button.disabled = true;
  const results = await Promise.allSettled(selected.map(async (card) => {
    const platform = card.dataset.platform;
    if (platform !== "instagram") {
      throw new Error(
        platform === "tiktok"
          ? "Schedule TikTok drafts individually after reviewing creator settings and consent."
          : "WhatsApp Status publishing is not supported; this draft can be copied for manual sharing."
      );
    }
    const destination = card.querySelector(".destination-control select").value;
    const scheduledAt = card.querySelector('input[type="datetime-local"]').value;
    if (!destination) throw new Error("Choose a connected account on each selected draft.");
    if (!scheduledAt || new Date(scheduledAt) <= new Date()) {
      throw new Error("Choose a future publishing time on each selected draft.");
    }
    const account = currentAccounts.find(
      (item) => item.id === destination && item.platform === platform
        && item.connection_status === "connected"
    );
    if (!account) throw new Error("A selected draft's account is no longer connected.");
    await api("/api/queue", {
      method: "POST",
      body: {
        workspace_id: workspaceSelect.value,
        draft_id: card.dataset.draftId,
        social_account_id: account.id,
        scheduled_at: new Date(scheduledAt).toISOString(),
        idempotency_key: crypto.randomUUID(),
        platform_options: {},
      },
    });
    card.querySelector(".schedule-controls button").textContent = "Scheduled ✓";
    card.querySelector(".schedule-controls button").disabled = true;
    card.querySelector(".draft-selection input").checked = false;
  }));
  const succeeded = results.filter((result) => result.status === "fulfilled").length;
  const errors = results
    .filter((result) => result.status === "rejected")
    .map((result) => result.reason.message);
  await loadQueue();
  await updateOnboarding();
  button.disabled = false;
  showMessage(
    statusMessage,
    `${succeeded} scheduled; ${errors.length} not scheduled.${errors.length ? ` ${errors.join(" ")}` : ""}`,
    errors.length > 0
  );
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

workspaceSelect.addEventListener("change", async () => {
  try {
    await loadBrandVoice();
    await loadConnections();
    await loadDrafts();
    await loadQueue();
    await loadFeedback();
    await updateOnboarding();
  } catch (error) {
    showMessage(statusMessage, error.message, true);
  }
});

document.querySelectorAll(".connect-button").forEach((button) => {
  button.addEventListener("click", async () => {
    try {
      if (button.disabled) return;
      const config = await api("/api/config");
      if (config.mode === "mock") {
        throw new Error("Real social account connections require Supabase mode and platform credentials.");
      }
      window.location.assign(
        `/api/social/${button.dataset.platform}/connect?workspace_id=${encodeURIComponent(workspaceSelect.value)}`
      );
    } catch (error) {
      showMessage(statusMessage, error.message, true);
    }
  });
});

document.querySelector("#save-voice").addEventListener("click", async () => {
  try {
    await api(`/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/brand-voice`, {
      method: "PUT",
      body: {
        voice_name: document.querySelector("#voice-name").value.trim() || "Default",
        tone: document.querySelector("#voice-tone").value,
        settings: currentVoice.settings || {},
      },
    });
    await loadBrandVoice();
    await updateOnboarding();
    showMessage(statusMessage, "Brand voice saved for this workspace.");
  } catch (error) {
    showMessage(statusMessage, error.message, true);
  }
});

document.querySelector("#brand-presets").addEventListener("change", (event) => {
  const preset = (currentVoice.settings?.presets || [])
    .find((item) => item.name === event.currentTarget.value);
  if (!preset) return;
  document.querySelector("#voice-name").value = preset.name;
  document.querySelector("#voice-tone").value = preset.tone;
});

document.querySelector("#save-preset").addEventListener("click", async () => {
  const name = window.prompt("Name this brand voice preset")?.trim();
  if (!name) return;
  try {
    const presets = currentVoice.settings?.presets || [];
    const updated = [
      ...presets.filter((preset) => preset.name.toLowerCase() !== name.toLowerCase()),
      { name, tone: document.querySelector("#voice-tone").value },
    ];
    await api(`/api/workspaces/${encodeURIComponent(workspaceSelect.value)}/brand-voice`, {
      method: "PUT",
      body: {
        voice_name: name,
        tone: document.querySelector("#voice-tone").value,
        settings: { ...(currentVoice.settings || {}), presets: updated },
      },
    });
    await loadBrandVoice();
    document.querySelector("#brand-presets").value = name;
    await updateOnboarding();
    showMessage(statusMessage, `Saved “${name}” as a brand voice preset.`);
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
    await loadDrafts();
    await updateOnboarding();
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
    const authConfig = await api("/api/auth/config", { retryAuth: false });
    if (authConfig.account_persistence === "process-memory") {
      authStorageNote.textContent =
        "This server is in local mock mode. Accounts are kept only in memory, are not saved to Supabase, and are lost when the server restarts. Configure APP_MODE=supabase and valid Supabase credentials for persistent accounts.";
      authStorageNote.hidden = false;
      mockAuthNote.hidden = false;
    } else if (!authConfig.configured) {
      authStorageNote.textContent =
        "Supabase is not configured yet. Sign-up and sign-in need SUPABASE_URL, SUPABASE_ANON_KEY, SUPABASE_SERVICE_ROLE_KEY, and TOKEN_ENCRYPTION_KEY in the server environment.";
      authStorageNote.hidden = false;
    } else if (!authConfig.ai_generation) {
      authStorageNote.textContent =
        "Account storage is ready. Add OPENAI_API_KEY on the server to enable real AI draft generation.";
      authStorageNote.hidden = false;
    }
  } catch (error) {
    authStorageNote.textContent = `Could not verify account storage mode: ${error.message}`;
    authStorageNote.hidden = false;
  }
  try {
    const session = await api("/api/auth/me");
    setAuthenticated(session.user?.email);
    await loadWorkspaces();
    const connectedPlatform = new URLSearchParams(window.location.search).get("social_connected");
    if (connectedPlatform && platformNames[connectedPlatform]) {
      showMessage(statusMessage, `${platformNames[connectedPlatform]} account connected. Select it as the destination when scheduling.`);
      window.history.replaceState({}, "", window.location.pathname);
    }
  } catch {
    authView.hidden = false;
    appShell.hidden = true;
  }
}

initialize();
