# Chrome Web Store release preparation

This document prepares the current extension for review; it does not indicate that Chronos has been submitted, approved, or published. The owner must supply the production values and complete every checklist item before release.

## Owner-supplied listing details

- [ ] Authorized Chrome Web Store developer account and publisher.
- [ ] Final product listing text, category, language, support URL, and monitored support contact.
- [ ] Stable HTTPS privacy-policy URL and reviewed policy content from [privacy-policy.md](privacy-policy.md).
- [ ] Final published Chrome extension ID. Configure the API's `ALLOWED_ORIGINS` as exactly `chrome-extension://<published-id>`.
- [ ] Approved production API domain and deployment. No hosting provider or public domain is selected in this repository.
- [ ] Store icon artwork and current product screenshots. The current manifest has no packaged icon artwork and the repository has no screenshots; supply and verify the required Store assets before submission.
- [ ] Owner-approved legal/privacy disclosures and data-use answers in the Store dashboard.

## Permission justifications

| Permission | User-facing purpose |
| --- | --- |
| `sidePanel` | Display repository analysis in Chrome's side panel. |
| `activeTab` | Read the active tab URL after the user invokes the Chronos toolbar action. |
| `storage` | Pass the selected tab to the side panel and retain local repository/sync state. |
| `clipboardWrite` | Copy the detected repository URL only after the user selects the copy action. |
| Production host permission | Contact only the configured HTTPS Chronos API origin. The production build replaces the development localhost origin with this exact API host. |

Review these justifications against the final code and current Store policy. The extension does not request all-sites access.

## Privacy and data-use disclosures

- Disclose that the extension processes the active GitHub tab's repository identifier and sends the owner/repository to the configured Chronos API.
- Disclose IP-based abuse controls, temporary public repository cloning, analysis output, Redis job/cache retention, operational logs, and the hosting/Redis services actually selected by the owner.
- Link the published privacy policy and accurately complete all Chrome Web Store data-use, collection, and sharing declarations.
- Do not claim that logs, IP addresses, backups, or temporary files are never retained; the deployed providers and their retention policies affect this.

## Build and validate the package

After the owner supplies the approved API hostname, run from `extension`:

```powershell
$env:CHRONOS_ENVIRONMENT = "production"
$env:CHRONOS_API_BASE = "https://<owner-approved-api-domain>"
npm run build
```

Inspect `extension/dist`:

- [ ] Manifest version is 3 and host permission is only `https://<owner-approved-api-domain>/*`.
- [ ] No localhost/loopback URL, test files, source maps, environment files, credentials, or unnecessary development artifacts are present.
- [ ] Side panel loads, submits a public repository, validates job responses, polls and renders results, and presents understandable expired-job, rate-limit, unavailable-service, network, malformed-response, and timeout errors.
- [ ] Run backend and extension tests, then test the exact package against the live production API.
- [ ] Verify API CORS allows the final published extension ID; a temporary unpacked-extension ID is not a substitute.

## Submission and post-release

- [ ] Upload the reviewed package from the owner's Store developer account and answer policy/data-use prompts truthfully.
- [ ] Wait for Store review and approval; do not describe the extension as published before approval.
- [ ] After publication, confirm the extension ID and CORS origin, test the published build, and monitor `/ready`, queue behavior, resource use, errors, and support reports.
- [ ] Keep the privacy policy, support/security contacts, and release materials current.
