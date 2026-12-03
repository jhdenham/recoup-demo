/** Display names for account owners (the API returns owner IDs). */
const OWNERS: Record<string, string> = { usr_owner_dana: "Dana Ortiz", usr_owner_marco: "Marco Bianchi" };

export const ownerName = (id: string) => OWNERS[id] ?? id;
