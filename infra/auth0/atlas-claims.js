/**
 * Auth0 Action (trigger: Login / Post Login) that puts each user's tenant and roles into the
 * access token, where the Atlas API reads them (docs/deploy.md, step 3).
 *
 * A user can be set up by hand with app_metadata like this (Auth0 dashboard > User Management >
 * Users > user):
 *   { "tenant_id": "3f6c1c2e-8a4b-4f0e-9d51-2b7a6c1e0a01", "roles": ["admin"] }
 *
 * A user without a tenant (anyone who used "Sign up") joins the demo company, Acme Financial,
 * with the role in DEMO_ROLES. This is written to their app_metadata, so it shows on the user's
 * page in Auth0 and can be changed there. Set DEMO_TENANT_ID to null to turn this off.
 *
 * The claim names match ATLAS_OIDC_TENANT_CLAIM and ATLAS_OIDC_ROLES_CLAIM in render.yaml.
 * Auth0 needs namespaced names (a URL) for custom claims; the URL is only a name and is never
 * fetched.
 */
const NAMESPACE = "https://atlas.demo/";

/** Acme Financial, one of the two companies that `pnpm db:seed` creates. */
const DEMO_TENANT_ID = "3f6c1c2e-8a4b-4f0e-9d51-2b7a6c1e0a01";
/** editor: search, ask, upload documents and run agents. Not: approve, manage users, audit. */
const DEMO_ROLES = ["editor"];

exports.onExecutePostLogin = async (event, api) => {
  const metadata = event.user.app_metadata || {};
  let tenantId = typeof metadata.tenant_id === "string" ? metadata.tenant_id : null;
  let roles = Array.isArray(metadata.roles) ? metadata.roles : [];

  if (tenantId === null && DEMO_TENANT_ID) {
    tenantId = DEMO_TENANT_ID;
    roles = DEMO_ROLES;
    api.user.setAppMetadata("tenant_id", tenantId);
    api.user.setAppMetadata("roles", roles);
  }

  if (tenantId !== null) {
    api.accessToken.setCustomClaim(`${NAMESPACE}tenant_id`, tenantId);
  }
  api.accessToken.setCustomClaim(`${NAMESPACE}roles`, roles);
};
