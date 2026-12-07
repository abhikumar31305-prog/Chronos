# Public release checklist

- [ ] Choose the production HTTPS API domain and point DNS to the deployment host.
- [ ] Set the published extension's exact 32-character ID in `ALLOWED_ORIGINS`; verify CORS preflight from the published build.
- [ ] Configure `.env` outside version control; use managed, private TLS Redis with persistence, failover/availability, no-eviction, and an explicit backup/retention policy.
- [ ] Deploy API, worker, Redis, and TLS proxy. Verify `/health`, `/ready`, job creation, polling, results, timeout/failure handling, and queue saturation.
- [ ] Build with `CHRONOS_ENVIRONMENT=production` and `CHRONOS_API_BASE=https://<domain>`. Inspect the generated manifest's exact host permission and ensure no localhost URL remains.
- [ ] Run backend tests (`python -m pytest -q`) and extension tests (`npm test`), then smoke-test the exact production extension build against the hosted API.
- [ ] Publish the privacy policy at a stable HTTPS URL; replace the operator/contact placeholder and add the URL to the Chrome Web Store listing.
- [ ] Complete Chrome Web Store listing, screenshots, support URL, privacy disclosures, permissions justification, and extension ID configuration.
- [ ] Configure deployment alerts, log retention/access controls, OS/container updates, backup policy, and an incident response contact.
- [ ] Verify a public GitHub repository analysis end-to-end from Chrome and confirm that changing repositories cancels/stops stale UI updates.
- [ ] Confirm no credentials, `.env`, source clones, Redis data, or test/build artifacts are included in the release package.

Do not announce the hosted API or extension as deployed until the live checks above have been performed.
