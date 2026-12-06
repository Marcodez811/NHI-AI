"use client";

import { useEffect, useState } from "react";
import {
    fetchAgentSettings,
    updateAgentStageSettings,
    type AgentReasoningEffort,
    type AgentSettingStage,
    type AgentSettingsResponse,
    type AgentSettingWorkflow,
    type StoredAgentStageSettings,
} from "../../lib/api/settings";
import { ApiError } from "../../lib/api/client";
import { fetchCatalogModels, type CatalogModel } from "../../lib/api/config";
import { Button } from "../ui/button";

const STAGE_LABELS: Record<AgentSettingStage, string> = {
    extraction: "資料擷取",
    planner: "工作規劃",
    author: "內容撰寫",
    reviewer: "內容審查",
};

// Pipeline order. Each workflow declares its own subset of these stages in its
// backend adapter, and the API returns only those, so the response decides
// which stages appear here.
const STAGE_ORDER = Object.keys(STAGE_LABELS) as AgentSettingStage[];

function workflowStages(settings: AgentSettingsResponse | null): AgentSettingStage[] {
    return settings ? STAGE_ORDER.filter((id) => settings.stages[id] !== undefined) : [];
}

const EFFORTS: { value: AgentReasoningEffort; label: string }[] = [
    { value: "none", label: "無" },
    { value: "low", label: "低" },
    { value: "medium", label: "中" },
    { value: "high", label: "高" },
];
const EFFORT_ORDER: string[] = EFFORTS.map((effort) => effort.value);

const RUNNER_LABELS: Record<string, string> = {
    codex: "Codex",
    agents: "Agents SDK",
    openai: "OpenAI",
    gemini: "Gemini",
    anthropic: "Anthropic",
};
const SOURCE_LABELS: Record<string, string> = {
    database: "來自自訂設定",
    env: "來自 .env",
    config: "來自設定檔",
    default: "來自設定檔",
};
// Codex takes plain OpenAI model names; the Agents runner takes LiteLLM names
// (`litellm/<provider>/<id>`, OpenAI as `litellm/openai/<id>`).
interface ModelChoice {
    value: string;
    label: string;
    provider: string;
    efforts: string[];
}
type Catalog = { codex: CatalogModel[]; agents: CatalogModel[] };

const PROVIDER_ORDER = ["openai", "anthropic", "gemini"];

function modelChoices(runner: string, catalog: Catalog): ModelChoice[] {
    const toChoice = (model: CatalogModel, value: string): ModelChoice => ({
        value,
        label: model.label,
        provider: model.provider,
        efforts: model.efforts ?? [],
    });
    if (runner === "codex") return catalog.codex.map((model) => toChoice(model, model.id));
    if (runner === "agents") {
        return catalog.agents.map((model) =>
            toChoice(model, model.id.startsWith("litellm/") ? model.id : `litellm/${model.provider}/${model.id}`),
        );
    }
    return [];
}

// Efforts offered for a model; models outside the catalog allow every level.
function effortsFor(choices: ModelChoice[], model: string): string[] {
    const known = choices.find((choice) => choice.value === model);
    const allowed = known?.efforts.length ? known.efforts : EFFORT_ORDER;
    return EFFORT_ORDER.filter((value) => allowed.includes(value));
}

// Highest allowed level at or below the previous one, else the first allowed level.
function nextEffort(allowed: string[], previous: string | null): string | null {
    if (allowed.length === 0) return null;
    if (previous && allowed.includes(previous)) return previous;
    const rank = previous ? EFFORT_ORDER.indexOf(previous) : -1;
    const lower = allowed.filter((value) => EFFORT_ORDER.indexOf(value) <= rank);
    return lower.length > 0 ? lower[lower.length - 1] : allowed[0];
}

