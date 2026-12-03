import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChatEffortPicker } from "../components/chat/ChatEffortPicker";

function open() {
    fireEvent.mouseDown(screen.getByRole("button", { name: "思考程度" }), { button: 0 });
}

describe("ChatEffortPicker", () => {
    afterEach(() => cleanup());

    it("shows the current level and selects another", async () => {
        const onValueChange = vi.fn();
        render(<ChatEffortPicker model="gpt-6-luna" value="medium" onValueChange={onValueChange} />);
        expect(screen.getByRole("button", { name: "思考程度" })).toHaveTextContent("中");

        open();
        await userEvent.click(await screen.findByRole("menuitemradio", { name: "高" }));
        expect(onValueChange).toHaveBeenCalledWith("high");
    });

    it("hints about missing thoughts for Gemini at 低/中 and slower replies at 高", async () => {
        render(<ChatEffortPicker model="litellm/gemini/gemini-4-hydrogen" value="medium" onValueChange={vi.fn()} />);
        open();
        expect(await screen.findByRole("menuitemradio", { name: /低/ })).toHaveTextContent("可能不顯示思考過程");
        expect(screen.getByRole("menuitemradio", { name: /中/ })).toHaveTextContent("可能不顯示思考過程");
        expect(screen.getByRole("menuitemradio", { name: /高/ })).toHaveTextContent("思考較完整，回覆較慢");
    });

    it("shows no hint for other providers", async () => {
        render(<ChatEffortPicker model="gpt-6-luna" value="low" onValueChange={vi.fn()} />);
        open();
        expect(await screen.findByRole("menuitemradio", { name: /高/ })).not.toHaveTextContent("回覆較慢");
    });
});
