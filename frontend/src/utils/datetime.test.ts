import { describe, expect, it } from "vitest";

import { formatCountdown } from "./datetime";

describe("formatCountdown", () => {
	it("shows hh:mm:ss at an hour or more", () => {
		expect(formatCountdown((2 * 3600 + 3 * 60 + 4) * 1000)).toBe("02:03:04");
	});

	it("drops hh below an hour", () => {
		expect(formatCountdown((5 * 60 + 7) * 1000)).toBe("05:07");
	});

	it("drops mm below a minute", () => {
		expect(formatCountdown(42_000)).toBe("42");
	});

	it("floors partial seconds and never goes negative", () => {
		expect(formatCountdown(1500)).toBe("2");
		expect(formatCountdown(-5000)).toBe("0");
	});
});
