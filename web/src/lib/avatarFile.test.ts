import { describe, expect, it } from "vitest";
import { AVATAR_ACCEPT, AVATAR_MAX_BYTES, checkAvatarFile } from "./avatarFile";

describe("checkAvatarFile", () => {
  it("accepts all supported image types", () => {
    for (const type of ["image/png", "image/jpeg", "image/webp", "image/gif"]) {
      expect(checkAvatarFile({ size: 1024, type })).toEqual({ ok: true });
    }
  });

  it("accepts a file exactly at the 5MB limit", () => {
    expect(checkAvatarFile({ size: AVATAR_MAX_BYTES, type: "image/png" })).toEqual({ ok: true });
  });

  it("rejects files over 5MB with too_large", () => {
    expect(checkAvatarFile({ size: AVATAR_MAX_BYTES + 1, type: "image/png" })).toEqual({
      ok: false,
      code: "too_large",
    });
  });

  it("rejects unsupported types with invalid_image", () => {
    expect(checkAvatarFile({ size: 1024, type: "image/bmp" })).toEqual({
      ok: false,
      code: "invalid_image",
    });
    expect(checkAvatarFile({ size: 1024, type: "image/svg+xml" })).toEqual({
      ok: false,
      code: "invalid_image",
    });
    expect(checkAvatarFile({ size: 1024, type: "" })).toEqual({
      ok: false,
      code: "invalid_image",
    });
  });

  it("reports too_large before invalid_image when both fail", () => {
    expect(checkAvatarFile({ size: AVATAR_MAX_BYTES + 1, type: "image/bmp" })).toEqual({
      ok: false,
      code: "too_large",
    });
  });

  it("accept attribute stays in sync with the validator", () => {
    for (const type of AVATAR_ACCEPT.split(",")) {
      expect(checkAvatarFile({ size: 1, type })).toEqual({ ok: true });
    }
  });
});
