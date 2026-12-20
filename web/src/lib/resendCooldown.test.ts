import { describe, expect, it } from "vitest";
import {
  cooldownDeadlineMs,
  cooldownRemainingSeconds,
  RESEND_COOLDOWN_SECONDS,
} from "./resendCooldown";

describe("cooldownDeadlineMs", () => {
  it("returns now + seconds * 1000", () => {
    expect(cooldownDeadlineMs(1_000, 60)).toBe(61_000);
  });

  it("defaults to the resend cooldown", () => {
    expect(cooldownDeadlineMs(0)).toBe(RESEND_COOLDOWN_SECONDS * 1000);
  });
});

describe("cooldownRemainingSeconds", () => {
  it("returns the full cooldown right after the deadline is set", () => {
    const deadline = cooldownDeadlineMs(100_000);
    expect(cooldownRemainingSeconds(deadline, 100_000)).toBe(60);
  });

  it("rounds partial seconds up so the last second still shows 1", () => {
    const deadline = cooldownDeadlineMs(0, 60);
    expect(cooldownRemainingSeconds(deadline, 59_500)).toBe(1);
    expect(cooldownRemainingSeconds(deadline, 30_500)).toBe(30);
  });

  it("returns whole seconds on exact boundaries", () => {
    const deadline = cooldownDeadlineMs(0, 60);
    expect(cooldownRemainingSeconds(deadline, 59_000)).toBe(1);
    expect(cooldownRemainingSeconds(deadline, 1_000)).toBe(59);
  });

  it("returns 0 once the deadline has passed", () => {
    const deadline = cooldownDeadlineMs(0, 60);
    expect(cooldownRemainingSeconds(deadline, 60_000)).toBe(0);
    expect(cooldownRemainingSeconds(deadline, 120_000)).toBe(0);
  });

  it("returns 0 for non-finite input instead of NaN", () => {
    expect(cooldownRemainingSeconds(Number.NaN, 0)).toBe(0);
    expect(cooldownRemainingSeconds(0, Number.NaN)).toBe(0);
    expect(cooldownRemainingSeconds(Number.POSITIVE_INFINITY, 0)).toBe(0);
  });
});
