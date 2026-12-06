import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { WorkflowModelSettings } from "../components/workspace/WorkflowModelSettings";

const api = vi.hoisted(() => ({
    fetch: vi.fn(),
    update: vi.fn(),
    models: vi.fn(),
}));

vi.mock("../lib/api/config", async (importOriginal) => ({
    ...(await importOriginal<typeof import("../lib/api/config")>()),
    fetchCatalogModels: api.models,
}));

vi.mock("../lib/api/settings", async (importOriginal) => {
    const actual = await importOriginal<typeof import("../lib/api/settings")>();
    return {
        ...actual,
        fetchAgentSettings: api.fetch,
        updateAgentStageSettings: api.update,
    };
});

function stageSettings(stages: string[]) {
    return {
        stages: Object.fromEntries(stages.map((stage) => [
            stage,
            {
                stored: { runner: null, model: null, reasoning_effort: null, planner_enabled: null },
                effective: {
                    runner: { value: "codex", source: "env" },
                    model: { value: "gpt-5-codex", source: "env" },
                    reasoning_effort: { value: "high", source: "default" },
                    planner_enabled: { value: false, source: "env" },
                },
                allowed_runners: stage === "planner" ? ["codex", "agents"] : ["codex"],
            },
        ])),
        providers: { openai: true, gemini: false, anthropic: false },
    };
}

const slidesSettings = stageSettings(["extraction", "planner", "author", "reviewer"]);
const newsSettings = stageSettings(["extraction", "author"]);

const LUNA = { id: "gpt-6-luna", label: "GPT-6 Luna", provider: "openai", available: true, efforts: ["none", "low", "medium", "high"] };
const SONNET = { id: "litellm/anthropic/claude-sonnet-5-5", label: "Sonnet", provider: "anthropic", available: true, efforts: ["low", "medium", "high"] };

beforeEach(() => {
    api.models.mockImplementation(async (use: string) => (use === "codex" ? [LUNA] : [SONNET, LUNA]));
});

afterEach(() => {
    cleanup();
    vi.clearAllMocks();
});

it("renders effective values and their configured sources", async () => {
    api.fetch.mockResolvedValue(slidesSettings);
    render(<WorkflowModelSettings workflow="slides" />);

    const extractionStage = await screen.findByRole("region", { name: "資料擷取" });
    expect(within(extractionStage).getAllByText("gpt-5-codex").length).toBeGreaterThan(1);
    expect(screen.getAllByText("來自 .env")).toHaveLength(9);
    expect(screen.getAllByText("來自設定檔")).toHaveLength(4);
    expect(api.fetch).toHaveBeenCalledWith("slides", expect.anything());
});

function optionValues(select: HTMLElement) {
    return within(select).getAllByRole("option").map((option) => (option as HTMLOptionElement).value);
}

it("disables runners the stage does not allow and has no default option", async () => {
    api.fetch.mockResolvedValue(slidesSettings);
    render(<WorkflowModelSettings workflow="slides" />);

    const runner = await screen.findByLabelText("資料擷取執行器");
    expect(optionValues(runner)).toEqual(["codex", "agents"]);
    const agents = within(runner).getByRole("option", { name: "Agents SDK（尚未開放）" }) as HTMLOptionElement;
    expect(agents.disabled).toBe(true);
    const planner = screen.getByLabelText("工作規劃執行器");
    expect(within(planner).getAllByRole("option").every((o) => !(o as HTMLOptionElement).disabled)).toBe(true);
    for (const select of [runner, screen.getByLabelText("資料擷取模型"), screen.getByLabelText("資料擷取推理程度")]) {
        expect(optionValues(select)).not.toContain("");
    }
});

it("lists catalog model labels for the runner and efforts for the model", async () => {
    api.fetch.mockResolvedValue(slidesSettings);
    render(<WorkflowModelSettings workflow="slides" />);
    const model = await screen.findByLabelText("資料擷取模型");
    await vi.waitFor(() => expect(within(model).getByRole("option", { name: "GPT-6 Luna" })).toBeTruthy());
    // The unknown effective model stays selectable as an extra option.
    expect(optionValues(model)).toEqual(["gpt-5-codex", "gpt-6-luna"]);
    expect((model as HTMLSelectElement).value).toBe("gpt-5-codex");

    fireEvent.change(model, { target: { value: "gpt-6-luna" } });
    const effort = screen.getByLabelText("資料擷取推理程度");
    expect(within(effort).getAllByRole("option").map((o) => o.textContent)).toEqual(["無", "低", "中", "高"]);
});

it("groups Agents SDK models by provider and resets model and effort on runner switch", async () => {
    api.fetch.mockResolvedValue(slidesSettings);
    const { container } = render(<WorkflowModelSettings workflow="slides" />);
    const runner = await screen.findByLabelText("工作規劃執行器");
    await vi.waitFor(() => expect(api.models).toHaveBeenCalledTimes(2));
    fireEvent.change(runner, { target: { value: "agents" } });

    const model = screen.getByLabelText("工作規劃模型") as HTMLSelectElement;
    expect(model.value).toBe("litellm/anthropic/claude-sonnet-5-5");
    expect([...model.querySelectorAll("optgroup")].map((g) => g.label)).toEqual(["OpenAI", "Anthropic"]);
    expect(optionValues(model)).toContain("litellm/openai/gpt-6-luna");
    expect(optionValues(screen.getByLabelText("工作規劃推理程度"))).toEqual(["low", "medium", "high"]);
    expect(container.querySelector("datalist")).toBeNull();

    fireEvent.change(model, { target: { value: "litellm/openai/gpt-6-luna" } });
    expect(optionValues(screen.getByLabelText("工作規劃推理程度"))).toEqual(["none", "low", "medium", "high"]);
});

it("clears a stored row when restoring defaults", async () => {
    api.fetch.mockResolvedValue(slidesSettings);
    api.update.mockResolvedValue(slidesSettings);
    render(<WorkflowModelSettings workflow="slides" />);
    const extraction = await screen.findByRole("region", { name: "資料擷取" });
    fireEvent.click(within(extraction).getByRole("button", { name: "恢復預設值" }));
    await screen.findByText("已儲存設定");
    expect(api.update).toHaveBeenCalledWith("slides", "extraction", {
        runner: null, model: null, reasoning_effort: null, planner_enabled: null,
    });
    expect(within(extraction).getByText(/變更只套用於之後建立的工作。/)).toBeTruthy();
});

it("renders only the given workflow's stages", async () => {
    api.fetch.mockResolvedValue(newsSettings);
    render(<WorkflowModelSettings workflow="news" />);

    await screen.findByRole("region", { name: "資料擷取" });
    expect(screen.getByRole("region", { name: "內容撰寫" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "工作規劃" })).toBeNull();
    expect(screen.queryByRole("region", { name: "內容審查" })).toBeNull();
    expect(api.fetch).toHaveBeenCalledWith("news", expect.anything());
});
