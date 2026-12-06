/**
 * Auth0 Action (trigger: Login / Post Login) that puts each user's tenant and roles into the
 * access token, where the Atlas API reads them (docs/deploy.md, step 3).
 *
 * Each user needs app_metadata like this (Auth0 dashboard > User Management > Users > user):
 *   { "tenant_id": "3f6c1c2e-8a4b-4f0e-9d51-2b7a6c1e0a01", "roles": ["admin"] }
 *
 * The claim names match ATLAS_OIDC_TENANT_CLAIM and ATLAS_OIDC_ROLES_CLAIM in render.yaml.
 * Auth0 needs namespaced names (a URL) for custom claims; the URL is only a name and is never
 * fetched.
 */
const NAMESPACE = "https://atlas.demo/";

exports.onExecutePostLogin = async (event, api) => {
  const metadata = event.user.app_metadata || {};

  if (typeof metadata.tenant_id === "string") {
    api.accessToken.setCustomClaim(`${NAMESPACE}tenant_id`, metadata.tenant_id);
  }

  const roles = Array.isArray(metadata.roles) ? metadata.roles : [];
  api.accessToken.setCustomClaim(`${NAMESPACE}roles`, roles);
};
