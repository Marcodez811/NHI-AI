"use client";

import { ChevronDown } from "lucide-react";
import type { ChatReasoningEffort } from "../../lib/api/chat";
import {
    DropdownMenu,
    DropdownMenuContent,
    DropdownMenuGroup,
    DropdownMenuLabel,
    DropdownMenuRadioGroup,
    DropdownMenuRadioItem,
    DropdownMenuTrigger,
} from "../ui/dropdown-menu";

const LEVELS: { value: ChatReasoningEffort; label: string }[] = [
    { value: "low", label: "低" },
    { value: "medium", label: "中" },
    { value: "high", label: "高" },
];

/** Gemini often returns no thought text below 高, so say so next to the choice. */
function effortHint(model: string | undefined, level: ChatReasoningEffort): string | null {
    if (!model?.toLowerCase().includes("gemini")) return null;
    return level === "high" ? "思考較完整，回覆較慢" : "可能不顯示思考過程";
}

/** Thinking-level picker for the chat box, styled like the model picker. */
export function ChatEffortPicker({
    model,
    value,
    onValueChange,
}: {
    model: string | undefined;
    value: ChatReasoningEffort;
    onValueChange: (value: ChatReasoningEffort) => void;
}) {
    const current = LEVELS.find((level) => level.value === value) ?? LEVELS[1];
    return (
        <DropdownMenu>
            <DropdownMenuTrigger
                aria-label="思考程度"
                className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2 text-xs text-muted-foreground outline-none transition-colors hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 data-popup-open:bg-muted data-popup-open:text-foreground dark:hover:bg-muted/50"
            >
                <span>思考：{current.label}</span>
                <ChevronDown className="size-3.5 shrink-0 opacity-60" aria-hidden="true" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" side="top" sideOffset={8} className="w-56">
                <DropdownMenuGroup>
                    <DropdownMenuLabel>思考</DropdownMenuLabel>
                <DropdownMenuRadioGroup
                    value={value}
                    onValueChange={(next) => {
                        const level = LEVELS.find((item) => item.value === next);
                        if (level) onValueChange(level.value);
                    }}
                >
                    {LEVELS.map((level) => (
                        <DropdownMenuRadioItem key={level.value} value={level.value} className="gap-2">
                            <span>{level.label}</span>
                            <span className="ml-auto pr-5 text-xs text-muted-foreground">
                                {effortHint(model, level.value)}
                            </span>
                        </DropdownMenuRadioItem>
                    ))}
                </DropdownMenuRadioGroup>
                </DropdownMenuGroup>
            </DropdownMenuContent>
        </DropdownMenu>
    );
}
