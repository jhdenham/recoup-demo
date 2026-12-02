// Prototype sign-in: four dev personas. The real API would use SSO; owner scoping is what the demo shows.
export const PERSONAS = {
  owner: { label: "Dana Ortiz", role: "Account owner" },
  support: { label: "Priya Shah", role: "Support agent" },
  finance: { label: "Lee Chen", role: "Finance" },
  admin: { label: "Sam Rivera", role: "Admin" },
} as const;

export type PersonaKey = keyof typeof PERSONAS;
export const PERSONA_COOKIE = "persona";
export const isPersona = (v: unknown): v is PersonaKey => typeof v === "string" && v in PERSONAS;