function modelsForRunner(runner: string, catalog: Catalog, model: string): { choices: ModelChoice[]; model: string } {
    const choices = modelChoices(runner, catalog);
    const keep = choices.length === 0 || choices.some((choice) => choice.value === model);
    return { choices, model: keep ? model : choices[0].value };
}
const EMPTY_SETTINGS: StoredAgentStageSettings = {
    runner: null,
    model: null,
    reasoning_effort: null,
    planner_enabled: null,
};

function storedSettings(settings: AgentSettingsResponse): Record<AgentSettingStage, StoredAgentStageSettings> {
    return Object.fromEntries(
        workflowStages(settings).map((id) => [id, { ...(settings.stages[id]?.stored ?? EMPTY_SETTINGS) }]),
    ) as Record<AgentSettingStage, StoredAgentStageSettings>;
}

function runnerLabel(value: string): string {
    return RUNNER_LABELS[value] ?? "其他執行器";
}

function sourceLabel(value: string): string {
    return SOURCE_LABELS[value] ?? "來自系統設定";
}

function effectiveValue(value: string | boolean | null): string {
    if (value === null) return "未設定";
    if (typeof value === "boolean") return value ? "已啟用" : "未啟用";
    return value;
}

export function WorkflowModelSettings({ workflow }: { workflow: AgentSettingWorkflow }) {
    const [data, setData] = useState<AgentSettingsResponse | null>(null);
    const stages = workflowStages(data);
    const [drafts, setDrafts] = useState<Record<AgentSettingStage, StoredAgentStageSettings> | null>(null);
    const [catalog, setCatalog] = useState<Catalog>({ codex: [], agents: [] });
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState(false);
    const [saving, setSaving] = useState<AgentSettingStage | null>(null);
    const [feedback, setFeedback] = useState<Partial<Record<AgentSettingStage, "saved" | "error">>>({});
    const [errorMessages, setErrorMessages] = useState<Partial<Record<AgentSettingStage, string>>>({});

    useEffect(() => {
        const controller = new AbortController();
        setData(null);
        setDrafts(null);
        setLoading(true);
        setLoadError(false);
        fetchAgentSettings(workflow, { signal: controller.signal })
            .then((settings) => {
                setData(settings);
                setDrafts(storedSettings(settings));
            })
            .catch(() => {
                if (!controller.signal.aborted) setLoadError(true);
            })
            .finally(() => {
                if (!controller.signal.aborted) setLoading(false);
            });
        return () => controller.abort();
    }, [workflow]);

    useEffect(() => {
        const controller = new AbortController();
        Promise.all([
            fetchCatalogModels("codex", { signal: controller.signal }),
            fetchCatalogModels("agents", { signal: controller.signal }),
        ])
            .then(([codex, agents]) => setCatalog({ codex, agents }))
            .catch(() => {
                // Suggestions are optional; the field still accepts any model name.
            });
        return () => controller.abort();
    }, []);

    function change(stage: AgentSettingStage, key: keyof StoredAgentStageSettings, value: string | boolean | null) {
        if (!drafts) return;
        setDrafts({
            ...drafts,
            [stage]: { ...drafts[stage], [key]: value },
        });
        setFeedback((current) => ({ ...current, [stage]: undefined }));
        setErrorMessages((current) => ({ ...current, [stage]: undefined }));
    }

    function patch(stage: AgentSettingStage, values: Partial<StoredAgentStageSettings>) {
        if (!drafts) return;
        setDrafts({ ...drafts, [stage]: { ...drafts[stage], ...values } });
        setFeedback((current) => ({ ...current, [stage]: undefined }));
        setErrorMessages((current) => ({ ...current, [stage]: undefined }));
    }

    function changeRunner(stage: AgentSettingStage, runner: string) {
        const current = data?.stages[stage];
        const draft = drafts?.[stage];
        if (!current || !draft) return;
        const values = resolveValues(current, draft);
        const next = modelsForRunner(runner, catalog, values.model);
        const effort = nextEffort(effortsFor(next.choices, next.model), values.effort);
        patch(stage, { runner, model: next.model, reasoning_effort: effort as AgentReasoningEffort | null });
    }

    function changeModel(stage: AgentSettingStage, model: string) {
        const current = data?.stages[stage];
        const draft = drafts?.[stage];
        if (!current || !draft) return;
        const values = resolveValues(current, draft);
        const effort = nextEffort(effortsFor(modelChoices(values.runner, catalog), model), values.effort);
        patch(stage, { model, reasoning_effort: effort as AgentReasoningEffort | null });
    }

    async function save(stage: AgentSettingStage, values = drafts?.[stage], refreshAfterSave = false) {
        if (!drafts || !values) return;
        setSaving(stage);
        setFeedback((current) => ({ ...current, [stage]: undefined }));
        setErrorMessages((current) => ({ ...current, [stage]: undefined }));
        try {
            const saved = await updateAgentStageSettings(workflow, stage, values);
            const result = refreshAfterSave ? await fetchAgentSettings(workflow) : saved;
            setData(result);
            setDrafts(storedSettings(result));
            setFeedback((current) => ({ ...current, [stage]: "saved" }));
        } catch (error) {
            setFeedback((current) => ({ ...current, [stage]: "error" }));
            if (error instanceof ApiError) {
                setErrorMessages((current) => ({ ...current, [stage]: error.message }));
            } else {
                setErrorMessages((current) => ({ ...current, [stage]: "儲存失敗，請稍後再試。" }));
            }
        } finally {
            setSaving(null);
        }
    }

    function restore(stage: AgentSettingStage) {
        if (!drafts) return;
        setDrafts({ ...drafts, [stage]: { ...EMPTY_SETTINGS } });
        void save(stage, { ...EMPTY_SETTINGS }, true);
    }

    return (
        <div className="w-full py-8">
            <section aria-labelledby="provider-status-title" className="mb-8 rounded-xl border border-border bg-card p-5">
                <div className="mb-4">
                    <h2 id="provider-status-title" className="font-semibold">服務提供者狀態</h2>
                    <p className="mt-1 text-sm text-muted-foreground">僅顯示金鑰是否已設定，不會顯示或傳送金鑰內容。</p>
                </div>
                {loading ? <p className="text-sm text-muted-foreground">正在載入設定…</p> : loadError || !data ? (
                    <p role="alert" className="text-sm text-destructive">無法載入設定，請稍後再試。</p>
                ) : (
                    <ul className="grid gap-3 sm:grid-cols-3">
                        {([
                            ["openai", "OpenAI"],
                            ["gemini", "Gemini"],
                            ["anthropic", "Anthropic"],
                        ] as const).map(([provider, label]) => (
                            <li key={provider} className="flex items-center justify-between rounded-lg bg-muted/50 px-4 py-3 text-sm">
                                <span>{label}</span>
                                <span
                                    aria-label={`${label}${data.providers[provider] ? "已設定" : "未設定"}`}
                                    className={data.providers[provider] ? "inline-flex items-center gap-1 font-medium text-foreground" : "inline-flex items-center gap-1 text-muted-foreground"}
                                >
                                    <span aria-hidden="true">{data.providers[provider] ? "✓" : "✗"}</span>
                                    {data.providers[provider] ? "已設定" : "未設定"}
                                </span>
                            </li>
                        ))}
                    </ul>
                )}
            </section>

            {loadError && (
                <div className="mb-6 flex items-center justify-between rounded-xl border border-destructive/30 bg-destructive/5 p-4">
                    <p className="text-sm text-destructive">無法載入模型設定，請確認連線後重試。</p>
                    <Button type="button" variant="outline" onClick={() => window.location.reload()}>重新載入</Button>
                </div>
            )}

            <div className="space-y-5">
                {stages.map((id) => {
                    const label = STAGE_LABELS[id];
                    const stage = data?.stages[id];
                    const draft = drafts?.[id];
                    const planner = id === "planner";
                    return (
                        <section key={id} aria-labelledby={`stage-${id}`} className="rounded-xl border border-border bg-card p-5 sm:p-6">
                            <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
                                <div>
                                    <h2 id={`stage-${id}`} className="text-lg font-semibold">{label}</h2>
                                    <p className="mt-1 text-sm text-muted-foreground">依序選擇此階段的執行器、模型與推理程度。</p>
                                </div>
                                {planner && draft && (
                                    <PlannerToggle
                                        checked={draft.planner_enabled ?? stage?.effective.planner_enabled.value ?? false}
                                        onChange={(value) => change(id, "planner_enabled", value)}
                                    />
                                )}
                            </div>

                            {stage && draft ? (
                                <>
                                    <StageFields
                                        label={label}
                                        stage={stage}
                                        draft={draft}
                                        catalog={catalog}
                                        onRunner={(value) => changeRunner(id, value)}
                                        onModel={(value) => changeModel(id, value)}
                                        onEffort={(value) => change(id, "reasoning_effort", value)}
                                    />

                                    <EffectivePanel stage={stage} planner={planner} />

                                    <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
                                        <p className="text-xs leading-5 text-muted-foreground">「恢復預設值」可清除自訂設定。變更只套用於之後建立的工作。</p>
                                        <StageActions
                                            feedback={feedback[id]}
                                            message={errorMessages[id]}
                                            saving={saving === id}
                                            onRestore={() => restore(id)}
                                            onSave={() => void save(id)}
                                        />
                                    </div>
                                </>
                            ) : (
                                <p className="text-sm text-muted-foreground">{loading ? "正在載入設定…" : "設定暫時無法使用。"}</p>
                            )}
                        </section>
                    );
                })}
            </div>
            <p className="mt-6 text-xs text-muted-foreground">模型可用性取決於所選執行器及其環境設定；本頁不會要求或保存 API 金鑰。</p>
        </div>
    );
}

