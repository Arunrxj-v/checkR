// What the sign-in screen is allowed to offer.
//
// The server is the authority: it decides whether account creation is open.
// This module only turns that payload into rendering decisions, and it fails
// closed until the environment has loaded (or if the request fails).

import type { AuthEnvironment } from "./types";

export type AuthMode = "signin" | "register";

export interface LoginExperience {
  /** The form actually rendered; registration falls back to sign-in. */
  mode: AuthMode;
  registrationEnabled: boolean;
}

const CLOSED: LoginExperience = {
  mode: "signin",
  registrationEnabled: false,
};

export function resolveLoginExperience(
  environment: AuthEnvironment | undefined | null,
  requestedMode: AuthMode,
): LoginExperience {
  if (!environment) return CLOSED;
  const registrationEnabled = environment.self_registration_enabled === true;
  return {
    mode: registrationEnabled ? requestedMode : "signin",
    registrationEnabled,
  };
}
