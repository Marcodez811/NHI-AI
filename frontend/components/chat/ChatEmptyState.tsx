"use client";

import type { ReactNode } from "react";
import { Bot, ChartColumn, MapPin } from "lucide-react";

// Questions the knowledge base can answer with sources (點值結算說明表, AI 智慧健保 談參, 偏鄉方案備參).
const SUGGESTIONS = [
    {
        label: "113年各部門總額點值結算結果",
        prompt: "請整理113年各部門總額（牙醫、中醫、西醫基層、醫院、門診透析）的點值結算結果，並附上來源。",
        icon: ChartColumn,
    },
    {
        label: "健保署推動 AI 智慧審查的進展",
        prompt: "健保署目前推動 AI 智慧審查與事前審查的進展為何？請列出參與家數、適用範圍與後續規劃。",
        icon: Bot,
    },
    {
        label: "偏鄉醫療的保障措施",
        prompt: "健保對偏鄉地區的醫療保障有哪些方案與措施？請分項說明。",
        icon: MapPin,
    },
] as const;

/**
 * Greeting, composer slot, and suggestion rows shown before the first
 * message of a new conversation. The composer is passed in as `children` so
 * the caller (`ChatPage`) can keep a single `ChatComposer` instance that
 * moves between this centered layout and the docked one.
 */
export function ChatEmptyState({ onPick, children }: { onPick: (text: string) => void; children: ReactNode }) {
    return (
        <div className="mx-auto flex w-full max-w-2xl flex-col items-center text-center">
            <h1 className="text-2xl font-semibold tracking-tight">健保署 AI 助理</h1>
            <p className="mt-2 text-sm text-muted-foreground">
                提出問題或上傳文件，助理會搜尋知識庫並附上引用來源
            </p>
            <div className="mt-8 w-full">{children}</div>
            <div className="mt-3 flex w-full flex-col items-stretch">
                {SUGGESTIONS.map((item) => (
                    <button
                        type="button"
                        key={item.label}
                        onClick={() => onPick(item.prompt)}
                        className="flex items-center gap-2.5 rounded-lg px-2 py-2 text-left text-sm text-muted-foreground transition-colors hover:text-foreground"
                    >
                        <item.icon size={15} className="shrink-0 text-muted-foreground" aria-hidden="true" />
                        {item.label}
                    </button>
                ))}
            </div>
        </div>
    );
}