function Effective({ label, value, source }: { label: string; value: string; source: string }) {
    return (
        <div className="flex flex-col gap-1">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="flex flex-wrap items-center gap-x-2 font-medium">
                <span>{value}</span>
                <span className="text-xs font-normal text-muted-foreground">{sourceLabel(source)}</span>
            </dd>
        </div>
    );
}

const SELECT_CLASS =
    "h-9 w-full rounded-lg border border-input bg-background px-3 text-sm outline-none focus-visible:ring-3 focus-visible:ring-ring/50";

type StageData = NonNullable<AgentSettingsResponse["stages"][AgentSettingStage]>;

// Each select starts on the stage's current effective value.
function resolveValues(stage: StageData, draft: StoredAgentStageSettings) {
    return {
        runner: draft.runner ?? stage.effective.runner.value,
        model: draft.model ?? stage.effective.model.value ?? "",
        effort: draft.reasoning_effort ?? stage.effective.reasoning_effort.value ?? null,
    };
}

function ModelSelect({ label, value, choices, grouped, onChange }: {
    label: string;
    value: string;
    choices: ModelChoice[];
    grouped: boolean;
    onChange: (value: string) => void;
}) {
    const known = choices.some((choice) => choice.value === value);
    const providers = PROVIDER_ORDER.filter((provider) => choices.some((choice) => choice.provider === provider));
    const options = (list: ModelChoice[]) =>
        list.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>);
    return (
        <select aria-label={label} value={value} onChange={(event) => onChange(event.target.value)} className={SELECT_CLASS}>
            {!known && value && <option value={value}>{value}</option>}
            {grouped
                ? providers.map((provider) => (
                    <optgroup key={provider} label={RUNNER_LABELS[provider] ?? provider}>
                        {options(choices.filter((choice) => choice.provider === provider))}
                    </optgroup>
                ))
                : options(choices)}
        </select>
    );
}

