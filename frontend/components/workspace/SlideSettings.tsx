"use client";

import { Input } from "../ui/input";
import { Textarea } from "../ui/textarea";

export function SlideSettings({
    title,
    setTitle,
    count,
    setCount,
    guidance,
    setGuidance,
}: {
    title: string;
    setTitle: (value: string) => void;
    count: number;
    setCount: (value: number) => void;
    guidance: string;
    setGuidance: (value: string) => void;
}) {
    return (
        <div className="space-y-5">
            <label htmlFor="slide-title" className="flex flex-col gap-2 text-sm font-medium">
                簡報標題
                <Input
                    id="slide-title"
                    value={title}
                    onChange={(event) => setTitle(event.target.value)}
                    className="font-normal"
                />
            </label>
            <label htmlFor="slide-count" className="flex flex-col gap-2 text-sm font-medium">
                投影片張數
                <Input
                    id="slide-count"
                    type="number"
                    min={5}
                    max={25}
                    value={count}
                    onChange={(event) =>
                        setCount(Math.min(25, Math.max(5, Number(event.target.value) || 5)))
                    }
                    className="w-32 font-normal"
                />
            </label>
            <label htmlFor="slide-guidance" className="flex flex-col gap-2 text-sm font-medium">
                補充指引 <span className="font-normal text-muted-foreground">選填</span>
                <Textarea
                    id="slide-guidance"
                    value={guidance}
                    onChange={(event) => setGuidance(event.target.value)}
                    rows={4}
                    placeholder="例如：聚焦政策影響，以主管簡報語氣撰寫。"
                    className="resize-none font-normal"
                />
            </label>
        </div>
    );
}
