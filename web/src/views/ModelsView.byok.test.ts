import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { createApp, h, nextTick } from "vue";
import AtlasToastHost from "@/components/feedback/AtlasToastHost.vue";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import { useLlmStore } from "@/stores/llm";
import ModelsView from "@/views/ModelsView.vue";

afterEach(() => {
  const toast = useToast();
  for (const item of [...toast.items]) toast.dismiss(item.id);
  vi.restoreAllMocks();
});

it("manages BYOK providers from ModelsView and renders personal cards under their model family", async () => {
  const pinia = createPinia();
  useAuthStore(pinia).setSession("test-session", "alice");

  const platformModel = {
    id: "deepseek-flash",
    model_id: "deepseek-flash",
    credential_source: "platform",
    provider_id: "deepseek",
    display_name: "DeepSeek-V4.1-Flash",
    context_window: 300000,
  };
  const studioModels = [
    { model_id: "gemini-4-carbon", display_name: "Gemini 4 Carbon" },
    { model_id: "gemini-4-hydrogen", display_name: "Gemini 4 Hydrogen" },
  ];

  let saved: Record<string, unknown> | undefined;
  let studioSaved = false;
  let googleCloudConfigured = true;
  let customSaved: {
    provider_id: string;
    display_name: string;
    base_url: string;
    model_ids: string[];
  } | null = null;
  let failByokGet = false;

  const buildProviders = () => [
    {
      provider_id: "google-ai-studio",
      display_name: "Google AI Studio",
      credential_kind: "api_key",
      endpoint: "https://generativelanguage.googleapis.com/v1beta/openai",
      configurable: true,
      configured: studioSaved,
      requires_key: !studioSaved,
      models: studioModels,
      selected_model_ids: studioSaved ? ["gemini-4-hydrogen"] : [],
    },
    {
      provider_id: "google-cloud",
      display_name: "Google Cloud",
      credential_kind: "google_service_account",
      project_id: googleCloudConfigured ? "saved-project" : null,
      configurable: true,
      configured: googleCloudConfigured,
      requires_key: !googleCloudConfigured,
      models: [
        { model_id: "vertex-claude-opus-5-5", display_name: "Claude Opus 5.5" },
        { model_id: "vertex-gpt-6.2-sol", display_name: "GPT-6.2 Sol" },
        { model_id: "vertex-gemini-4-neon", display_name: "Gemini 4 Neon" },
      ],
      selected_model_ids: googleCloudConfigured ? ["vertex-claude-opus-5-5"] : [],
    },
    ...(customSaved
      ? [
          {
            provider_id: customSaved.provider_id,
            display_name: customSaved.display_name,
            credential_kind: "custom_openai",
            endpoint: customSaved.base_url,
            configurable: true,
            configured: true,
            requires_key: false,
            models: [
              {
                model_id: "deepseek-flash",
                display_name: "DeepSeek-V4.1-Flash",
                provider_id: "deepseek",
                provider_name: "DeepSeek",
              },
              {
                model_id: "gpt-6.2-sol",
                display_name: "GPT-6.2 Sol",
                provider_id: "openai",
                provider_name: "OpenAI",
              },
            ],
            selected_model_ids: customSaved.model_ids,
          },
        ]
      : []),
    {
      provider_id: "custom-openai",
      display_name: "Custom Endpoint (OpenAI)",
      credential_kind: "custom_openai",
      endpoint: null,
      configurable: true,
      configured: false,
      requires_key: true,
      models: [
        {
          model_id: "deepseek-flash",
          display_name: "DeepSeek-V4.1-Flash",
          provider_id: "deepseek",
          provider_name: "DeepSeek",
        },
        {
          model_id: "gpt-6.2-sol",
          display_name: "GPT-6.2 Sol",
          provider_id: "openai",
          provider_name: "OpenAI",
        },
      ],
      selected_model_ids: [],
    },
  ];

  const buildModels = () => [
    platformModel,
    ...(studioSaved
      ? [
          {
            id: "personal:gemini-4-hydrogen",
            model_id: "gemini-4-hydrogen",
            credential_source: "personal",
            provider_id: "google-ai-studio",
            display_name: "Gemini 4 Hydrogen",
            context_window: 300000,
          },
        ]
      : []),
    ...(googleCloudConfigured
      ? [
          {
            id: "personal:vertex-claude-opus-5-5",
            model_id: "vertex-claude-opus-5-5",
            credential_source: "personal",
            provider_id: "google-cloud-claude",
            display_name: "Claude Opus 5.5 (Google Cloud)",
            context_window: 300000,
          },
        ]
      : []),
    ...(customSaved
      ? [
          {
            id: `personal:${customSaved.provider_id}:deepseek-flash`,
            model_id: "deepseek-flash",
            credential_source: "personal",
            provider_id: customSaved.provider_id,
            provider_label: customSaved.display_name,
            display_name: "DeepSeek-V4.1-Flash",
            context_window: 300000,
          },
        ]
      : []),
  ];

  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const route = String(input);
    if (route === "/api/auth/llm-byok" && init?.method === "POST") {
      saved = JSON.parse(String(init.body));
      if (saved?.provider_id === "google-ai-studio") studioSaved = true;
      if (saved?.provider_id === "google-cloud") googleCloudConfigured = true;
      if (saved?.provider_id === "custom-openai") {
        customSaved = {
          provider_id: "custom-openai:deadbeef1234",
          display_name: String(saved.display_name || "relay.example.com"),
          base_url: String(saved.base_url),
          model_ids: (saved.model_ids as string[]) || [],
        };
        return Response.json({ stored: true, provider_id: customSaved.provider_id });
      }
      return Response.json({ stored: true, provider_id: saved?.provider_id });
    }
    if (route === "/api/auth/llm-byok/google-cloud" && init?.method === "DELETE") {
      googleCloudConfigured = false;
      return new Response(null, { status: 204 });
    }
    if (route === "/api/auth/llm-byok") {
      if (failByokGet) return Response.json({}, { status: 500 });
      return Response.json({ available: true, providers: buildProviders() });
    }
    if (route === "/api/auth/llm-models") {
      return Response.json({ items: buildModels() });
    }
    return Response.json({});
  });

  const root = document.createElement("div");
  document.body.appendChild(root);
  const app = createApp({ render: () => [h(AtlasToastHost), h(ModelsView)] }).use(pinia);
  app.mount(root);
  try {
    const latestToast = () => root.querySelector(".atlas-toast[data-frontmost='true']");

    // Initial render groups platform & personal models directly under their families (no separate personal section).
    await vi.waitFor(() => {
      expect(root.querySelectorAll(".model-card--personal")).toHaveLength(1);
    });
    const sectionTitles = [...root.querySelectorAll(".section-head h2")].map((el) =>
      el.textContent?.trim(),
    );
    expect(sectionTitles).toEqual(["DeepSeek", "Claude"]);

    const configureBtn = [...root.querySelectorAll<HTMLButtonElement>("button")].find(
      (btn) => btn.textContent?.trim() === t("portal.models.configureByok"),
    )!;
    expect(configureBtn).toBeDefined();
    expect(configureBtn.querySelector("svg")).toBeNull();

    const claudeCard = root.querySelector<HTMLElement>(".model-card--personal")!;
    expect(claudeCard.textContent).toContain("Claude Opus 5.5 (Google Cloud)");
    expect(claudeCard.querySelector(".model-pill.personal")?.textContent?.trim()).toBe(
      t("chat.model.personal"),
    );
    expect(claudeCard.textContent).toContain("Google Cloud");
    expect(claudeCard.querySelector(".model-desc")?.textContent?.trim()).not.toBe("");

    // Dialog load failure -> toast + retry -> save Google AI Studio adds Gemini family with personal card.
    failByokGet = true;
    configureBtn.click();
    await vi.waitFor(() =>
      expect(latestToast()?.textContent).toContain(t("portal.settings.llm.loadFailed")),
    );
    failByokGet = false;
    const retryBtn = [...document.querySelectorAll<HTMLButtonElement>(".personal-llm-dialog button")].find(
      (btn) => btn.textContent?.trim() === t("common.retry"),
    )!;
    retryBtn.click();

    await vi.waitFor(() =>
      expect(document.querySelector(".personal-llm-dialog input[value='gemini-4-hydrogen']")).not.toBeNull(),
    );
    document.querySelector<HTMLInputElement>(".personal-llm-dialog input[value='gemini-4-hydrogen']")!.click();
    const keyInput = document.querySelector<HTMLInputElement>(".personal-llm-dialog input[type=password]")!;
    keyInput.value = "AIza-private-key";
    keyInput.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    document.querySelector(".personal-llm-dialog form")!.dispatchEvent(new Event("submit", { cancelable: true }));

    await vi.waitFor(() => expect(root.querySelectorAll(".model-card--personal")).toHaveLength(2));
    expect(saved).toEqual({
      provider_id: "google-ai-studio",
      model_ids: ["gemini-4-hydrogen"],
      api_key: "AIza-private-key",
    });
    expect(useLlmStore(pinia).models.some((m) => m.id === "personal:gemini-4-hydrogen")).toBe(true);
    expect(latestToast()?.textContent).toContain(t("portal.settings.llm.saved"));
    expect(fetchMock).toHaveBeenCalledWith("/api/auth/llm-models", expect.anything());
    expect(
      [...root.querySelectorAll(".section-head h2")].map((el) => el.textContent?.trim()),
    ).toEqual(["DeepSeek", "Claude", "Gemini"]);

    // Clicking the Vertex Claude personal card directly opens dialog pre-selected to google-cloud.
    await vi.waitFor(() => expect(document.querySelector(".personal-llm-dialog")).toBeNull());
    const vertexCard = [...root.querySelectorAll<HTMLElement>(".model-card--personal")].find((card) =>
      card.textContent?.includes("Claude Opus 5.5 (Google Cloud)"),
    )!;
    vertexCard.click();
    await vi.waitFor(() =>
      expect(
        document.querySelector<HTMLInputElement>(".personal-llm-dialog .byok-form input[type=text]")?.value,
      ).toBe("saved-project"),
    );
    const project = document.querySelector<HTMLInputElement>(".personal-llm-dialog .byok-form input[type=text]")!;
    const saveBtn = document.querySelector<HTMLButtonElement>(".personal-llm-dialog button[type=submit]")!;
    project.value = "";
    project.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(saveBtn.disabled).toBe(true);
    const credential = document.querySelector<HTMLTextAreaElement>(".personal-llm-dialog .byok-form textarea")!;
    const saJson = JSON.stringify({
      type: "service_account",
      project_id: "auto-filled-proj",
      client_email: "atlas@auto-filled-proj.iam.gserviceaccount.com",
      private_key: "-----BEGIN PRIVATE KEY-----\nTEST\n-----END PRIVATE KEY-----\n",
    });
    credential.value = saJson;
    credential.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(project.value).toBe("auto-filled-proj");
    expect(saveBtn.disabled).toBe(false);
    document.querySelector(".personal-llm-dialog .byok-form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() =>
      expect(saved).toEqual({
        provider_id: "google-cloud",
        project_id: "auto-filled-proj",
        model_ids: ["vertex-claude-opus-5-5"],
        api_key: saJson,
      }),
    );

    // Re-open by clicking the Vertex Claude card and delete -> Claude card disappears.
    await vi.waitFor(() => expect(document.querySelector(".personal-llm-dialog")).toBeNull());
    const vertexCardAfter = [...root.querySelectorAll<HTMLElement>(".model-card--personal")].find((card) =>
      card.textContent?.includes("Claude Opus 5.5 (Google Cloud)"),
    )!;
    vertexCardAfter.click();
    await vi.waitFor(() =>
      expect(document.querySelector(".personal-llm-dialog .byok-actions")).not.toBeNull(),
    );
    const removeBtn = [...document.querySelectorAll<HTMLButtonElement>(".personal-llm-dialog .byok-actions button")].find(
      (button) => button.textContent?.trim() === t("portal.settings.llm.remove"),
    )!;
    removeBtn.click();
    await vi.waitFor(() => expect(root.querySelectorAll(".model-card--personal")).toHaveLength(1));
    expect(latestToast()?.textContent).toContain(t("portal.settings.llm.removed"));

    // Custom OpenAI-compatible DeepSeek model adds a second card right inside the DeepSeek family with 个人 pill.
    await vi.waitFor(() => expect(document.querySelector(".personal-llm-dialog")).toBeNull());
    configureBtn.click();
    await vi.waitFor(() =>
      expect(document.querySelector(".personal-llm-dialog .atlas-select-trigger")).not.toBeNull(),
    );
    document.querySelector<HTMLButtonElement>(".personal-llm-dialog .atlas-select-trigger")!.click();
    await nextTick();
    const customOption = [...document.querySelectorAll<HTMLElement>("[role=option]")].find(
      (item) => item.textContent?.trim() === t("portal.settings.llm.addCustomOpenAi"),
    )!;
    customOption.click();
    await nextTick();
    expect(document.querySelectorAll(".personal-llm-dialog .byok-model-group")).toHaveLength(2);
    const nameInput = document.querySelector<HTMLInputElement>(".personal-llm-dialog .byok-form input[type=text]")!;
    const urlInput = document.querySelector<HTMLInputElement>(".personal-llm-dialog .byok-form input[type=url]")!;
    nameInput.value = "My Relay";
    nameInput.dispatchEvent(new Event("input", { bubbles: true }));
    urlInput.value = "https://relay.example.com/v1";
    urlInput.dispatchEvent(new Event("input", { bubbles: true }));
    document.querySelector<HTMLInputElement>(".personal-llm-dialog input[value='deepseek-flash']")!.click();
    const customKey = document.querySelector<HTMLInputElement>(".personal-llm-dialog .byok-form input[type=password]")!;
    customKey.value = "relay-key";
    customKey.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    document.querySelector(".personal-llm-dialog .byok-form")!.dispatchEvent(new Event("submit", { cancelable: true }));

    await vi.waitFor(() => expect(root.querySelectorAll(".model-card--personal")).toHaveLength(2));
    const deepseekSection = [...root.querySelectorAll(".model-family")].find(
      (section) => section.querySelector(".section-head h2")?.textContent?.trim() === "DeepSeek",
    )!;
    expect(deepseekSection.querySelectorAll(".model-card")).toHaveLength(2);
    const personalDeepseek = deepseekSection.querySelector(".model-card--personal")!;
    expect(personalDeepseek.querySelector(".model-pill.personal")?.textContent?.trim()).toBe(
      t("chat.model.personal"),
    );
    expect(personalDeepseek.textContent).toContain("My Relay");
  } finally {
    app.unmount();
    root.remove();
  }
});
