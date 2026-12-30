// Settings the Worker refuses to run without outside development. The defaults used
// for local work (fixture data, open sign-up, dev keys) must never leak into a
// deployment that forgot a setting: HUB_SOURCE has to be "live" with both API tokens,
// and the origins/sign-in/signing settings must be set.
export function configProblems(env) {
	if ((env?.DEV ?? "") === "1") return [];
	const problems = [];
	const val = (key) => (typeof env?.[key] === "string" ? env[key].trim() : "");
	if (val("HUB_SOURCE") !== "live") problems.push("HUB_SOURCE must be live outside development");
	for (const key of [
		"VTODO_API_URL", "VTODO_API_TOKEN",
		"VJOURNAL_API_URL", "VJOURNAL_API_TOKEN",
		"SIGNING_KEY", "ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET",
		"MAIN_ORIGIN", "OLD_ORIGIN",
	]) {
		if (!val(key)) problems.push(`${key} is required outside development`);
	}
	const signup = val("SIGNUP_OPEN");
	if (signup !== "0" && signup !== "1") problems.push("SIGNUP_OPEN must be 0 or 1 outside development");
	const key = val("SIGNING_KEY");
	if (key) {
		try {
			if (atob(key).length !== 32) problems.push("SIGNING_KEY must decode to 32 bytes");
		} catch {
			problems.push("SIGNING_KEY must be base64");
		}
	}
	return problems;
}
