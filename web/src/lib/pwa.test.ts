import { describe, expect, it, vi } from "vitest";
import { registerServiceWorker } from "./pwa";

describe("registerServiceWorker", () => {
  it("registers /sw.js at the root scope on a secure page", async () => {
    const register = vi.fn().mockResolvedValue({ scope: "/" });
    const reg = await registerServiceWorker({ serviceWorker: { register } } as unknown as Navigator, true);
    expect(register).toHaveBeenCalledWith("/sw.js", { scope: "/" });
    expect(reg).toEqual({ scope: "/" });
  });
  it("does nothing on an insecure page or without service worker support", async () => {
    const register = vi.fn();
    expect(await registerServiceWorker({ serviceWorker: { register } } as unknown as Navigator, false)).toBeNull();
    expect(await registerServiceWorker({} as Navigator, true)).toBeNull();
    expect(await registerServiceWorker(undefined, true)).toBeNull();
    expect(register).not.toHaveBeenCalled();
  });
  it("never throws when registration fails", async () => {
    const register = vi.fn().mockRejectedValue(new Error("nope"));
    expect(await registerServiceWorker({ serviceWorker: { register } } as unknown as Navigator, true)).toBeNull();
  });
});
