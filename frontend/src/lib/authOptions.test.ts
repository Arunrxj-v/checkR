import { describe, expect, it } from "vitest";

import { resolveLoginExperience } from "./authOptions";
import type { AuthEnvironment } from "./types";

const DEV: AuthEnvironment = {
  environment: "development",
  self_registration_enabled: false,
};

const PROD: AuthEnvironment = {
  environment: "production",
  self_registration_enabled: false,
};

describe("resolveLoginExperience", () => {
  it("fails closed until the environment has loaded", () => {
    const exp = resolveLoginExperience(undefined, "signin");
    expect(exp.registrationEnabled).toBe(false);
    expect(exp.mode).toBe("signin");
  });

  it("fails closed after a failed environment request", () => {
    expect(resolveLoginExperience(null, "signin").registrationEnabled).toBe(false);
  });

  it("offers only sign-in when account creation is closed", () => {
    const exp = resolveLoginExperience(DEV, "register");
    expect(exp.mode).toBe("signin");
    expect(exp.registrationEnabled).toBe(false);
  });

  it("keeps the registration flow when it is deliberately enabled", () => {
    const exp = resolveLoginExperience(
      { ...DEV, self_registration_enabled: true },
      "register",
    );
    expect(exp.mode).toBe("register");
    expect(exp.registrationEnabled).toBe(true);
  });

  it("never enables registration in production unless the server says so", () => {
    const exp = resolveLoginExperience(PROD, "register");
    expect(exp.registrationEnabled).toBe(false);
    expect(exp.mode).toBe("signin");
  });
});