function StageFields({ label, stage, draft, catalog, onRunner, onModel, onEffort }: {
    label: string;
    stage: StageData;
    draft: StoredAgentStageSettings;
    catalog: Catalog;
    onRunner: (value: string) => void;
    onModel: (value: string) => void;
    onEffort: (value: string) => void;
}) {
    const values = resolveValues(stage, draft);
    const choices = modelChoices(values.runner, catalog);
    const efforts = effortsFor(choices, values.model);
    const extraEffort = values.effort && !efforts.includes(values.effort) ? values.effort : null;
    const runners = ["codex", "agents"];
    return (
        <div className="grid gap-4 sm:grid-cols-2">
            <label className="flex flex-col gap-2 text-sm font-medium">
                執行器
                <select aria-label={`${label}執行器`} value={values.runner} onChange={(event) => onRunner(event.target.value)} className={SELECT_CLASS}>
                    {runners.map((runner) => {
                        const allowed = stage.allowed_runners.includes(runner);
                        return (
                            <option key={runner} value={runner} disabled={!allowed}>
                                {runnerLabel(runner)}{allowed ? "" : "（尚未開放）"}
                            </option>
                        );
                    })}
                </select>
            </label>
            <label className="flex flex-col gap-2 text-sm font-medium">
                模型
                <ModelSelect label={`${label}模型`} value={values.model} choices={choices} grouped={values.runner === "agents"} onChange={onModel} />
            </label>
            <label className="flex flex-col gap-2 text-sm font-medium sm:col-span-2">
                推理程度
                <select
                    aria-label={`${label}推理程度`}
                    value={values.effort ?? ""}
                    onChange={(event) => onEffort(event.target.value)}
                    className={`${SELECT_CLASS} sm:max-w-sm`}
                >
                    {extraEffort && <option value={extraEffort}>{extraEffort}</option>}
                    {efforts.map((value) => (
                        <option key={value} value={value}>{EFFORTS.find((effort) => effort.value === value)?.label ?? value}</option>
                    ))}
                </select>
            </label>
        </div>
    );
}

