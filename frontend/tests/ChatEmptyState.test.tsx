import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChatEmptyState } from "../components/chat/ChatEmptyState";

describe("ChatEmptyState", () => {
    afterEach(() => cleanup());

    it("keeps the greeting and renders the composer slot", () => {
        render(
            <ChatEmptyState onPick={vi.fn()}>
                <div data-testid="composer-slot" />
            </ChatEmptyState>,
        );
        expect(screen.getByText("健保署 AI 助理")).toBeInTheDocument();
        expect(screen.getByText(/提出問題或上傳文件/)).toBeInTheDocument();
        expect(screen.getByTestId("composer-slot")).toBeInTheDocument();
    });

    it("renders suggestions as pill buttons that fill the full prompt", async () => {
        const onPick = vi.fn();
        render(<ChatEmptyState onPick={onPick}>{null}</ChatEmptyState>);

        const pill = screen.getByRole("button", { name: "113年各部門總額點值結算結果" });
        await userEvent.click(pill);
        expect(onPick).toHaveBeenCalledWith("請整理113年各部門總額（牙醫、中醫、西醫基層、醫院、門診透析）的點值結算結果，並附上來源。");

        expect(screen.getByRole("button", { name: "健保署推動 AI 智慧審查的進展" })).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "偏鄉醫療的保障措施" })).toBeInTheDocument();
    });
});