function PlannerToggle({ checked, onChange }: { checked: boolean; onChange: (value: boolean) => void }) {
    return (
        <label className="inline-flex min-h-10 cursor-pointer items-center gap-3 rounded-lg border border-border px-3 text-sm">
            <input
                type="checkbox"
                checked={checked}
                onChange={(event) => onChange(event.target.checked)}
                className="size-4 accent-primary"
            />
            啟用工作規劃
        </label>
    );
}

function StageActions({ feedback, message, saving, onRestore, onSave }: {
    feedback: "saved" | "error" | undefined;
    message: string | undefined;
    saving: boolean;
    onRestore: () => void;
    onSave: () => void;
}) {
    return (
        <div className="flex items-center gap-2">
            {feedback === "saved" && <span role="status" className="text-sm text-muted-foreground">已儲存設定</span>}
            {feedback === "error" && <span role="alert" className="text-sm text-destructive">{message ?? "儲存失敗，請稍後再試。"}</span>}
            <Button type="button" variant="outline" disabled={saving} onClick={onRestore}>
                恢復預設值
            </Button>
            <Button type="button" disabled={saving} onClick={onSave}>
                {saving ? "儲存中…" : "儲存"}
            </Button>
        </div>
    );
}

function EffectivePanel({ stage, planner }: { stage: StageData; planner: boolean }) {
    const effort = stage.effective.reasoning_effort;
    const effortLabel = effort.value ? EFFORTS.find((item) => item.value === effort.value)?.label ?? String(effort.value) : "未設定";
    return (
        <div className="mt-5 rounded-lg bg-muted/40 px-4 py-3">
            <h3 className="mb-2 text-sm font-medium">目前有效設定</h3>
            <dl className="grid gap-3 text-sm sm:grid-cols-2">
                <Effective label="執行器" value={runnerLabel(stage.effective.runner.value)} source={stage.effective.runner.source} />
                <Effective label="模型" value={effectiveValue(stage.effective.model.value)} source={stage.effective.model.source} />
                <Effective label="推理程度" value={effortLabel} source={effort.source} />
                {planner && <Effective label="工作規劃" value={effectiveValue(stage.effective.planner_enabled.value)} source={stage.effective.planner_enabled.source} />}
            </dl>
        </div>
    );
}
